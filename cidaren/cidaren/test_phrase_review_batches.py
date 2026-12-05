"""Offline coverage of bounded reviews of complete word-bank candidates."""

from collections import Counter
from contextlib import redirect_stdout
from io import StringIO
from itertools import permutations
import json
import unittest
from unittest.mock import Mock, patch

from cidaren import a
from cidaren import phrase_history as phrases


def question(tiles, count, wrong=()):
    return {"Chinese expression": "合成测试题", "displayed_template": str(count),
            "number of entries": count, "word bank": tiles,
            "previously_graded_wrong_sequences": [x.split(",") for x in wrong]}


def user_message(payload):
    return json.loads(payload["messages"][-1]["content"])


def candidates(payload):
    return [entry["answer"] for entry in user_message(payload)["eligible_candidates"]]


def message_bytes(payload):
    return len(json.dumps(payload["messages"], ensure_ascii=False).encode("utf-8"))


class PhraseReviewBatchTests(unittest.TestCase):
    def setUp(self):
        self.tiles = list("abcde")
        self.orders = [",".join(p) for p in permutations(self.tiles)]
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("Offline test opened a socket")))
        self.enterContext(redirect_stdout(StringIO()))

    def test_whole_reviews_of_65_and_80_fit_without_repeating_wrong_sequences(self):
        for n in (65, 80):
            with self.subTest(candidate_count=n):
                remaining, wrong = self.orders[:n], self.orders[n:]
                payload = phrases._candidate_review(question(self.tiles, 5, wrong), remaining)
                self.assertIsNotNone(payload)
                shown = user_message(payload)
                self.assertCountEqual(candidates(payload), remaining)
                self.assertEqual(set(payload["format"]["properties"]["phrase"]["enum"]), set(remaining))
                self.assertEqual(shown["excluded_history_count"], len(wrong))
                self.assertNotIn("previously_graded_wrong_sequences", shown)
                self.assertLessEqual(message_bytes(payload), 8192)

    def test_84_candidates_are_covered_once_and_only_final_winner_leaves_quiz_loop(self):
        remaining, wrong = self.orders[:84], self.orders[84:]
        q = question(self.tiles, 5, wrong)
        budget = message_bytes(phrases._candidate_review(q, remaining[:32])) + 8
        topic = {"topic_mode": 32, "topic_code": "synthetic-phrase",
                 "stem": {"content": "5", "remark": q["Chinese expression"]},
                 "options": [{"content": tile} for tile in self.tiles]}
        history = Mock(spec_set=["lookup", "begin", "set_result"])
        history.lookup.return_value = [{"answer": s, "result": "wrong", "count": 1} for s in wrong]
        client = Mock(spec_set=["start_answer", "verify", "submit"])
        client.start_answer.return_value = {"data": topic}
        client.verify.return_value = {"data": {"answer_result": 1}}
        client.submit.return_value = {"data": {}}
        panels, winners = [], []
        target = remaining[75]

        def select(_topic, _defs, *, practice_format, **kwargs):
            client.verify.assert_not_called()
            client.submit.assert_not_called()
            history.begin.assert_not_called()
            self.assertLessEqual(message_bytes(practice_format), budget)
            panel = candidates(practice_format)
            self.assertLessEqual(len(panel), 32)
            self.assertEqual(len(panel), len(set(panel)))
            panels.append(panel)
            pick = target if target in panel else panel[0]
            winners.append(pick)
            return pick

        with (patch.object(phrases, "_REVIEW_MAX_BYTES", budget),
              patch.object(a, "TaskHistory", return_value=history),
              patch.object(a, "get_runtime_config", side_effect=AssertionError("Read credentials")),
              patch.object(a, "_llm_answer", side_effect=select)):
            a.run_quiz(client, 12, 70)
        self.assertEqual([len(panel) for panel in panels], [32, 32, 20, 3])
        self.assertCountEqual([s for panel in panels[:-1] for s in panel], remaining)
        self.assertCountEqual(panels[-1], winners[:-1])
        self.assertEqual(winners[-1], target)
        history.begin.assert_called_once_with(12, 70, topic, target)
        client.verify.assert_called_once_with("synthetic-phrase", target)
        client.submit.assert_called_once()

    def test_globally_eligible_answer_from_another_batch_is_rejected(self):
        q = question(list("abcd"), 1)
        ask = Mock(return_value="d")  # Valid for this word bank, but absent from the first pair.
        with patch.object(phrases, "_REVIEW_BATCH_SIZE", 2), self.assertRaises(ValueError):
            phrases._choose_candidate_batches(q, list("abcd"), 1, Counter("abcd"), ask)
        self.assertEqual(ask.call_count, 3)
        for call in ask.call_args_list:
            self.assertEqual(candidates(call.args[0]), ["a", "b"])

    def test_utf8_byte_budget_and_optional_feedback_never_remove_candidates(self):
        q = question(["甲", "乙", "丙", "丁"], 2)
        remaining = ["甲,乙", "乙,丙", "丙,丁"]
        payload = phrases._candidate_review(q, remaining)
        shown = user_message(payload)
        floor = message_bytes(payload)
        self.assertLess(len(json.dumps(payload["messages"], ensure_ascii=False)), floor)
        with patch.object(phrases, "_REVIEW_MAX_BYTES", floor - 1):
            self.assertIsNone(phrases._candidate_review(q, remaining))
            batches = phrases._candidate_batches(q, remaining)
            self.assertGreater(len(batches), 1)
            self.assertCountEqual([item for batch in batches for item in batch], remaining)
            for batch in batches:
                self.assertLessEqual(message_bytes(phrases._candidate_review(q, batch)), floor - 1)
        rejected = [{"answer": "无效" * 160}, {"answer": "错"}]
        with patch.object(phrases, "_REVIEW_MAX_BYTES", floor + 48):
            phrases._set_phase_feedback(payload, shown, rejected)
            self.assertEqual(user_message(payload)["invalid_model_outputs"], rejected[-1:])
            self.assertCountEqual(candidates(payload), remaining)
            self.assertLessEqual(message_bytes(payload), floor + 48)
        with patch.object(phrases, "_REVIEW_MAX_BYTES", floor):
            phrases._set_phase_feedback(payload, shown, rejected)
            self.assertEqual(user_message(payload)["invalid_model_outputs"], [])
            self.assertCountEqual(candidates(payload), remaining)
            self.assertEqual(message_bytes(payload), floor)

    def test_one_oversized_candidate_cannot_be_silently_skipped(self):
        q = question(["short"], 1)
        with patch.object(phrases, "_REVIEW_MAX_BYTES", 1600):
            self.assertIsNotNone(phrases._candidate_review(q, ["short"]))
            self.assertIsNone(phrases._candidate_batches(q, ["short", "词" * 600]))

    def test_exact_32_call_limit_stops_before_the_33rd_comparison(self):
        for n in (33, 34):
            with self.subTest(n=n):
                words = [f"entry{i:02}" for i in range(n)]
                ask = Mock(side_effect=lambda payload: candidates(payload)[0])
                args = (question(words, 1), words, 1, Counter(words), ask)
                with patch.object(phrases, "_REVIEW_BATCH_SIZE", 2):
                    if n == 33:
                        self.assertEqual(phrases._choose_candidate_batches(*args), words[0])
                    else:
                        with self.assertRaisesRegex(ValueError, "调用上限"):
                            phrases._choose_candidate_batches(*args)
                self.assertEqual(ask.call_count, 32)
