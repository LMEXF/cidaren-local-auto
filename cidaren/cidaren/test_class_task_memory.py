"""Exercise the class quiz loop using only an in-memory client and a temporary database."""

from contextlib import ExitStack
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, call, patch

from cidaren import a
from cidaren.task_history import TaskHistory


def options(*pairs):
    return [{"answer_tag": tag, "content": text} for tag, text in pairs]


def offline_client(topic, *verdicts):
    client = Mock(spec_set=["start_answer", "verify", "submit"])
    client.start_answer.return_value = {"data": topic}
    client.verify.side_effect = [{"data": verdict} for verdict in verdicts]
    client.submit.return_value = {"data": {}}
    return client


class ClassTaskMemoryTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        path = Path(stack.enter_context(TemporaryDirectory())) / "test.sqlite3"
        self.history = TaskHistory(path)
        stack.enter_context(patch.object(a, "DEFAULT_PATH", path))
        stack.enter_context(patch("socket.socket.connect", side_effect=AssertionError("Network access")))
        stack.enter_context(patch("socket.getaddrinfo", side_effect=AssertionError("DNS access")))
        for name in ("get_runtime_config", "_bank_load", "_bank_save"):
            stack.enter_context(patch.object(a, name, side_effect=AssertionError(f"Unexpected {name}")))
        stack.enter_context(patch.object(a, "_sleep"))
        stack.enter_context(patch("builtins.print"))
        self.model = stack.enter_context(patch.object(a, "_llm_answer", autospec=True))
        self.initial = {
            "topic_code": "synthetic-round-one",
            "topic_mode": 11,
            "stem": {"content": "The butterfly {alighted} on her sleeve.", "remark": ""},
            "options": options((80, "drifted"), (20, "landed"), (50, "climbed")),
        }
        self.shuffled = dict(self.initial, topic_code="synthetic-round-two",
                             options=options((80, "climbed"), (20, "drifted"), (50, "landed")))

    def record(self, topic, tag, result, task=12, release=70):
        entry = self.history.begin(task, release, topic, tag)
        self.history.set_result(entry, result)

    def last_question(self):
        payload = self.model.call_args.kwargs["practice_format"]
        user, = [msg for msg in payload["messages"] if msg["role"] == "user"]
        return json.loads(user["content"])

    def test_wrong_choice_moves_between_rounds_and_other_assignments_are_isolated(self):
        self.record(self.initial, 50, 1, task=13)
        self.record(self.initial, 20, 0, release=71)
        self.model.side_effect = [0, 2]
        first = offline_client(self.initial, {"answer_result": 2, "answer_corrects": [20]})
        a.run_quiz(first, 12, 70)
        first.verify.assert_called_once_with("synthetic-round-one", 80)
        first.submit.assert_called_once()

        second = offline_client(self.shuffled, {"answer_result": 1})
        a.run_quiz(second, 12, 70)
        second.verify.assert_called_once_with("synthetic-round-two", 50)
        second.submit.assert_called_once()
        self.assertEqual(self.model.call_count, 2)
        prompt = self.last_question()
        self.assertEqual(prompt["choices_in_display_order"], ["climbed", "drifted", "landed"])
        self.assertEqual(prompt["previously_graded_wrong"], ["drifted"])
        self.assertCountEqual(prompt["eligible_choices"], ["climbed", "landed"])
        rows = self.history.lookup(12, 70, self.shuffled)
        self.assertCountEqual([(r["answer"], r["result"]) for r in rows],
                              [("drifted", "wrong"), ("landed", "correct")])

        self.model.reset_mock()
        answer, source = a._class_answer(self.history, 12, 70, self.initial, {})
        self.assertEqual((answer, source), (20, "history"))
        self.model.assert_not_called()

    def test_model_reselecting_a_previous_wrong_answer_stops_before_verification(self):
        self.record(self.initial, 80, 0)
        self.model.return_value = 1  # "drifted" moved from tag 80 to tag 20.
        client = offline_client(self.shuffled)
        with self.assertRaises(ValueError):
            a.run_quiz(client, 12, 70)
        client.verify.assert_not_called()
        client.submit.assert_not_called()
        self.assertEqual(self.history.lookup(12, 70, self.shuffled),
                         [{"answer": "drifted", "result": "wrong", "count": 1}])

    def test_collocation_reuses_one_confirmed_choice_then_asks_for_the_next(self):
        topic = {
            "topic_code": "synthetic-pair",
            "topic_mode": 31, "answer_num": 2,
            "stem": {"content": "draw", "remark": [{"relation": "verb + object"}]},
            "options": options((80, "a map"), (20, "a meeting"), (50, "a line"), (90, "a party")),
        }
        old = dict(topic, options=options((80, "a meeting"), (20, "a map"), (50, "a party"), (90, "a line")))
        self.record(old, 20, 1)
        self.record(old, 80, 0)
        self.record(old, 90, None)
        self.model.return_value = 2
        client = offline_client(topic,
                                {"answer_result": 1, "over_status": 0, "topic_code": "next-pick"},
                                {"answer_result": 1, "over_status": 1})
        a.run_quiz(client, 12, 70)
        self.assertEqual(client.verify.call_args_list, [call("synthetic-pair", 80), call("next-pick", 50)])
        client.submit.assert_called_once()
        self.model.assert_called_once()
        prompt = self.last_question()
        self.assertEqual(prompt["already_selected"], ["a map"])
        self.assertEqual(prompt["previously_graded_wrong"], ["a meeting"])
        self.assertCountEqual(prompt["eligible_choices"], ["a line", "a party"])


if __name__ == "__main__":
    unittest.main()
