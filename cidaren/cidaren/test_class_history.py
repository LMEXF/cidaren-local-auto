"""A malformed model response must stop before any answer is verified or submitted."""

from pathlib import Path
from collections import deque
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from cidaren import a
from cidaren import web
from cidaren.task_history import TaskHistory


class InvalidClassAnswerTests(unittest.TestCase):
    def test_failed_runner_stops_loop_before_score_query_or_restart(self):
        key = ("class", "11", "22")
        job = {"logs": deque(), "loop": True, "stopped": False}
        proc = Mock(returncode=1)
        proc.stdout.readline.side_effect = [b"model failed\n", b""]
        with (
            patch.dict(web.JOBS, {key: job}, clear=True),
            patch.object(web, "_query_score") as score,
            patch.object(web, "_spawn_job") as spawn,
        ):
            web._reader_thread(key, proc)
        self.assertTrue(job["done"])
        self.assertEqual(job["exit_code"], 1)
        self.assertTrue(any("停止循环" in entry for entry in job["logs"]))
        score.assert_not_called()
        spawn.assert_not_called()

    def test_invalid_model_outputs_cannot_create_or_submit_a_guessed_attempt(self):
        topic = {
            "topic_mode": 11,
            "topic_code": "offline-question",
            "stem": {"content": "Mara {sketched} a leaf.", "remark": "玛拉画了一片叶子的草图。"},
            "options": [{"content": "drew"}, {"content": "dropped"}, {"content": "stored"}],
        }
        for invalid in (None, -1, 500, "unrecognised answer", True):
            with self.subTest(invalid=invalid), TemporaryDirectory() as directory:
                path = Path(directory) / "practice.sqlite3"
                client = Mock(spec_set=["start_answer", "verify", "submit"])
                client.start_answer.return_value = {"data": topic}
                client.verify.side_effect = AssertionError("An invalid answer reached verification")
                client.submit.side_effect = AssertionError("An invalid answer reached submission")
                with (
                    patch.object(a, "DEFAULT_PATH", path),
                    patch.object(a, "_llm_answer", return_value=invalid) as model,
                    patch.object(a, "get_runtime_config", side_effect=AssertionError("Read runtime credentials")),
                    patch("socket.socket.connect", side_effect=AssertionError("Opened a network connection")),
                    patch("builtins.print"),
                ):
                    try:
                        a.run_quiz(client, 11, 22)
                    except (ValueError, RuntimeError):
                        pass
                self.assertTrue(model.called)
                client.verify.assert_not_called()
                client.submit.assert_not_called()
                self.assertEqual(TaskHistory(path).lookup(11, 22, topic), [])
