"""Check task startup and restart decisions with fake scores and processes."""

from collections import deque
from io import BytesIO
import unittest
from unittest.mock import Mock, patch

from cidaren import web


class WebRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(web.JOBS, {}, clear=True))
        self.platform = Mock()
        self.enterContext(patch.object(web, "_client", return_value=self.platform))
        self.config = self.enterContext(patch.object(web, "get_runtime_config", return_value={}))
        self.enterContext(patch.object(web, "get_missing_auth_fields", return_value=[]))
        self.popen = self.enterContext(patch.object(web.subprocess, "Popen", side_effect=AssertionError))
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError))
        self.api = web.app.test_client()

    def test_invalid_class_ids_do_not_read_config_or_start_processes(self):
        for tid in (-1, "-1", 0, "0", False, True, None, 1.8, "oops"):
            with self.subTest(tid=tid):
                response = self.api.post("/api/start", json={"source": "class", "task_id": tid, "release_id": 9})
                self.assertEqual(response.status_code, 400)
                self.assertIn("正整数", response.json["error"])
                with self.assertRaisesRegex(ValueError, "正整数"):
                    web._spawn_job("class", tid, 9)
        self.config.assert_not_called()
        self.popen.assert_not_called()

    def test_task_list_and_start_all_skip_invalid_class_tasks_but_not_study(self):
        self.platform.page_task.return_value = {"data": {"records": [
            {"task_id": -1, "release_id": 50, "score": 30},
            {"task_id": "17", "release_id": 51, "score": "20.5"},
            {"task_id": 18, "release_id": 52, "score": "100"},
        ]}}
        self.platform.study_task_list.return_value = {"data": {"task_list": [
            {"task_id": -1, "list_id": "list50"},
        ]}}
        result = self.api.get("/api/tasks").json
        self.assertEqual([(row["source"], row["can_start"]) for row in result["tasks"]],
                         [("class", False), ("class", True), ("class", True), ("study", True)])
        with patch.object(web, "_spawn_job") as spawn:
            result = self.api.post("/api/start_all").json
            self.assertEqual(result, {"ok": True, "started": 1, "skipped": 2})
            spawn.assert_called_once_with("class", "17", 51, loop=True, config={})
            spawn.reset_mock()
            response = self.api.post("/api/start", json={"source": "study", "task_id": -1, "release_id": "list50"})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(spawn.call_args.args, ("study", -1, "list50"))

    def test_study_placeholder_passes_the_subprocess_guard(self):
        self.popen.side_effect = None
        with patch.object(web, "build_subprocess_env", return_value={}), patch.object(web.threading, "Thread"):
            web._spawn_job("study", -1, "list50", config={})
        command = self.popen.call_args.args[0]
        self.assertEqual(command[4:7], ["study", "-1", "list50"])

    def test_query_score_requires_both_class_ids_and_a_bounded_numeric_score(self):
        for raw, expected in [("99.1", 99.1), (100, 100.0), ("0", 0.0), (None, None), (True, None),
                              ("NaN", None), ("Infinity", None), (-1, None), (101, None), ("unknown", None)]:
            with self.subTest(raw=raw):
                self.platform.page_task.return_value = {"data": {"records": [
                    {"task_id": 12, "release_id": 76, "score": 100},
                    {"task_id": "19", "release_id": 75, "score": 100},
                    {"task_id": 12, "release_id": "75", "score": raw},
                ]}}
                self.assertEqual(web._query_score("class", "12", 75), expected)

    def test_study_placeholder_does_not_match_another_list_with_the_same_id(self):
        self.platform.study_task_list.return_value = {"data": {"task_list": [
            {"task_id": -1, "list_id": "old", "score": 100},
            {"task_id": 58, "list_id": "requested", "score": "60"},
            {"task_id": "61", "score": "28"},
        ]}}
        self.assertEqual(web._query_score("study", -1, "requested"), 60.0)
        self.assertIsNone(web._query_score("study", -1, "missing"))
        self.assertEqual(web._query_score("study", 61, "new"), 28.0)

    def run_reader(self, score, *, exit_code=0, waiting=None):
        key = web._job_key("class", 12, 75)
        proc = Mock(stdout=BytesIO(), returncode=exit_code)
        job = dict(source="class", task_id=12, release_id=75, proc=proc, logs=deque(), loop=True, stopped=False)
        web.JOBS[key] = job
        query = Mock(side_effect=score) if isinstance(score, Exception) else Mock(return_value=score)
        with patch.object(web, "_query_score", query), patch.object(web.time, "sleep", side_effect=waiting), \
             patch.object(web, "_spawn_job") as spawn:
            web._reader_thread(key, proc)
        return job, query, spawn

    def test_unknown_failed_or_nonfinite_score_does_not_restart(self):
        for score in [None, OSError("synthetic error"), float("nan"), float("inf"), 101]:
            with self.subTest(score=score):
                job, query, spawn = self.run_reader(score)
                self.assertTrue(job["done"])
                self.assertFalse(job["loop"])
                self.assertIn("已停止循环", job["logs"][-1])
                query.assert_called_once()
                spawn.assert_not_called()

    def test_valid_score_restart_and_terminal_exits(self):
        _, _, spawn = self.run_reader(99.1)
        spawn.assert_called_once()
        job, _, spawn = self.run_reader("100")
        self.assertIn("已满分", job["logs"][-1])
        spawn.assert_not_called()
        _, query, spawn = self.run_reader(99, exit_code=1)
        query.assert_not_called()
        spawn.assert_not_called()

    def test_superseded_job_does_not_spawn_another_round(self):
        def replace_job(seconds):
            web.JOBS[web._job_key("class", 12, 75)] = {"done": False}
        _, _, spawn = self.run_reader(99, waiting=replace_job)
        spawn.assert_not_called()


if __name__ == "__main__":
    unittest.main()
