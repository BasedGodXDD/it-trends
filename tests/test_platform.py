from __future__ import annotations

from datetime import datetime, timezone
import asyncio
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import httpx

from backend import database
from backend.collectors import collect_signals, make_windows
from backend.scoring import growth_percent, score_observations
from backend.topics import DEFAULT_TOPICS, Topic, discover_tag_topics, matching_topic_ids, topic_from_user_input


class TopicTests(unittest.TestCase):
    def test_keywords_match_case_and_word_boundaries(self) -> None:
        topics = [next(topic for topic in DEFAULT_TOPICS if topic.id == "mcp")]
        self.assertEqual(matching_topic_ids("A new MCP server is available", topics), {"mcp"})
        self.assertEqual(matching_topic_ids("The company named McPhee launched a product", topics), set())

    def test_user_topic_keeps_name_as_search_keyword(self) -> None:
        topic = topic_from_user_input(
            "user-test", "Example Runtime", "Разработка", "", ["example runtime", "runtime"]
        )
        self.assertEqual(topic.keywords, ("Example Runtime", "runtime"))
        self.assertTrue(topic.description)

    def test_unknown_repeated_source_tags_become_discovered_topics(self) -> None:
        counts = {
            "new-runtime": {
                "github": {"recent": 3, "previous": 1},
                "hackernews": {"recent": 0, "previous": 0},
                "stackoverflow": {"recent": 2, "previous": 0},
            },
            "one-off-tag": {
                "github": {"recent": 2, "previous": 0},
                "hackernews": {"recent": 0, "previous": 0},
                "stackoverflow": {"recent": 0, "previous": 0},
            },
            "api-client": {
                "github": {"recent": 6, "previous": 0},
                "hackernews": {"recent": 0, "previous": 0},
                "stackoverflow": {"recent": 0, "previous": 0},
            },
        }
        discovered = discover_tag_topics(counts, DEFAULT_TOPICS)
        self.assertEqual(len(discovered), 1)
        topic, signals = discovered[0]
        self.assertEqual(topic.id, "discovered-new-runtime")
        self.assertEqual(topic.category, "Инфраструктура")
        self.assertEqual(topic.stackoverflow_tag, "new-runtime")
        self.assertEqual(signals["stackoverflow"]["recent"], 2)


class ScoringTests(unittest.TestCase):
    def test_growth_is_bounded_and_zero_baseline_is_handled(self) -> None:
        self.assertEqual(growth_percent(0, 0), 0)
        self.assertEqual(growth_percent(3, 0), 300)
        self.assertEqual(growth_percent(0, 4), -100)

    def test_topic_with_higher_recent_activity_ranks_first(self) -> None:
        observations = {
            "fast": {
                "github": {"recent": 8, "previous": 2},
                "hackernews": {"recent": 12, "previous": 3},
                "stackoverflow": {"recent": 2, "previous": 1},
            },
            "steady": {
                "github": {"recent": 4, "previous": 4},
                "hackernews": {"recent": 5, "previous": 5},
                "stackoverflow": {"recent": 3, "previous": 3},
            },
        }
        sources = {
            name: {"status": "ok"}
            for name in ("github", "hackernews", "stackoverflow")
        }
        results = score_observations(observations, sources)
        self.assertEqual(results[0]["id"], "fast")
        self.assertGreater(results[0]["change_percent"], results[1]["change_percent"])


class CollectionWindowTests(unittest.TestCase):
    def test_windows_are_adjacent_complete_utc_weeks(self) -> None:
        windows = make_windows(datetime(2026, 12, 10, 13, 30, tzinfo=timezone.utc))
        previous = windows["previous"]
        recent = windows["recent"]
        self.assertEqual(previous["end"], recent["start"])
        self.assertEqual(recent["end"].hour, 0)
        self.assertEqual((recent["end"] - recent["start"]).days, 7)
        self.assertEqual((previous["end"] - previous["start"]).days, 7)

    def test_collector_combines_sources_and_discovers_repeated_tags(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.host == "api.github.com":
                return httpx.Response(200, json={
                    "total_count": 1,
                    "items": [{
                        "full_name": "sample/new-runtime",
                        "name": "new-runtime",
                        "description": "A test repository",
                        "language": "Python",
                        "topics": ["new-runtime"],
                    }],
                })
            if request.url.host == "hn.algolia.com":
                return httpx.Response(200, json={"hits": [], "nbHits": 0})

            tag = request.url.params["tagged"]
            start = int(request.url.params["fromdate"])
            period_id = "recent" if start > make_windows()["previous"]["start"].timestamp() else "previous"
            question_id = abs(hash((tag, period_id))) % 1_000_000 + 1
            return httpx.Response(200, json={
                "items": [{
                    "question_id": question_id,
                    "creation_date": start + 1,
                    "tags": [tag, "new-runtime"],
                }],
                "has_more": False,
                "quota_remaining": 9999,
            })

        async def collect():
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                return await collect_signals(list(DEFAULT_TOPICS), client)

        metrics, sources, _, discovered = asyncio.run(collect())
        self.assertEqual({source: item["status"] for source, item in sources.items()}, {
            "github": "ok", "hackernews": "ok", "stackoverflow": "ok"
        })
        self.assertEqual(metrics["python"]["github"]["recent"], 1)
        dynamic = next(topic for topic in discovered if topic.id == "discovered-new-runtime")
        self.assertEqual(dynamic.name, "New Runtime")
        self.assertGreater(metrics[dynamic.id]["stackoverflow"]["recent"], 0)

    def test_stackexchange_api_error_message_is_preserved(self) -> None:
        topic = next(topic for topic in DEFAULT_TOPICS if topic.id == "python")

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.host == "api.github.com":
                return httpx.Response(200, json={"total_count": 0, "items": []})
            if request.url.host == "hn.algolia.com":
                return httpx.Response(200, json={"hits": [], "nbHits": 0})
            return httpx.Response(400, json={
                "error_id": 400,
                "error_name": "bad_parameter",
                "error_message": "tag not found",
            })

        async def collect():
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                return await collect_signals([topic], client)

        _, sources, errors, _ = asyncio.run(collect())
        self.assertEqual(sources["stackoverflow"]["status"], "error")
        self.assertIn(
            "Stack Exchange API error 400: tag not found",
            errors["stackoverflow"]["python:recent"],
        )
        self.assertIn("(HTTP 400)", errors["stackoverflow"]["python:recent"])


class DatabaseTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.original_path = database.DATABASE_PATH
        database.DATABASE_PATH = Path(self.temporary_directory.name) / "test.sqlite3"
        database.init_database()

    def tearDown(self) -> None:
        database.DATABASE_PATH = self.original_path
        self.temporary_directory.cleanup()

    def test_successful_snapshot_and_failed_attempt_keep_last_data(self) -> None:
        topic = DEFAULT_TOPICS[0]
        statuses = {
            source: {"status": "ok", "records": 10}
            for source in ("github", "hackernews", "stackoverflow")
        }
        metrics = {
            topic.id: {
                "github": {"recent": 6, "previous": 3},
                "hackernews": {"recent": 4, "previous": 2},
                "stackoverflow": {"recent": 2, "previous": 1},
            }
        }
        scores = score_observations(metrics, statuses)
        database.save_run(
            started_at="2026-12-10T00:00:00Z",
            finished_at="2026-12-10T00:01:00Z",
            status="ok",
            window_start="2026-11-26T00:00:00Z",
            window_end="2026-12-10T00:00:00Z",
            source_status=statuses,
            error=None,
            topics={topic.id: topic},
            scores=scores,
        )
        database.save_run(
            started_at="2026-12-10T12:00:00Z",
            finished_at="2026-12-10T12:00:10Z",
            status="failed",
            window_start="2026-11-26T00:00:00Z",
            window_end="2026-12-10T00:00:00Z",
            source_status={source: {"status": "error"} for source in statuses},
            error="offline",
            topics={topic.id: topic},
            scores=[],
        )

        dashboard = database.get_dashboard()
        self.assertEqual(dashboard["trends"][0]["id"], topic.id)
        self.assertEqual(dashboard["last_attempt"]["status"], "failed")
        self.assertEqual(dashboard["trends"][0]["sources"]["github"]["recent"], 6)


class ApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.original_path = database.DATABASE_PATH
        self.original_auto_refresh = os.environ.get("SREZ_AUTO_REFRESH")
        database.DATABASE_PATH = Path(self.temporary_directory.name) / "api.sqlite3"
        os.environ["SREZ_AUTO_REFRESH"] = "0"
        from backend import main

        self.main = main
        database.init_database()

    def tearDown(self) -> None:
        database.DATABASE_PATH = self.original_path
        if self.original_auto_refresh is None:
            os.environ.pop("SREZ_AUTO_REFRESH", None)
        else:
            os.environ["SREZ_AUTO_REFRESH"] = self.original_auto_refresh
        self.temporary_directory.cleanup()

    def test_api_health_and_custom_topic_creation(self) -> None:
        from fastapi.testclient import TestClient

        with TestClient(self.main.app) as client:
            self.assertEqual(client.get("/api/health").json()["status"], "ok")
            self.assertEqual(client.get("/api/trends").json()["status"], "waiting")
            with patch.object(self.main, "_queue_refresh", return_value=False):
                response = client.post("/api/topics", json={
                    "name": "Example Platform",
                    "category": "Разработка",
                    "keywords": ["example runtime"],
                })
            self.assertEqual(response.status_code, 201)
            self.assertFalse(response.json()["refresh_queued"])
            duplicate = client.post("/api/topics", json={
                "name": "Example Platform",
                "category": "Разработка",
            })
            self.assertEqual(duplicate.status_code, 409)
            with patch.object(self.main, "_queue_refresh", return_value=True):
                queued = client.post("/api/refresh")
            self.assertEqual(queued.status_code, 202)
            self.assertTrue(queued.json()["queued"])


if __name__ == "__main__":
    unittest.main()
