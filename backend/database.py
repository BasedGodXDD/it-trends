from __future__ import annotations

import json
import os
from contextlib import contextmanager
from pathlib import Path
import sqlite3
from typing import Any, Iterator

from backend.topics import Topic


ROOT_DIR = Path(__file__).resolve().parents[1]
DATABASE_PATH = Path(os.environ.get("SREZ_DB_PATH", ROOT_DIR / "data" / "trends.sqlite3"))


@contextmanager
def _connect() -> Iterator[sqlite3.Connection]:
    DATABASE_PATH.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(DATABASE_PATH, timeout=30)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def init_database() -> None:
    with _connect() as connection:
        connection.execute("PRAGMA journal_mode = WAL")
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS tracked_topics (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                category TEXT NOT NULL,
                description TEXT NOT NULL,
                keywords_json TEXT NOT NULL,
                stackoverflow_tag TEXT,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS refresh_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                started_at TEXT NOT NULL,
                finished_at TEXT NOT NULL,
                status TEXT NOT NULL,
                window_start TEXT NOT NULL,
                window_end TEXT NOT NULL,
                source_status_json TEXT NOT NULL,
                error TEXT
            );
            CREATE TABLE IF NOT EXISTS observations (
                run_id INTEGER NOT NULL REFERENCES refresh_runs(id) ON DELETE CASCADE,
                topic_id TEXT NOT NULL,
                name TEXT NOT NULL,
                category TEXT NOT NULL,
                description TEXT NOT NULL,
                score INTEGER NOT NULL,
                change_percent REAL NOT NULL,
                recent_total INTEGER NOT NULL,
                previous_total INTEGER NOT NULL,
                github_recent INTEGER NOT NULL,
                github_previous INTEGER NOT NULL,
                hackernews_recent INTEGER NOT NULL,
                hackernews_previous INTEGER NOT NULL,
                stackoverflow_recent INTEGER NOT NULL,
                stackoverflow_previous INTEGER NOT NULL,
                PRIMARY KEY (run_id, topic_id)
            );
            CREATE INDEX IF NOT EXISTS observations_topic_run
                ON observations(topic_id, run_id DESC);
            """
        )


def get_tracked_topics() -> list[Topic]:
    with _connect() as connection:
        rows = connection.execute(
            "SELECT id, name, category, description, keywords_json, stackoverflow_tag "
            "FROM tracked_topics ORDER BY created_at"
        ).fetchall()
    return [
        Topic(
            id=row["id"],
            name=row["name"],
            category=row["category"],
            description=row["description"],
            keywords=tuple(json.loads(row["keywords_json"])),
            stackoverflow_tag=row["stackoverflow_tag"],
        )
        for row in rows
    ]


def add_tracked_topic(topic: Topic, created_at: str) -> None:
    with _connect() as connection:
        connection.execute(
            """
            INSERT INTO tracked_topics
                (id, name, category, description, keywords_json, stackoverflow_tag, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                topic.id,
                topic.name,
                topic.category,
                topic.description,
                json.dumps(topic.keywords, ensure_ascii=False),
                topic.stackoverflow_tag,
                created_at,
            ),
        )


def save_run(
    *,
    started_at: str,
    finished_at: str,
    status: str,
    window_start: str,
    window_end: str,
    source_status: dict[str, dict[str, Any]],
    error: str | None,
    topics: dict[str, Topic],
    scores: list[dict[str, Any]],
) -> int:
    with _connect() as connection:
        cursor = connection.execute(
            """
            INSERT INTO refresh_runs
                (started_at, finished_at, status, window_start, window_end, source_status_json, error)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                started_at,
                finished_at,
                status,
                window_start,
                window_end,
                json.dumps(source_status, ensure_ascii=False),
                error,
            ),
        )
        run_id = int(cursor.lastrowid)
        for result in scores:
            topic = topics[result["id"]]
            source_counts = result["sources"]
            connection.execute(
                """
                INSERT INTO observations (
                    run_id, topic_id, name, category, description, score, change_percent,
                    recent_total, previous_total, github_recent, github_previous,
                    hackernews_recent, hackernews_previous, stackoverflow_recent, stackoverflow_previous
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    topic.id,
                    topic.name,
                    topic.category,
                    topic.description,
                    result["score"],
                    result["change_percent"],
                    result["recent_total"],
                    result["previous_total"],
                    source_counts["github"]["recent"],
                    source_counts["github"]["previous"],
                    source_counts["hackernews"]["recent"],
                    source_counts["hackernews"]["previous"],
                    source_counts["stackoverflow"]["recent"],
                    source_counts["stackoverflow"]["previous"],
                ),
            )
    return run_id


def _latest_successful_run(connection: sqlite3.Connection) -> sqlite3.Row | None:
    return connection.execute(
        "SELECT * FROM refresh_runs WHERE status IN ('ok', 'partial') "
        "ORDER BY id DESC LIMIT 1"
    ).fetchone()


def get_dashboard() -> dict[str, Any]:
    with _connect() as connection:
        latest = _latest_successful_run(connection)
        last_attempt = connection.execute(
            "SELECT id, started_at, finished_at, status, error, source_status_json "
            "FROM refresh_runs ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if latest is None:
            return {
                "updated_at": None,
                "window_start": None,
                "window_end": None,
                "status": "waiting",
                "sources": {},
                "trends": [],
                "last_attempt": _run_summary(last_attempt),
            }

        rows = connection.execute(
            "SELECT * FROM observations WHERE run_id = ? ORDER BY score DESC, recent_total DESC",
            (latest["id"],),
        ).fetchall()
        trends: list[dict[str, Any]] = []
        for row in rows:
            history_rows = connection.execute(
                """
                SELECT r.finished_at, o.recent_total, o.score
                FROM observations o
                JOIN refresh_runs r ON r.id = o.run_id
                WHERE o.topic_id = ? AND r.status IN ('ok', 'partial')
                ORDER BY r.id DESC
                LIMIT 12
                """,
                (row["topic_id"],),
            ).fetchall()
            history = [
                {"at": point["finished_at"], "value": point["recent_total"], "score": point["score"]}
                for point in reversed(history_rows)
            ]
            trends.append({
                "id": row["topic_id"],
                "name": row["name"],
                "category": row["category"],
                "description": row["description"],
                "score": row["score"],
                "change_percent": row["change_percent"],
                "recent_total": row["recent_total"],
                "previous_total": row["previous_total"],
                "sources": {
                    "github": {"recent": row["github_recent"], "previous": row["github_previous"]},
                    "hackernews": {"recent": row["hackernews_recent"], "previous": row["hackernews_previous"]},
                    "stackoverflow": {"recent": row["stackoverflow_recent"], "previous": row["stackoverflow_previous"]},
                },
                "history": history,
            })

        return {
            "updated_at": latest["finished_at"],
            "window_start": latest["window_start"],
            "window_end": latest["window_end"],
            "status": latest["status"],
            "sources": json.loads(latest["source_status_json"]),
            "trends": trends,
            "last_attempt": _run_summary(last_attempt),
        }


def _run_summary(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    summary: dict[str, Any] = {
        "id": row["id"],
        "started_at": row["started_at"],
        "finished_at": row["finished_at"],
        "status": row["status"],
        "error": row["error"],
    }
    if "source_status_json" in row.keys():
        summary["sources"] = json.loads(row["source_status_json"])
    return summary
