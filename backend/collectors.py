from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import os
import re
from typing import Any

import httpx

from backend.topics import Topic, discover_tag_topics, matching_topic_ids


GITHUB_API = "https://api.github.com/search/repositories"
HACKER_NEWS_API = "https://hn.algolia.com/api/v1/search_by_date"
STACK_EXCHANGE_API = "https://api.stackexchange.com/2.3/questions"
WINDOW_SECONDS = 7 * 24 * 60 * 60
STACK_PAGE_SIZE = 100
STACK_MAX_PAGES = 2
HN_PAGE_SIZE = 1000
GITHUB_PAGE_SIZE = 100


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def make_windows(now: datetime | None = None) -> dict[str, dict[str, datetime]]:
    end = now or datetime.now(timezone.utc)
    if end.tzinfo is None:
        end = end.replace(tzinfo=timezone.utc)
    end = end.astimezone(timezone.utc)
    end = datetime.combine(end.date(), datetime.min.time(), tzinfo=timezone.utc)
    recent_start = end - timedelta(seconds=WINDOW_SECONDS)
    previous_start = recent_start - timedelta(seconds=WINDOW_SECONDS)
    return {
        "previous": {"start": previous_start, "end": recent_start},
        "recent": {"start": recent_start, "end": end},
    }


def _empty_metrics(topics: list[Topic]) -> dict[str, dict[str, dict[str, int]]]:
    return {
        topic.id: {
            source: {"recent": 0, "previous": 0}
            for source in ("github", "hackernews", "stackoverflow")
        }
        for topic in topics
    }


def _record_discovered_tag(
    discoveries: dict[str, dict[str, dict[str, int]]],
    source: str,
    period: str,
    tag: str,
) -> None:
    slug = re.sub(r"[^a-z0-9.+#-]+", "-", tag.casefold()).strip("-.")
    if not slug:
        return
    counts = discoveries.setdefault(
        slug,
        {
            name: {"recent": 0, "previous": 0}
            for name in ("github", "hackernews", "stackoverflow")
        },
    )
    counts[source][period] += 1


async def collect_signals(
    topics: list[Topic],
    client: httpx.AsyncClient | None = None,
) -> tuple[
    dict[str, dict[str, dict[str, int]]],
    dict[str, dict[str, Any]],
    dict[str, dict[str, str]],
    list[Topic],
]:
    windows = make_windows()
    metrics = _empty_metrics(topics)
    discoveries: dict[str, dict[str, dict[str, int]]] = {}
    owns_client = client is None
    http = client or httpx.AsyncClient(
        timeout=httpx.Timeout(20.0, connect=8.0),
        headers={
            "User-Agent": "SrezTrendMonitor/1.0 (coursework; public trend signals)",
            "Accept": "application/json",
        },
        follow_redirects=True,
    )
    try:
        results = await asyncio.gather(
            _collect_github(http, topics, windows, metrics, discoveries),
            _collect_hackernews(http, topics, windows, metrics),
            _collect_stackoverflow(http, topics, windows, metrics, discoveries),
            return_exceptions=True,
        )
    finally:
        if owns_client:
            await http.aclose()

    names = ("github", "hackernews", "stackoverflow")
    statuses: dict[str, dict[str, Any]] = {}
    errors: dict[str, dict[str, str]] = {}
    for name, result in zip(names, results):
        if isinstance(result, BaseException):
            message = f"{type(result).__name__}: {result}"[:300]
            statuses[name] = {
                "status": "error",
                "records": 0,
                "sampled": False,
                "message": message,
            }
            errors[name] = {"message": message}
        else:
            statuses[name] = result["status"]
            errors[name] = result.get("errors", {})

    new_topics = discover_tag_topics(discoveries, topics)
    for topic, source_counts in new_topics:
        metrics[topic.id] = {
            source: {
                period: source_counts.get(source, {}).get(period, 0)
                for period in ("recent", "previous")
            }
            for source in ("github", "hackernews", "stackoverflow")
        }
    return metrics, statuses, errors, [topic for topic, _ in new_topics]


async def _collect_github(
    client: httpx.AsyncClient,
    topics: list[Topic],
    windows: dict[str, dict[str, datetime]],
    metrics: dict[str, dict[str, dict[str, int]]],
    discoveries: dict[str, dict[str, dict[str, int]]],
) -> dict[str, Any]:
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    headers = {"Accept": "application/vnd.github+json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    records = 0
    totals: dict[str, int] = {}
    errors: dict[str, str] = {}
    sampled = False

    for period, window in windows.items():
        start = window["start"].date().isoformat()
        end = (window["end"] - timedelta(seconds=1)).date().isoformat()
        query = f"created:{start}..{end}"
        try:
            response = await client.get(
                GITHUB_API,
                params={"q": query, "sort": "stars", "order": "desc", "per_page": GITHUB_PAGE_SIZE},
                headers=headers,
            )
            response.raise_for_status()
            payload = response.json()
            items = payload.get("items", [])
            totals[period] = int(payload.get("total_count", 0))
            records += len(items)
            sampled = sampled or len(items) < totals[period]
            for repo in items:
                language = str(repo.get("language") or "")
                repo_topics = repo.get("topics") or []
                details = [
                    str(repo.get("full_name", "")),
                    str(repo.get("name", "")),
                    str(repo.get("description") or ""),
                    language,
                    " ".join(repo_topics),
                ]
                matched = matching_topic_ids(" ".join(details), topics)
                if language.casefold() == "go":
                    matched.add("go")
                for topic_id in matched:
                    metrics[topic_id]["github"][period] += 1
                for repo_topic in repo_topics:
                    slug = str(repo_topic).casefold()
                    if not matching_topic_ids(slug.replace("-", " "), topics):
                        _record_discovered_tag(discoveries, "github", period, slug)
        except (httpx.HTTPError, ValueError, TypeError) as error:
            errors[period] = f"{type(error).__name__}: {error}"[:240]
    return {
        "status": {
            "status": "ok" if not errors else ("partial" if records else "error"),
            "records": records,
            "sampled": sampled,
            "total_available": totals,
            "sample_limit_per_window": GITHUB_PAGE_SIZE,
            "authenticated": bool(token),
            "errors": errors,
        },
        "errors": errors,
    }


async def _collect_hackernews(
    client: httpx.AsyncClient,
    topics: list[Topic],
    windows: dict[str, dict[str, datetime]],
    metrics: dict[str, dict[str, dict[str, int]]],
) -> dict[str, Any]:
    records = 0
    totals: dict[str, int] = {}
    errors: list[str] = []
    sampled = False

    for period, window in windows.items():
        start = int(window["start"].timestamp())
        end = int(window["end"].timestamp())
        try:
            response = await client.get(
                HACKER_NEWS_API,
                params={
                    "tags": "story",
                    "numericFilters": f"created_at_i>={start},created_at_i<{end}",
                    "hitsPerPage": HN_PAGE_SIZE,
                    "page": 0,
                },
            )
            response.raise_for_status()
            payload = response.json()
            hits = payload.get("hits", [])
            totals[period] = int(payload.get("nbHits", len(hits)))
            records += len(hits)
            sampled = sampled or len(hits) < totals[period]
            for hit in hits:
                text = " ".join(
                    str(hit.get(field) or "")
                    for field in ("title", "story_text", "url")
                )
                for topic_id in matching_topic_ids(text, topics):
                    metrics[topic_id]["hackernews"][period] += 1
        except (httpx.HTTPError, ValueError, TypeError) as error:
            errors.append(f"{period}: {type(error).__name__}: {error}"[:240])
    return {
        "status": {
            "status": "ok" if not errors else ("partial" if records else "error"),
            "records": records,
            "sampled": sampled,
            "total_available": totals,
            "sample_limit_per_window": HN_PAGE_SIZE,
            "errors": {str(index): message for index, message in enumerate(errors)},
        },
        "errors": {str(index): message for index, message in enumerate(errors)},
    }


async def _collect_stackoverflow(
    client: httpx.AsyncClient,
    topics: list[Topic],
    windows: dict[str, dict[str, datetime]],
    metrics: dict[str, dict[str, dict[str, int]]],
    discoveries: dict[str, dict[str, dict[str, int]]],
) -> dict[str, Any]:
    tracked = [topic for topic in topics if topic.stackoverflow_tag]
    semaphore = asyncio.Semaphore(2)
    errors: dict[str, str] = {}
    seen_tags: set[tuple[str, int, str]] = set()
    records = 0
    capped_queries = 0
    quota_remaining: int | None = None

    async def collect_topic_window(topic: Topic, period: str, window: dict[str, datetime]) -> None:
        nonlocal records, capped_queries, quota_remaining
        collected: list[dict[str, Any]] = []
        query_key = f"{topic.id}:{period}"
        try:
            async with semaphore:
                for page in range(1, STACK_MAX_PAGES + 1):
                    response = await client.get(
                        STACK_EXCHANGE_API,
                        params={
                            "site": "stackoverflow",
                            "tagged": topic.stackoverflow_tag,
                            "fromdate": int(window["start"].timestamp()),
                            "todate": int(window["end"].timestamp()),
                            "order": "desc",
                            "sort": "creation",
                            "pagesize": STACK_PAGE_SIZE,
                            "page": page,
                        },
                    )
                    try:
                        payload = response.json()
                    except ValueError:
                        response.raise_for_status()
                        raise
                    if not isinstance(payload, dict):
                        raise ValueError("Stack Exchange returned an invalid response.")
                    if "error_id" in payload:
                        message = (
                            f"Stack Exchange API error {payload['error_id']}: "
                            f"{payload.get('error_message', 'unknown error')}"
                        )
                        if response.is_error:
                            message += f" (HTTP {response.status_code})"
                        raise ValueError(message)
                    response.raise_for_status()
                    collected.extend(payload.get("items", []))
                    if isinstance(payload.get("quota_remaining"), int):
                        quota_remaining = payload["quota_remaining"]
                    backoff = int(payload.get("backoff", 0) or 0)
                    if backoff:
                        await asyncio.sleep(min(backoff, 5))
                    if not payload.get("has_more"):
                        break
                else:
                    capped_queries += 1
            filtered = [
                item for item in collected
                if window["start"].timestamp() <= int(item.get("creation_date", 0)) < window["end"].timestamp()
            ]
            metrics[topic.id]["stackoverflow"][period] = len(filtered)
            records += len(filtered)
            for item in filtered:
                question_id = int(item.get("question_id", 0))
                for raw_tag in item.get("tags", []):
                    tag = str(raw_tag).casefold()
                    if matching_topic_ids(tag.replace("-", " "), topics):
                        continue
                    key = (period, question_id, tag)
                    if key not in seen_tags:
                        seen_tags.add(key)
                        _record_discovered_tag(discoveries, "stackoverflow", period, tag)
        except (httpx.HTTPError, ValueError, TypeError) as error:
            errors[query_key] = f"{type(error).__name__}: {error}"[:240]

    await asyncio.gather(*(
        collect_topic_window(topic, period, window)
        for topic in tracked
        for period, window in windows.items()
    ))
    successful_queries = len(tracked) * len(windows) - len(errors)
    if successful_queries == 0:
        status = "error"
    elif errors:
        status = "partial"
    else:
        status = "ok"
    return {
        "status": {
            "status": status,
            "records": records,
            "sampled": capped_queries > 0,
            "sample_limit_per_query": STACK_PAGE_SIZE * STACK_MAX_PAGES,
            "tracked_tags": len(tracked),
            "failed_queries": len(errors),
            "quota_remaining": quota_remaining,
            "errors": errors,
        },
        "errors": errors,
    }
