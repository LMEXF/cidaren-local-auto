"""Classify historical phrase submissions against their original tile text."""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from cidaren.task_history import TaskHistory


def topic(*tiles):
    return {"topic_mode": 32, "stem": {"content": "_ _", "remark": "出发"},
            "options": [{"content": tile} for tile in tiles]}


class PhraseSubmissionHistoryTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "history.sqlite3"
        self.history = TaskHistory(self.path)

    def record(self, presentation, submitted, grade, task="lesson", release="release"):
        attempt = self.history.begin(task, release, presentation, submitted)
        self.history.set_result(attempt, grade)
        return attempt

    def test_wrong_verdict_uses_attempts_own_raw_tiles_and_preserves_grade(self):
        spaced = topic("set", "off\u00a0", "go")
        plain = topic("away", "off", "set")
        damaged = self.record(spaced, "set,off", 2)
        self.record(spaced, "set,off\u00a0", 2)
        self.record(plain, "set,off", 2)
        self.record(spaced, "set,off", 2)
        self.record(spaced, "set,off", 1, task="unrelated")
        self.record(plain, "go,set", 1, release="other")
        expected = [
            {"answer": "set,off", "result": "unknown", "count": 2},
            {"answer": "set,off", "result": "wrong", "count": 1},
            {"answer": "set,off\u00a0", "result": "wrong", "count": 1},
        ]
        for presentation in (spaced, plain):
            self.assertEqual(self.history.lookup("lesson", "release", presentation), expected)
        with closing(sqlite3.connect(self.path)) as db:
            stored = db.execute(
                "SELECT submitted_answer, displayed_options, result, result_code FROM attempts WHERE id = ?",
                (damaged,),
            ).fetchone()
        self.assertEqual(json.loads(stored[0]), "set,off")
        self.assertEqual(json.loads(stored[1]), spaced["options"])
        self.assertEqual(stored[2:], (0, "2"))

    def test_correct_remains_confirmed_even_if_model_omitted_whitespace(self):
        presentation = topic("set ", "off")
        self.record(presentation, "set,off", 1)
        self.assertEqual(self.history.lookup("lesson", "release", presentation), [
            {"answer": "set,off", "result": "correct", "count": 1},
        ])

    def test_repeated_tiles_require_enough_raw_copies(self):
        one_copy = topic("on", "off", "after")
        two_copies = topic("on", "off", "on")
        self.record(one_copy, "on,on", 0)
        self.record(two_copies, "on,on", 0)
        self.assertEqual(self.history.lookup("lesson", "release", two_copies), [
            {"answer": "on,on", "result": "wrong", "count": 1},
            {"answer": "on,on", "result": "unknown", "count": 1},
        ])
