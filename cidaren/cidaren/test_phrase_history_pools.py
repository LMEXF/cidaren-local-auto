"""Verify scope isolation and preservation of local question presentations."""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from cidaren.question_identity import question_identity
from cidaren.task_history import TaskHistory


def exercise(meaning, words, mode=32):
    return {
        "topic_mode": mode,
        "stem": {"content": "_ _" if mode == 32 else "Select the definition.", "remark": meaning},
        "options": [{"content": word, "answer_tag": n} for n, word in enumerate(words)],
    }


class PresentationHistoryTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "practice.sqlite3"
        self.history = TaskHistory(self.path)

    def test_phrase_lookup_finds_graded_order_when_distractors_change(self):
        original = exercise("出发", ["set", "off", "with"])
        changed = exercise("出发", ["from", "off", "set"])
        for topic in (original, changed):
            attempt = self.history.begin("lesson-a", "release-a", topic, "off,set")
            self.history.set_result(attempt, 2)
        correct = self.history.begin("lesson-a", "release-a", original, "set,off")
        self.history.set_result(correct, 1)
        reopened = TaskHistory(self.path)
        self.assertEqual(reopened.lookup("lesson-a", "release-a", changed), [
            {"answer": "set,off", "result": "correct", "count": 1},
            {"answer": "off,set", "result": "wrong", "count": 2},
        ])
        for field, value in (("content", "_ _ _"), ("remark", "熄灭")):
            with self.subTest(stem_field=field):
                other = dict(changed, stem={**changed["stem"], field: value})
                self.assertEqual(reopened.lookup("lesson-a", "release-a", other), [])
        for field, value in (("topic_type", 8), ("answer_num", 3), ("topic_mode", 11)):
            with self.subTest(question_field=field):
                self.assertEqual(reopened.lookup("lesson-a", "release-a", {**changed, field: value}), [])
        self.assertEqual(reopened.lookup("lesson-b", "release-a", changed), [])
        self.assertEqual(reopened.lookup("lesson-a", "release-b", changed), [])

    def test_old_string_mode_signature_can_be_read_without_rewriting_it(self):
        original = exercise("出发", ["set", "off", "with"])
        changed = exercise("出发", ["from", "off", "set"])
        attempt = self.history.begin("lesson-a", "release-a", original, "off,set")
        self.history.set_result(attempt, 2)
        # Earlier versions preserved the incoming string "32" in the question signature.
        old_id = json.dumps({**json.loads(question_identity(original)), "topic_mode": "32"},
                            ensure_ascii=False, sort_keys=True)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE attempts SET question_id = ? WHERE id = ?", (old_id, attempt))
        self.assertEqual(self.history.lookup("lesson-a", "release-a", changed), [
            {"answer": "off,set", "result": "wrong", "count": 1},
        ])
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute("SELECT question_id, result, result_code FROM attempts WHERE id = ?", (attempt,)).fetchone()
        self.assertEqual(row, (old_id, 0, "2"))

    def test_other_task_release_and_meaning_do_not_share_attempts(self):
        topic = exercise("在附近", ["near", "by", "down"])
        self.history.begin("lesson-a", "release-a", topic, "near,by")
        self.assertTrue(self.history.lookup("lesson-a", "release-a", topic))
        self.assertEqual(self.history.lookup("lesson-b", "release-a", topic), [])
        self.assertEqual(self.history.lookup("lesson-a", "release-b", topic), [])
        different_meaning = exercise("在下方", ["near", "by", "down"])
        self.assertEqual(self.history.lookup("lesson-a", "release-a", different_meaning), [])

    def test_different_choice_pools_remain_distinct_for_single_choice(self):
        original = exercise("速写", ["sketch", "wash", "jump"], mode=11)
        changed = exercise("速写", ["sketch", "wash", "cut"], mode=11)
        self.history.begin("lesson-a", "release-a", original, 0)
        self.assertTrue(self.history.lookup("lesson-a", "release-a", original))
        self.assertEqual(self.history.lookup("lesson-a", "release-a", changed), [])

    def test_database_keeps_each_displayed_pool_and_original_answer(self):
        first = exercise("在附近", ["near", "by", "down"])
        second = exercise("在附近", ["up", "by", "near"])
        examples = [(first, "by,near"), (second, "near,by")]
        for topic, answer in examples:
            self.history.begin("lesson-a", "release-a", topic, answer)
        self.history.lookup("lesson-a", "release-a", second)
        with closing(sqlite3.connect(self.path)) as db:
            rows = db.execute("""
                SELECT question_id, displayed_options, submitted_answer
                FROM attempts ORDER BY id
            """).fetchall()
        self.assertEqual(len(rows), len(examples))
        for (stored_id, displayed, submitted), (topic, answer) in zip(rows, examples):
            self.assertEqual(stored_id, question_identity(topic))
            self.assertEqual(json.loads(displayed), topic["options"])
            self.assertEqual(json.loads(submitted), answer)
