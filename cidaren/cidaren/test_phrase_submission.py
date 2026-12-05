from itertools import permutations
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from cidaren import a
from cidaren.phrase_history import choose_phrase
from cidaren.phrase_submission import restore_phrase_submission
from cidaren.task_history import TaskHistory


def phrase(words):
    return {
        "topic_mode": 32, "answer_num": 1,
        "stem": {"content": "_ _ _ _", "remark": "出于某种奇怪的原因"},
        "options": [{"content": word} for word in words],
    }


class PhraseSubmissionTests(unittest.TestCase):
    def test_restore_each_original_character_in_the_selected_order(self):
        topic = phrase(["reason ", "peculiar", "some", "for"])
        self.assertEqual(restore_phrase_submission(topic, "for,some,peculiar,reason"),
                         "for,some,peculiar,reason ")
        topic = phrase(["look  forward", "	to", "seeing "])
        self.assertEqual(restore_phrase_submission(topic, "look forward,to,seeing"),
                         "look  forward,	to,seeing ")

    def test_duplicate_tokens_consume_their_own_original_entries(self):
        topic = phrase(["face ", "to", " face"])
        self.assertEqual(restore_phrase_submission(topic, "face,to,face"), "face ,to, face")
        for answer in ("face,face,face", 0, ["face", "to", "face"], "face,,to"):
            with self.subTest(answer=answer), self.assertRaises(ValueError):
                restore_phrase_submission(topic, answer)

    def test_class_loop_restores_original_tokens_before_verifying_and_storing(self):
        topic = dict(phrase(["reason ", "peculiar", "some", "for"]), topic_code="offline")
        client = Mock(spec_set=["start_answer", "verify", "submit"])
        client.start_answer.return_value = {"data": topic}
        client.verify.return_value = {"data": {"answer_result": 1}}
        client.submit.return_value = {"data": {}}
        with TemporaryDirectory() as directory:
            path = Path(directory) / "history.sqlite3"
            with patch.object(a, "DEFAULT_PATH", path), patch.object(
                a, "_llm_answer", return_value="for some peculiar reason"
            ), patch("builtins.print"), patch("socket.socket.connect", side_effect=AssertionError("Network access")):
                a.run_quiz(client, "task", "release")
            client.verify.assert_called_once_with("offline", "for,some,peculiar,reason ")
            row, = TaskHistory(path).lookup("task", "release", topic)
            self.assertEqual(row, {"answer": "for,some,peculiar,reason ", "result": "correct", "count": 1})

    def test_old_format_damaged_attempt_does_not_exhaust_the_restored_phrase(self):
        topic = phrase(["reason ", "peculiar", "some", "for"])
        with TemporaryDirectory() as directory:
            history = TaskHistory(Path(directory) / "history.sqlite3")
            for words in permutations(["for", "some", "peculiar", "reason"]):
                entry = history.begin("task", "release", topic, ",".join(words))
                history.set_result(entry, 2)
            model = Mock(return_value="for some peculiar reason")
            chosen = choose_phrase(history, "task", "release", topic, model)
            self.assertEqual(chosen["answer"], "for,some,peculiar,reason")
            self.assertEqual(chosen["excluded"], [])
            model.assert_called_once()
