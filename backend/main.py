from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import logging
import os
from pathlib import Path
import re
import sqlite3
from typing import Any
from urllib.parse import quote
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Query, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from backend.collectors import collect_signals, make_windows
from backend.database import (
    add_tracked_topic,
    get_dashboard,
    get_tracked_topics,
    init_database,
    save_run,
)
from backend.scoring import score_observations
from backend.topics import CATEGORIES, DEFAULT_TOPICS, Topic, topic_from_user_input


ROOT_DIR = Path(__file__).resolve().parents[1]
REFRESH_INTERVAL_SECONDS = max(300, int(os.environ.get("SREZ_REFRESH_SECONDS", "43200")))
logger = logging.getLogger("srez")
logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))

refresh_state: dict[str, Any] = {
    "phase": "idle",
    "started_at": None,
    "finished_at": None,
    "error": None,
}
refresh_task: asyncio.Task[None] | None = None


class TopicCreate(BaseModel):
    name: str = Field(min_length=1, max_length=48)
    category: str
    description: str = Field(default="", max_length=240)
    keywords: list[str] = Field(default_factory=list, max_length=8)
    stackoverflow_tag: str | None = Field(default=None, max_length=35)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime) -> str:
    return value.isoformat(timespec="seconds").replace("+00:00", "Z")


def _topic_catalog() -> dict[str, Topic]:
    topics = {topic.id: topic for topic in DEFAULT_TOPICS}
    for topic in get_tracked_topics():
        topics[topic.id] = topic
    return topics


async def _execute_refresh() -> None:
    started = _now()
    refresh_state.update({
        "phase": "running",
        "started_at": _iso(started),
        "finished_at": None,
        "error": None,
    })
    windows = make_windows()
    topics = _topic_catalog()
    metrics, sources, source_errors, discovered_topics = await collect_signals(list(topics.values()))
    topics.update({topic.id: topic for topic in discovered_topics})
    scores = score_observations(metrics, sources)
    successful_sources = [
        item for item in sources.values()
        if item.get("status") in {"ok", "partial"}
    ]
    failed_sources = [
        name for name, item in sources.items()
        if item.get("status") == "error"
    ]
    if not successful_sources:
        run_status = "failed"
        error = "Не удалось получить данные ни из одного внешнего источника."
    elif failed_sources or any(item.get("status") == "partial" for item in sources.values()):
        run_status = "partial"
        error = "; ".join(
            f"{name}: {len(details)} ошибочных запросов"
            for name, details in source_errors.items()
            if details
        ) or None
    else:
        run_status = "ok"
        error = None

    finished = _now()
    run_id = save_run(
        started_at=_iso(started),
        finished_at=_iso(finished),
        status=run_status,
        window_start=_iso(windows["previous"]["start"]),
        window_end=_iso(windows["recent"]["end"]),
        source_status=sources,
        error=error,
        topics=topics,
        scores=scores,
    )
    refresh_state.update({
        "phase": run_status,
        "started_at": _iso(started),
        "finished_at": _iso(finished),
        "run_id": run_id,
        "error": error,
        "source_errors": source_errors,
    })
    logger.info(
        "Trend refresh %s: run=%s, trends=%s, sources=%s",
        run_status,
        run_id,
        len(scores),
        {name: details.get("status") for name, details in sources.items()},
    )


def _refresh_done(task: asyncio.Task[None]) -> None:
    global refresh_task
    if refresh_task is task:
        refresh_task = None
    if task.cancelled():
        refresh_state.update({"phase": "cancelled", "error": "Обновление отменено при остановке сервера."})
        return
    error = task.exception()
    if error is not None:
        logger.error(
            "Trend refresh failed unexpectedly",
            exc_info=(type(error), error, error.__traceback__),
        )
        refresh_state.update({
            "phase": "error",
            "finished_at": _iso(_now()),
            "error": f"{type(error).__name__}: {error}",
        })


def _queue_refresh() -> bool:
    global refresh_task
    if refresh_task is not None and not refresh_task.done():
        return False
    refresh_task = asyncio.create_task(_execute_refresh())
    refresh_task.add_done_callback(_refresh_done)
    return True


async def _scheduled_refresh() -> None:
    while True:
        _queue_refresh()
        await asyncio.sleep(REFRESH_INTERVAL_SECONDS)


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_database()
    scheduler: asyncio.Task[None] | None = None
    if os.environ.get("SREZ_AUTO_REFRESH", "1") != "0":
        scheduler = asyncio.create_task(_scheduled_refresh())
    yield
    if scheduler is not None:
        scheduler.cancel()
        try:
            await scheduler
        except asyncio.CancelledError:
            pass
    if refresh_task is not None and not refresh_task.done():
        refresh_task.cancel()
        try:
            await refresh_task
        except asyncio.CancelledError:
            pass


app = FastAPI(
    title="Срез — мониторинг IT-трендов",
    description="Публичные сигналы GitHub, Hacker News и Stack Overflow с локальной историей наблюдений.",
    version="1.0.0",
    lifespan=lifespan,
)


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok", "service": "srez"}


@app.get("/api/status")
def status_view() -> dict[str, Any]:
    data = get_dashboard()
    return {
        "refresh": refresh_state.copy(),
        "last_attempt": data["last_attempt"],
        "updated_at": data["updated_at"],
        "trend_count": len(data["trends"]),
    }


@app.get("/api/sources")
def sources_view() -> dict[str, Any]:
    dashboard = get_dashboard()
    return {
        "updated_at": dashboard["updated_at"],
        "sources": dashboard["sources"],
        "catalog": [
            {
                "id": "github",
                "name": "GitHub",
                "url": "https://api.github.com/search/repositories",
                "description": "Новые репозитории и их темы; до 100 наиболее звёздных результатов на период.",
            },
            {
                "id": "hackernews",
                "name": "Hacker News",
                "url": "https://hn.algolia.com/api",
                "description": "Истории за два последовательных семидневных окна; выборка до 1 000 публикаций.",
            },
            {
                "id": "stackoverflow",
                "name": "Stack Overflow",
                "url": "https://api.stackexchange.com/docs",
                "description": "Вопросы по технологическим тегам; до 200 вопросов на тег и период.",
            },
        ],
    }


@app.get("/api/trends")
def list_trends(
    category: str | None = None,
    q: str | None = Query(default=None, max_length=100),
    sort: str = Query(default="score", pattern="^(score|momentum|name)$"),
    limit: int = Query(default=100, ge=1, le=200),
) -> dict[str, Any]:
    dashboard = get_dashboard()
    trends = dashboard["trends"]
    if category and category != "Все":
        trends = [trend for trend in trends if trend["category"] == category]
    if q:
        needle = q.casefold()
        trends = [
            trend for trend in trends
            if needle in f"{trend['name']} {trend['category']} {trend['description']}".casefold()
        ]
    if sort == "name":
        trends.sort(key=lambda trend: trend["name"].casefold())
    elif sort == "momentum":
        trends.sort(key=lambda trend: trend["change_percent"], reverse=True)
    else:
        trends.sort(key=lambda trend: (trend["score"], trend["recent_total"]), reverse=True)
    return {**dashboard, "trends": trends[:limit]}


@app.get("/api/trends/{topic_id}")
def trend_detail(topic_id: str) -> dict[str, Any]:
    dashboard = get_dashboard()
    trend = next((item for item in dashboard["trends"] if item["id"] == topic_id), None)
    if trend is None:
        raise HTTPException(status_code=404, detail="Для этой темы пока нет измеренных сигналов.")
    topic = _topic_catalog().get(topic_id)
    tag = topic.stackoverflow_tag if topic else None
    if tag is None and topic_id.startswith("discovered-"):
        tag = topic_id.removeprefix("discovered-")
    name = quote(trend["name"])
    trend["source_links"] = {
        "github": f"https://github.com/search?q={name}&type=repositories",
        "hackernews": f"https://hn.algolia.com/?q={name}",
        "stackoverflow": (
            f"https://stackoverflow.com/questions/tagged/{quote(tag)}"
            if tag else f"https://stackoverflow.com/search?q={name}"
        ),
    }
    return trend


@app.post("/api/refresh", status_code=status.HTTP_202_ACCEPTED)
async def request_refresh() -> dict[str, Any]:
    queued = _queue_refresh()
    return {
        "queued": queued,
        "message": "Сбор сигналов запущен." if queued else "Сбор сигналов уже выполняется.",
        "refresh": refresh_state.copy(),
    }


@app.post("/api/topics", status_code=status.HTTP_201_CREATED)
async def create_topic(request: TopicCreate) -> dict[str, Any]:
    name = request.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="Название темы не может быть пустым.")
    if request.category not in CATEGORIES:
        raise HTTPException(status_code=422, detail="Выберите категорию из списка.")
    if any(len(keyword) > 80 for keyword in request.keywords):
        raise HTTPException(status_code=422, detail="Ключевые слова не должны быть длиннее 80 символов.")
    if request.stackoverflow_tag and not re.fullmatch(r"[a-z0-9.+#-]{1,35}", request.stackoverflow_tag.strip().lower()):
        raise HTTPException(status_code=422, detail="Тег Stack Overflow может содержать латиницу, цифры и .+-#.")
    if any(existing.name.casefold() == name.casefold() for existing in _topic_catalog().values()):
        raise HTTPException(status_code=409, detail="Такая тема уже есть в каталоге.")

    topic = topic_from_user_input(
        topic_id=f"user-{uuid4().hex[:16]}",
        name=name,
        category=request.category,
        description=request.description,
        keywords=request.keywords,
        stackoverflow_tag=request.stackoverflow_tag,
    )
    try:
        add_tracked_topic(topic, _iso(_now()))
    except sqlite3.IntegrityError as error:
        if "UNIQUE constraint failed" in str(error):
            raise HTTPException(status_code=409, detail="Тема уже добавлена.") from error
        raise
    queued = _queue_refresh()
    return {
        "topic": topic.as_dict(),
        "refresh_queued": queued,
        "message": "Тема добавлена. Она появится в списке после первого измерения.",
    }


@app.get("/", include_in_schema=False)
def frontend() -> FileResponse:
    return FileResponse(ROOT_DIR / "index.html")


@app.get("/styles.css", include_in_schema=False)
def stylesheet() -> FileResponse:
    return FileResponse(ROOT_DIR / "styles.css", media_type="text/css")


@app.get("/app.js", include_in_schema=False)
def frontend_script() -> FileResponse:
    return FileResponse(ROOT_DIR / "app.js", media_type="text/javascript")
