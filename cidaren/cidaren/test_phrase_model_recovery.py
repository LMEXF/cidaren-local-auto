import copy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from cidaren import a
from cidaren.task_history import TaskHistory


class PhraseModelRecoveryTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.history = TaskHistory(Path(directory.name) / "history.sqlite3")
        self.topic = {
            "topic_mode": 32, "stem": {"content": "_ _ _", "remark": "面对面"},
            "options": [{"content": word} for word in ("face", "to", "face", "from")],
        }

    def test_small_bank_schema_blocks_excess_usage_and_previous_wrong_orders(self):
        entry = self.history.begin("task", "release", self.topic, "face,face,to")
        self.history.set_result(entry, 0)
        with patch.object(a, "_llm_answer", side_effect=["face,face,to"] * 2 + ["face,to,face"]) as model, patch("builtins.print"):
            a._class_answer(self.history, "task", "release", self.topic, {})
        schema = model.call_args.kwargs["practice_format"]["response_format"]["json_schema"]["schema"]
        self.assertEqual(schema["properties"]["phrase"]["type"], "string")
        orders = schema["properties"]["phrase"]["enum"]
        self.assertIn("face,to,face", orders)
        self.assertNotIn("face,face,to", orders)
        self.assertNotIn("face,to,to", orders)

    def test_string_words_are_kept_as_a_phrase_instead_of_split_into_characters(self):
        runtime = {"LLM_URL": "http://127.0.0.1:1/v1", "LLM_KEY": "test-only", "LLM_MODEL": "test"}
        for parsed, expected in (
            ({"words": "face to face"}, "face to face"),
            ({"words": ["face", "to", "face"]}, "face,to,face"),
            ({"phrase": "face to face"}, "face to face"),
        ):
            with self.subTest(parsed=parsed):
                response = Mock()
                response.text = "nonempty"
                response.json.return_value = {"choices": [{"message": {"content": json.dumps(parsed)}}]}
                with patch.object(a, "get_runtime_config", return_value=runtime), patch.object(
                    a.requests, "post", return_value=response
                ):
                    self.assertEqual(a._llm_answer(self.topic, {}, practice_format={}), expected)

    def test_class_answer_repairs_bad_word_usage_without_writing_attempts(self):
        snapshots = []
        outputs = iter(["face,to,to", "Face to face"])

        def model(_topic, _meanings, *, practice_format, raise_on_error=False):
            self.assertTrue(raise_on_error)
            snapshots.append(copy.deepcopy(practice_format))
            return next(outputs)

        with patch.object(a, "_llm_answer", side_effect=model), patch("builtins.print"):
            result = a._class_answer(self.history, "task", "release", self.topic, {"face": ["脸"]})
        self.assertEqual(result, ("face,to,face", "model"))
        self.assertEqual(len(snapshots), 2)
        correction = json.loads(snapshots[1]["messages"][-1]["content"])["invalid_model_outputs"]
        self.assertEqual(correction[0]["answer"], "face,to,to")
        self.assertTrue(correction[0]["reason"])
        self.assertTrue(all(p["messages"][0]["content"].count("Known word meanings:") == 1 for p in snapshots))
        self.assertEqual(self.history.lookup("task", "release", self.topic), [])

    def test_model_connection_failure_keeps_its_own_error_and_is_not_retried_as_word_usage(self):
        with patch.object(a, "_llm_answer", return_value=None) as model, self.assertRaisesRegex(
            a.ModelResponseError, "未返回可用"
        ):
            a._class_answer(self.history, "task", "release", self.topic, {})
        model.assert_called_once()
