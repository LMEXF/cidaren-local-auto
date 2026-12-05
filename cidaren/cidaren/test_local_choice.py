"""Offline regression tests for selecting an answer using a local practice history."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from cidaren.local_choice import choose_local
from cidaren.task_history import TaskHistory


class LocalChoiceTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.history = TaskHistory(Path(directory.name) / "practice.sqlite3")
        model = patch("cidaren.local_choice.ask_local_model", autospec=True)
        self.model = model.start()
        self.addCleanup(model.stop)
        network = patch("socket.socket.connect", side_effect=AssertionError("Offline test opened a socket"))
        network.start()
        self.addCleanup(network.stop)

        self.task, self.release = 12, 70
        self.topic = {
            "topic_mode": 11,
            "stem": {"content": "The heron {perched} on the rail.", "remark": "鹭停在栏杆上。"},
            "options": [
                {"answer_tag": 80, "content": "dug into the mud"},
                {"answer_tag": 50, "content": "rested on a support"},
                {"answer_tag": 20, "content": "dived into the pool"},
            ],
        }
        original = self.topic["options"]
        # Keep the displayed tags in position while their associated option texts move.
        self.shuffled = dict(self.topic, options=[
            {"answer_tag": position["answer_tag"], "content": original[index]["content"]}
            for position, index in zip(original, (2, 0, 1))
        ])

    def record(self, tag, result, *, task=12, release=70):
        attempt = self.history.begin(task, release, self.topic, tag)
        if result is not None:
            self.history.set_result(attempt, result)

    def choose(self):
        return choose_local(self.history, self.task, self.release, self.shuffled)

    def model_payload(self):
        self.model.assert_called_once()
        args, kwargs = self.model.call_args
        self.assertEqual(len(args), 1)
        self.assertEqual(kwargs, {})
        return args[0]

    def assert_candidates(self, payload, expected):
        schema = payload["format"]
        answer_schema = schema["properties"]["answer"] if schema.get("type") == "object" else schema
        self.assertCountEqual(answer_schema["enum"], expected)

    def test_wrong_text_moves_and_other_tasks_and_releases_stay_isolated(self):
        self.record(80, 0)
        self.record(20, 1, release=71)
        self.record(50, 0, task=13)
        self.model.return_value = "rested on a support"

        result = self.choose()

        self.assertEqual(result["source"], "model")
        self.assertEqual((result["answer"], result["index"]), ("rested on a support", 2))
        self.assertEqual(result["excluded"], ["dug into the mud"])
        payload = self.model_payload()
        self.assert_candidates(payload, ["dived into the pool", "rested on a support"])
        user_message, = [message["content"] for message in payload["messages"] if message["role"] == "user"]
        question = json.loads(user_message)
        self.assertEqual(question["question"], self.topic["stem"]["content"])
        self.assertEqual(question["context"], self.topic["stem"]["remark"])
        self.assertEqual(question["choices_in_display_order"], [opt["content"] for opt in self.shuffled["options"]])
        self.assertEqual(question["previously_graded_wrong"], ["dug into the mud"])
        self.assertCountEqual(question["eligible_choices"], ["dived into the pool", "rested on a support"])

    def test_verified_correct_reuses_the_text_at_its_current_position(self):
        self.record(50, 1)
        self.record(80, 0)

        result = self.choose()

        self.assertEqual(result["source"], "history")
        self.assertEqual((result["answer"], result["index"]), ("rested on a support", 2))
        self.assertEqual(result["excluded"], ["dug into the mud"])
        self.model.assert_not_called()

    def test_unverified_attempt_stays_in_the_model_candidates(self):
        self.record(80, None)
        self.model.return_value = "dug into the mud"

        result = self.choose()

        self.assertEqual((result["answer"], result["index"]), ("dug into the mud", 1))
        self.assertEqual(result["source"], "model")
        self.assertEqual(result["excluded"], [])
        self.assert_candidates(self.model_payload(), [opt["content"] for opt in self.shuffled["options"]])

    def test_all_candidates_verified_wrong_stops_before_model_call(self):
        for option in self.topic["options"]:
            self.record(option["answer_tag"], 0)

        with self.assertRaises(ValueError):
            self.choose()
        self.model.assert_not_called()

    def test_separate_wrong_attempts_accumulate_by_content(self):
        self.record(20, 0)
        self.record(80, 0)
        self.model.return_value = "rested on a support"
        result = self.choose()
        self.assertCountEqual(result["excluded"], ["dived into the pool", "dug into the mud"])
        self.assertEqual(result["index"], 2)
        self.assert_candidates(self.model_payload(), ["rested on a support"])

    def test_model_returning_an_excluded_option_is_rejected(self):
        self.record(80, 0)
        self.model.return_value = "dug into the mud"

        with self.assertRaises(ValueError):
            self.choose()
        self.assert_candidates(self.model_payload(), ["dived into the pool", "rested on a support"])
