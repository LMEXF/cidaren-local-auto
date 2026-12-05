import copy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from cidaren import a
from cidaren.task_history import TaskHistory


class TaskHistoryTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "history.sqlite3"
        self.history = TaskHistory(self.path)
        self.topic = {
            "topic_mode": 11,
            "stem": {"content": "She {walks} to school.", "remark": "她走路去上学。"},
            "options": [
                {"answer_tag": 8, "content": "步行"},
                {"answer_tag": 3, "content": "奔跑"},
            ],
        }

    def test_feedback_survives_restart_and_option_shuffle(self):
        for answer, verdict in ((3, 0), (8, 1), (8, 1)):
            attempt = self.history.begin(12, 70, self.topic, answer)
            self.history.set_result(attempt, verdict)
        shuffled = copy.deepcopy(self.topic)
        shuffled["options"] = [
            {"answer_tag": 8, "content": "奔跑"},
            {"answer_tag": 3, "content": "步行"},
        ]
        reopened = TaskHistory(self.path)
        rows = reopened.lookup("12", "70", shuffled)
        self.assertCountEqual(
            [(row["answer"], row["result"], row["count"]) for row in rows],
            [("奔跑", "wrong", 1), ("步行", "correct", 2)],
        )
        self.assertEqual(reopened.lookup(12, 71, shuffled), [])
        self.assertEqual(reopened.lookup(13, 70, shuffled), [])

    def test_similar_questions_are_independent(self):
        self.history.begin(12, 70, self.topic, 8)
        other_context = copy.deepcopy(self.topic)
        other_context["stem"]["remark"] = "她过去走路去上学。"
        self.assertEqual(self.history.lookup(12, 70, other_context), [])
        first, second = (copy.deepcopy(self.topic) for _ in range(2))
        first["options"][0]["content"] = "a" * 40 + " x"
        second["options"][0]["content"] = "a" * 40 + " y"
        self.history.begin(12, 70, first, 8)
        self.assertEqual(self.history.lookup(12, 70, second), [])

    def test_missing_or_unrecognised_feedback_is_unknown(self):
        attempt = self.history.begin(12, 70, self.topic, 3)
        for result in (None, "0", False, 7):
            self.history.set_result(attempt, result)
        row, = self.history.lookup(12, 70, self.topic)
        self.assertEqual((row["answer"], row["result"]), ("奔跑", "unknown"))

    def test_phrase_word_order_and_repeated_words_are_preserved(self):
        phrase = {
            "topic_mode": 32, "stem": {"content": "_ _ _", "remark": "反复"},
            "options": [{"content": word} for word in ("on", "and", "on")],
        }
        self.history.begin(12, 70, phrase, "on,and,on")
        row, = self.history.lookup(12, 70, phrase)
        self.assertEqual(row["answer"], "on,and,on")

    def test_class_recorder_keeps_actual_choice_after_correction(self):
        topic = dict(self.topic, topic_code="offline-example")
        client = Mock()
        client.start_answer.return_value = {"data": topic}
        client.verify.return_value = {"data": {"answer_result": 0, "answer_corrects": [8]}}
        client.submit.return_value = {"data": {}}
        with (
            patch.object(a, "DEFAULT_PATH", self.path),
            patch.object(a, "_llm_answer", return_value=1),
            patch.object(a, "_bank_load") as shared_read,
            patch.object(a, "_bank_save") as shared_write,
            patch("builtins.print"),
        ):
            a.run_quiz(client, 12, 70)
        shared_read.assert_not_called()
        shared_write.assert_not_called()
        self.assertEqual(self.history.lookup(12, 70, topic), [
            {"answer": "奔跑", "result": "wrong", "count": 1},
        ])
