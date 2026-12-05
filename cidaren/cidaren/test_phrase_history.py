from collections import Counter
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from cidaren.phrase_history import _sequence, _small_orders, choose_phrase, decode_phrase_response, describe_invalid_sequence
from cidaren.task_history import TaskHistory


class PhraseHistoryTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.history = TaskHistory(Path(directory.name) / "test.sqlite3")
        self.topic = {
            "topic_mode": 32, "stem": {"content": "_ _ _", "remark": "面对面"},
            "options": [{"content": word} for word in ["face", "to", "face", "from"]],
        }
        self.ask = Mock(return_value="face,to,face")

    def record(self, answer, result, task="task", release="release"):
        attempt = self.history.begin(task, release, self.topic, answer)
        self.history.set_result(attempt, result)

    def choose(self):
        return choose_phrase(self.history, "task", "release", self.topic, self.ask)

    def test_wrong_sequence_excludes_only_that_order(self):
        self.record("face , face，to", 0)
        self.record("face,face,to", 0)
        self.record(" face, to, face ", None)
        self.record("face,to,face", 0, release="other")
        self.record("face,to,face", 0, task="other")
        self.ask.return_value = ["face", "to", "face"]
        self.assertEqual(self.choose(), {
            "answer": "face,to,face", "source": "model", "excluded": ["face,face,to"],
        })
        payload = self.ask.call_args.args[0]
        question = json.loads(payload["messages"][-1]["content"])
        self.assertEqual(question["excluded_history_count"], 1)
        self.assertNotIn("previously_graded_wrong_sequences", question)
        self.assertEqual(question["word bank"], ["face", "to", "face", "from"])
        field = payload["format"]["properties"]["phrase"]
        self.assertEqual(field["type"], "string")
        self.assertIn("face,to,face", field["enum"])
        self.assertNotIn("face,face,to", field["enum"])

    def test_verified_normalized_sequence_reused_without_model(self):
        self.record(" face ,  to，face ", 1)
        self.record("face,face,to", 0)
        self.assertEqual(self.choose(), {
            "answer": "face,to,face", "source": "history", "excluded": ["face,face,to"],
        })
        self.ask.assert_not_called()

    def test_reordered_bank_keeps_wrong_sequence_with_repeated_entries(self):
        self.record("face,face,to", 0)
        reordered = dict(self.topic, options=list(reversed(self.topic["options"])))
        result = choose_phrase(self.history, "task", "release", reordered, self.ask)
        self.assertEqual(result, {"answer": "face,to,face", "source": "model", "excluded": ["face,face,to"]})
        question = json.loads(self.ask.call_args.args[0]["messages"][-1]["content"])
        self.assertEqual(question["word bank"], ["from", "face", "to", "face"])

    def test_disputed_sequence_fails_before_model(self):
        self.record("face,to,face", 0)
        self.record("face,to,face", 1)
        with self.assertRaisesRegex(ValueError, "冲突"):
            self.choose()
        self.ask.assert_not_called()

    def test_distinct_verified_sequences_fail_before_model(self):
        self.record("face,to,face", 1)
        self.record("face,from,face", 1)
        with self.assertRaisesRegex(ValueError, "冲突"):
            self.choose()
        self.ask.assert_not_called()

    def test_decoded_translation_must_be_an_eligible_complete_order(self):
        topic = {"topic_mode": 32, "stem": {"content": 4, "remark": "房地产经纪人"},
                 "options": [{"content": w} for w in ["a", "estate", "broker", "real"]]}
        natural = "a,real,estate,broker"
        copied = "a,estate,broker,real"
        schema = {"properties": {"phrase": {"type": "string", "enum": [natural, copied]}}}
        response = {"translation": "A real estate broker.", "phrase": copied}
        self.assertEqual(decode_phrase_response(response, topic, schema), natural)
        schema["properties"]["phrase"]["enum"].remove(natural)
        self.assertEqual(decode_phrase_response(response, topic, schema), copied)
        response["translation"] = "a real estate agent"
        self.assertEqual(decode_phrase_response(response, topic, schema), copied)

    def test_decode_does_not_guess_an_ambiguous_translation(self):
        topic = {"topic_mode": 32, "stem": {"content": 2, "remark": "合成题"},
                 "options": [{"content": w} for w in ["a", "a a"]]}
        schema = {"properties": {"phrase": {"enum": ["a,a a", "a a,a"]}}}
        self.assertEqual(decode_phrase_response({"translation": "a a a", "phrase": "a a,a"}, topic, schema), "a a,a")
        self.assertIsNone(decode_phrase_response({"translation": "a a a"}, topic, schema))

    def test_words_response_shapes_keep_boundaries(self):
        schema = {"properties": {"words": {"type": "array"}}}
        for parsed, expected in [
            ({"words": ["face", "to", "face"], "translation": "literal"}, "face,to,face"),
            ({"words": "face to face"}, "face to face"),
            ({"phrase": "face,to,face"}, "face,to,face"),
            ({"translation": "face to face"}, "face to face"),
            ({"words": ["face", 2]}, None),
            (None, None),
        ]:
            with self.subTest(parsed=parsed):
                self.assertEqual(decode_phrase_response(parsed, self.topic, schema), expected)

    def test_model_cannot_repeat_wrong_or_break_inventory(self):
        self.record("face,face,to", 0)
        for answer in ("face， face ,to", "face,to,to", "face,to", "face,to,head", [1, "to", "face"]):
            with self.subTest(answer=answer), self.assertRaises(ValueError):
                self.ask.return_value = answer
                self.choose()

    def test_missing_response_is_a_model_error(self):
        self.ask.return_value = None
        with self.assertRaises(RuntimeError):
            self.choose()

    def test_free_translations_and_history_have_separate_rules(self):
        bank = Counter(["risk", "one's", "life", "to"])
        expected = ("risk", "one's", "life")
        for raw in ["RISK one’s life", "“to risk one’s life.”", '"risk oneʼs life".']:
            with self.subTest(raw=raw):
                self.assertEqual(_sequence(raw, 3, bank, model_output=True), expected)
                self.assertIsNone(_sequence(raw, 3, bank))
        self.assertEqual(_sequence("RISK，oneʼs，life", 3, bank), expected)
        self.assertEqual(_sequence("to risk one's life", 4, bank, model_output=True), ("to", *expected))
        for raw in ["to,risk,one's,life", ["to", "risk", "one's", "life"]]:
            self.assertIsNone(_sequence(raw, 3, bank, model_output=True))

    def test_spelling_and_word_boundaries_must_be_unambiguous(self):
        bank = Counter(["look forward", "to", "seeing", "look", "forward to"])
        self.assertIsNone(_sequence("look forward to seeing", 3, bank, model_output=True))
        self.assertIn("多种", describe_invalid_sequence("look forward to seeing", 3, bank))
        del bank["forward to"]
        self.assertEqual(_sequence("LOOK forward TO seeing", 3, bank, model_output=True),
                         ("look forward", "to", "seeing"))
        aliases = Counter(["US", "us"])
        self.assertIsNone(_sequence(["Us"], 1, aliases, model_output=True))
        self.assertEqual(_sequence(["US"], 1, aliases), ("US",))

    def test_two_orders_of_the_same_entries_are_still_ambiguous(self):
        bank = Counter(["a", "a a"])
        self.assertIsNone(_sequence("a a a", 2, bank, model_output=True))
        self.assertEqual(_sequence(["a a", "a"], 2, bank, model_output=True), ("a a", "a"))

    def test_diagnostics_distinguish_empty_count_unknown_and_overuse(self):
        bank = Counter(["a", "b", "c"])
        for raw, hint in [(None, "没有"), (["a", "b"], "2"), (["a", "b", "h"], "不在"),
                          (["a", "a", "b"], "重复"), ([{}, "b", "c"], "文本")]:
            with self.subTest(raw=raw):
                self.assertIn(hint, describe_invalid_sequence(raw, 3, bank))
        self.assertEqual(describe_invalid_sequence("a b c", 3, bank), "")

    def test_more_than_one_word_in_one_bank_entry(self):
        self.topic["options"] = [{"content": "look forward"}, {"content": "to"}, {"content": "seeing"}]
        self.topic["stem"] = {"content": 3, "remark": "期待见到"}
        self.ask.return_value = " look  forward, to ,seeing "
        self.assertEqual(self.choose()["answer"], "look forward,to,seeing")

    def test_invalid_count_mode_and_word_bank(self):
        for change in ({"topic_mode": 31}, {"stem": {"content": "5", "remark": "词"}},
                       {"options": [{"content": "face,to"}]}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                choose_phrase(self.history, "task", "release", {**self.topic, **change}, self.ask)
        self.ask.assert_not_called()

    def test_four_distinct_entries_generate_exactly_24_full_strings(self):
        words = ["a", "estate", "broker", "real"]
        self.topic = {"topic_mode": 32, "stem": {"content": 4, "remark": "一个房地产经纪人"},
                      "options": [{"content": w} for w in words]}
        self.ask.side_effect = ["broker,real,estate,broker"] * 2 + ["a,real,estate,broker"]
        self.assertEqual(self.choose()["answer"], "a,real,estate,broker")
        schema = self.ask.call_args.args[0]["format"]
        self.assertEqual(list(schema["properties"]), ["phrase"])
        choices = schema["properties"]["phrase"]["enum"]
        self.assertEqual(len(choices), 24)
        self.assertNotIn("broker,real,estate,broker", choices)
        self.assertTrue(all(Counter(order.split(",")) == Counter(words) for order in choices))

    def test_enum_limit_counts_distinct_orders_not_number_of_numbered_tiles(self):
        self.assertEqual(len(_small_orders(Counter(["a"] * 8 + ["b"]), 9)), 9)
        self.assertEqual(len(_small_orders(Counter(map(str, range(512))), 1)), 512)
        self.assertIsNone(_small_orders(Counter(map(str, range(513))), 1))

    def test_large_bank_recovers_one_entry_at_a_time_and_excludes_wrong_finish(self):
        words = ["as", "soon", "as", "possible", "ever", "then", "here", "once"]
        self.topic = {"topic_mode": 32, "stem": {"content": 4, "remark": "尽快"},
                      "options": [{"content": w} for w in words]}
        self.record("as,soon,as,ever", 0)
        self.ask.side_effect = ["soon,soon,soon,soon"] * 5 + ["as", "soon", "as", "possible"]
        self.assertEqual(self.choose(), {"answer": "as,soon,as,possible", "source": "model",
                                        "excluded": ["as,soon,as,ever"]})
        calls = [call.args[0] for call in self.ask.call_args_list]
        self.assertEqual(len(calls), 9)
        self.assertTrue(all("words" in call["format"]["properties"] for call in calls[2:5]))
        stage = [call["format"]["properties"]["phrase"]["enum"] for call in calls[5:]]
        self.assertIn("as", stage[1])
        self.assertNotIn("soon", stage[2])
        self.assertNotIn("as", stage[3])
        self.assertNotIn("ever", stage[3])
        self.assertIn("possible", stage[3])
        self.assertEqual(json.loads(calls[-1]["messages"][-1]["content"])["prefix_in_reading_order"],
                         ["as", "soon", "as"])

    def test_large_bank_rejects_invalid_next_tile(self):
        words = ["a", "b", "c", "d", "e", "f", "g", "h"]
        self.topic = {"topic_mode": 32, "stem": {"content": 4, "remark": "合成题"},
                      "options": [{"content": w} for w in words]}
        self.ask.side_effect = ["a,a,a,a"] * 5 + ["a", "a"]
        with self.assertRaisesRegex(ValueError, "第 2 项"):
            self.choose()
        self.assertEqual(self.ask.call_count, 7)

    def test_large_bank_stops_when_no_legal_last_entry_remains(self):
        words = list("abcdefgh")
        self.topic = {"topic_mode": 32, "stem": {"content": 4, "remark": "合成题"},
                      "options": [{"content": w} for w in words]}
        for ending in words[3:]:
            self.record("a,b,c," + ending, 0)
        self.ask.side_effect = ["a,a,a,a"] * 5 + ["a", "b", "c"]
        with self.assertRaisesRegex(ValueError, "所有合法补全"):
            self.choose()
        self.assertEqual(self.ask.call_count, 8)


if __name__ == "__main__":
    unittest.main()
