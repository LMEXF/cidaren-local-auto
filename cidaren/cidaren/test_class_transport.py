"""Offline regression tests for model availability and feedback traceability."""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import requests

from cidaren import a
from cidaren.task_history import TaskHistory


def model_reply(status, content=""):
    response = requests.Response()
    response.status_code = status
    response.url = "http://127.0.0.1:1/v1/chat/completions"
    response._content = json.dumps({"choices": [{"message": {"content": content}}]}).encode("utf-8")
    return response


class ModelTransportTests(unittest.TestCase):
    def setUp(self):
        self.topic = {
            "topic_mode": 11,
            "topic_code": "offline-example",
            "stem": {"content": "Lea {folded} the map.", "remark": "莉娅把地图折了起来。"},
            "options": [{"content": "bent it over"}, {"content": "wrote on it"}],
        }
        runtime = {"LLM_URL": "http://127.0.0.1:1/v1", "LLM_KEY": "offline", "LLM_MODEL": "example"}
        self.enterContext(patch.object(a, "get_runtime_config", return_value=runtime))
        self.enterContext(patch.object(a.time, "sleep"))
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("Unexpected network access")))

    def test_transient_provider_responses_are_retried(self):
        for status in (429, 502, 503, 504):
            with self.subTest(status=status), patch.object(
                a.requests, "post", side_effect=[model_reply(status), model_reply(200, "1")]
            ) as post:
                self.assertEqual(a._llm_answer(self.topic, {}), 1)
                self.assertEqual(post.call_count, 2)
                self.assertEqual(post.call_args_list[0], post.call_args_list[1])

    def test_persistent_provider_error_stops_without_verification_or_submission(self):
        directory = self.enterContext(TemporaryDirectory())
        path = Path(directory) / "practice.sqlite3"
        client = Mock(spec_set=["start_answer", "verify", "submit"])
        client.start_answer.return_value = {"data": self.topic}
        client.verify.side_effect = AssertionError("An unavailable model produced a verification request")
        client.submit.side_effect = AssertionError("An unavailable model produced a submission request")
        with (
            patch.object(a, "DEFAULT_PATH", path),
            patch.object(a.requests, "post", return_value=model_reply(503)) as post,
            patch("builtins.print"),
        ):
            with self.assertRaises((ValueError, RuntimeError)):
                a.run_quiz(client, 11, 22)
        self.assertEqual(post.call_count, 3)
        client.verify.assert_not_called()
        client.submit.assert_not_called()
        self.assertEqual(TaskHistory(path).lookup(11, 22, self.topic), [])


class FeedbackTraceabilityTests(unittest.TestCase):
    def test_feedback_json_retains_original_scalar_types(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "history.sqlite3"
            history = TaskHistory(path)
            topic = {"topic_mode": 11, "stem": {"content": "An offline question."},
                     "options": [{"content": "first"}, {"content": "second"}]}
            values = [2, "2", 1, 0]
            for value in values:
                attempt = history.begin(11, 22, topic, 0)
                history.set_result(attempt, value)
            with closing(sqlite3.connect(path)) as db:
                rows = db.execute("SELECT result, result_code FROM attempts ORDER BY id").fetchall()
            self.assertEqual([json.loads(raw) for _, raw in rows], values)
            self.assertEqual([verdict for verdict, _ in rows], [0, None, 1, 0])

    def test_schema_migration_leaves_legacy_unknown_feedback_unknown(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "legacy.sqlite3"
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("""CREATE TABLE attempts (
                    id INTEGER PRIMARY KEY, task_id TEXT NOT NULL, release_id TEXT,
                    question_id TEXT NOT NULL, displayed_options TEXT NOT NULL,
                    submitted_answer TEXT NOT NULL, answer_text TEXT, result INTEGER,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )""")
                db.execute("""INSERT INTO attempts
                    (task_id, release_id, question_id, displayed_options, submitted_answer, result)
                    VALUES ('example', 'sample', '{}', '[]', '0', NULL)""")
            TaskHistory(path)
            with closing(sqlite3.connect(path)) as db:
                self.assertEqual(db.execute("SELECT result, result_code FROM attempts").fetchall(), [(None, None)])
