import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from cidaren.phrase_history import choose_phrase
from cidaren.task_history import TaskHistory


def exercise(words):
    return {
        "topic_mode": 32, "answer_num": 1,
        "stem": {"content": "_ _ _", "remark": "活化石"},
        "options": [{"content": word} for word in words],
    }


class NaturalPhraseTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.history = TaskHistory(Path(folder.name) / "history.sqlite3")
        self.topic = exercise(["living", "a", "fossil", "stone"])

    def test_changed_distractors_keep_the_previous_wrong_sequence(self):
        previous = exercise(["old", "fossil", "living", "a"])
        entry = self.history.begin("task", "release", previous, "living,fossil,a")
        self.history.set_result(entry, 2)
        other = self.history.begin("other", "release", self.topic, "a,living,fossil")
        self.history.set_result(other, 2)
        model = Mock(return_value="a living fossil")
        selected = choose_phrase(self.history, "task", "release", self.topic, model)
        self.assertEqual(selected, {"answer": "a,living,fossil", "source": "model",
                                    "excluded": ["living,fossil,a"]})
        model.assert_called_once()
        payload = model.call_args.args[0]
        eligible = payload["format"]["properties"]["phrase"]["enum"]
        self.assertIn("a,living,fossil", eligible)
        self.assertNotIn("living,fossil,a", eligible)
        question = json.loads(payload["messages"][-1]["content"])
        self.assertEqual(question["excluded_history_count"], 1)
        self.assertNotIn("previously_graded_wrong_sequences", question)

    def test_missing_article_is_reported_before_retrying_natural_english(self):
        self.topic["options"] = [{"content": word} for word in ("living", "a", "fossil")]
        prompts = []

        def answer(payload):
            prompts.append(json.loads(payload["messages"][-1]["content"]))
            return "living fossil" if len(prompts) == 1 else "a living fossil"

        selected = choose_phrase(self.history, "task", "release", self.topic, answer)
        self.assertEqual(selected["answer"], "a,living,fossil")
        self.assertEqual(prompts[1]["invalid_model_outputs"][0]["missing_entries"], ["a"])

    def test_a_previously_correct_phrase_unavailable_in_this_bank_is_skipped(self):
        previous = exercise(["a", "living", "fossil"])
        entry = self.history.begin("task", "release", previous, "a,living,fossil")
        self.history.set_result(entry, 1)
        changed = exercise(["a", "relic", "living"])
        model = Mock(return_value="a living relic")
        selected = choose_phrase(self.history, "task", "release", changed, model)
        self.assertEqual(selected["answer"], "a,living,relic")
        self.assertEqual(selected["source"], "model")
        model.assert_called_once()

    def test_synonym_outside_the_bank_reports_the_required_original_entry(self):
        topic = exercise(["scheme", "a", "savings"])
        topic["stem"]["remark"] = "储蓄计划"
        prompts = []

        def answer(payload):
            prompts.append(json.loads(payload["messages"][-1]["content"]))
            return "a savings plan" if len(prompts) == 1 else "a savings scheme"

        selected = choose_phrase(self.history, "task", "release", topic, answer)
        self.assertEqual(selected["answer"], "a,savings,scheme")
        self.assertEqual(prompts[1]["invalid_model_outputs"][0]["missing_entries"], ["scheme"])

    def test_natural_english_still_cannot_repeat_a_graded_wrong_order(self):
        entry = self.history.begin("task", "release", self.topic, "living,fossil,a")
        self.history.set_result(entry, 2)
        model = Mock(side_effect=["living fossil a", "a living fossil"])
        selected = choose_phrase(self.history, "task", "release", self.topic, model)
        self.assertEqual(selected["answer"], "a,living,fossil")
        self.assertEqual(model.call_count, 2)
