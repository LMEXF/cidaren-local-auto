"""Compare complete expressions after a mistake, with task-scoped exclusions."""

import copy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from cidaren import a
from cidaren.phrase_history import choose_phrase
from cidaren.task_history import TaskHistory


class PhraseCandidateReviewTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.history = TaskHistory(Path(folder) / "history.sqlite3")
        self.topic = {
            "topic_mode": 32, "stem": {"content": "_ _ _ _", "remark": "对……产生兴趣"},
            "options": [{"content": word} for word in ("an", "in", "take", "interest")],
        }

    def record_wrong(self, answer, task="task", release="release"):
        entry = self.history.begin(task, release, self.topic, answer)
        self.history.set_result(entry, 2)

    def test_second_round_compares_full_expressions_before_repeating_free_word_order(self):
        first = Mock(return_value="an interest take in")
        selected = choose_phrase(self.history, "task", "release", self.topic, first)
        self.record_wrong(selected["answer"])
        reordered = {**self.topic, "options": list(reversed(self.topic["options"]))}
        second = Mock(return_value="take,an,interest,in")
        self.assertEqual(choose_phrase(self.history, "task", "release", reordered, second)["answer"],
                         "take,an,interest,in")
        second.assert_called_once()
        payload = second.call_args.args[0]
        question = json.loads(payload["messages"][-1]["content"])
        candidates = question["eligible_candidates"]
        self.assertIn({"phrase": "take an interest in", "answer": "take,an,interest,in"}, candidates)
        self.assertNotIn("an,interest,take,in", [c["answer"] for c in candidates])
        self.assertEqual(payload["format"]["properties"]["phrase"]["enum"],
                         [c["answer"] for c in candidates])
        self.assertEqual(question["excluded_history_count"], 1)
        self.assertNotIn("previously_graded_wrong_sequences", question)

    def test_candidate_order_stays_stable_when_bank_order_changes(self):
        self.record_wrong("an,interest,take,in")
        snapshots = []

        def select(payload):
            snapshots.append(copy.deepcopy(payload))
            return "take,an,interest,in"

        for choices in (self.topic["options"], list(reversed(self.topic["options"]))):
            choose_phrase(self.history, "task", "release", {**self.topic, "options": choices}, select)
        lists = [json.loads(p["messages"][-1]["content"])["eligible_candidates"] for p in snapshots]
        self.assertEqual(lists[0], lists[1])

    def test_other_tasks_and_releases_keep_their_own_ungraded_choices(self):
        self.record_wrong("take,an,interest,in", task="other")
        self.record_wrong("take,an,interest,in", release="other")
        model = Mock(return_value="take an interest in")
        selected = choose_phrase(self.history, "task", "release", self.topic, model)
        self.assertEqual(selected["answer"], "take,an,interest,in")
        question = json.loads(model.call_args.args[0]["messages"][-1]["content"])
        self.assertEqual(question["previously_graded_wrong_sequences"], [])
        self.assertNotIn("eligible_candidates", question)

    def test_class_callback_retains_candidate_comparison_and_raw_tile_spelling(self):
        self.topic["options"][-1]["content"] += "\u00a0"
        self.record_wrong("an,interest\u00a0,take,in")
        with patch.object(a, "_llm_answer", return_value="take,an,interest,in") as model, patch("builtins.print"):
            answer, source = a._class_answer(self.history, "task", "release", self.topic, {})
        self.assertEqual((answer, source), ("take,an,interest\u00a0,in", "model"))
        settings = model.call_args.kwargs["practice_format"]
        question = json.loads(settings["messages"][-1]["content"])
        self.assertIn({"phrase": "take an interest in", "answer": "take,an,interest,in"},
                      question["eligible_candidates"])

    def test_provider_ignoring_exclusions_cannot_remove_candidates_on_retry(self):
        wrong = "an,interest,take,in"
        self.record_wrong(wrong)
        snapshots = []

        def select(payload):
            snapshots.append(copy.deepcopy(payload))
            return wrong if len(snapshots) == 1 else "take,an,interest,in"

        with patch("builtins.print"):
            selected = choose_phrase(self.history, "task", "release", self.topic, select)
        self.assertEqual(selected["answer"], "take,an,interest,in")
        self.assertEqual(len(snapshots), 2)
        questions = [json.loads(p["messages"][-1]["content"]) for p in snapshots]
        self.assertEqual(questions[0]["eligible_candidates"], questions[1]["eligible_candidates"])
        self.assertEqual(questions[1]["invalid_model_outputs"][0]["answer"], wrong)
        self.assertNotIn(wrong, snapshots[1]["format"]["properties"]["phrase"]["enum"])
