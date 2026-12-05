"""Offline regression tests for historical contextual-definition questions."""

import json
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from cidaren.local_choice import choose_local
from cidaren.question_identity import definition_option_key, definition_option_keys, question_identity
from cidaren.task_history import TaskHistory


OLD = ("a. 相对应的；相类似的", "vt. 与…相当；与…相似", "n. 结果；后果")
CURRENT = ("n. 后果；结果", "a. 相类似的；相对应的", "vt. 与…相似；与…相当")


def topic(texts, *, sentence="The two plans are {comparable}.", mode=11):
    return {
        "topic_mode": mode,
        "stem": {"content": sentence, "remark": "两份计划可以相比。"},
        "options": [{"content": text, "answer_tag": tag} for text, tag in zip(texts, (80, 20, 50))],
    }


class DefinitionHistoryTests(unittest.TestCase):
    def setUp(self):
        for target in ("socket.create_connection", "socket.socket.connect"):
            block = patch(target, side_effect=AssertionError("Unexpected network access"))
            block.start()
            self.addCleanup(block.stop)
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "attempts.sqlite3"
        self.history = TaskHistory(self.path)
        self.current = topic(CURRENT)

    def legacy_attempt(self, answer_tag, grade, *, null_option_remarks=False):
        original = topic(OLD)
        record = self.history.begin("task", "release", original, answer_tag)
        self.history.set_result(record, grade)
        # The historical serializer treated the leading 'a. ' as an option
        # label, keeping display order and preserving the original gloss text.
        options = [{"content": text} for text in OLD]
        if null_option_remarks:
            for option in options:
                option["remark"] = None
        signature = json.dumps({
            "options": options,
            "stem": original["stem"],
            "topic_mode": 11,
        }, ensure_ascii=False, sort_keys=True)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE attempts SET question_id = ? WHERE id = ?", (signature, record))
        return signature

    def raw_attempts(self):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute("""
                SELECT question_id, displayed_options, submitted_answer, answer_text, result, result_code
                FROM attempts ORDER BY id
            """).fetchall()

    def test_legacy_verdicts_map_to_current_text_without_rewriting_evidence(self):
        signature = self.legacy_attempt(20, 2)
        self.legacy_attempt(80, 1)
        before = self.raw_attempts()
        self.assertEqual(before[0][0], signature)
        self.assertEqual(json.loads(before[0][1]), topic(OLD)["options"])
        self.assertEqual(before[0][2:], ("20", OLD[1], 0, "2"))
        self.assertEqual(before[1][2:], ("80", OLD[0], 1, "1"))

        self.assertEqual(self.history.lookup("task", "release", self.current), [
            {"answer": CURRENT[1], "result": "correct", "count": 1},
            {"answer": CURRENT[2], "result": "wrong", "count": 1},
        ])
        model = Mock(side_effect=AssertionError("Verified answer should be reused"))
        chosen = choose_local(self.history, "task", "release", self.current, ask_model=model)
        self.assertEqual((chosen["source"], chosen["index"], chosen["answer"]), ("history", 1, CURRENT[1]))
        self.assertEqual(chosen["excluded"], [CURRENT[2]])
        self.assertEqual(self.current["options"][chosen["index"]]["answer_tag"], 20)
        model.assert_not_called()
        self.assertEqual(self.raw_attempts(), before)

    def test_legacy_wrong_removed_from_model_candidates_after_shuffle(self):
        self.legacy_attempt(20, 2)
        model = Mock(side_effect=["other", CURRENT[0]])
        chosen = choose_local(self.history, "task", "release", self.current, ask_model=model)
        self.assertEqual(model.call_count, 2)
        self.assertEqual(model.call_args_list[0].args[0]["operation"], "part_of_speech")
        payload = model.call_args.args[0]
        self.assertEqual(payload["format"]["properties"]["answer"]["enum"], list(CURRENT[:2]))
        self.assertEqual(chosen["excluded"], [CURRENT[2]])
        self.assertEqual((chosen["source"], chosen["index"]), ("model", 0))

    def test_null_legacy_option_remark_matches_omission_but_not_a_new_hint(self):
        signature = self.legacy_attempt(20, 2, null_option_remarks=True)
        self.assertEqual(self.history.lookup("task", "release", self.current), [
            {"answer": CURRENT[2], "result": "wrong", "count": 1},
        ])
        with_hint = topic(CURRENT)
        with_hint["options"][2]["remark"] = "此处强调数量相当。"
        self.assertEqual(self.history.lookup("task", "release", with_hint), [])
        self.assertEqual(self.raw_attempts()[0][0], signature)

    def test_changed_question_task_release_or_gloss_does_not_match_legacy_record(self):
        self.legacy_attempt(80, 1)
        for task_id, release_id, changed in (
            ("other", "release", self.current),
            ("task", "other", self.current),
            ("task", "release", topic(CURRENT, sentence="Are those effects {comparable}?")),
            ("task", "release", topic((CURRENT[0], "a. 相近的；相对应的", CURRENT[2]))),
            ("task", "release", topic((CURRENT[0], "n. 相类似的；相对应的", CURRENT[2]))),
            ("task", "release", topic((CURRENT[0], CURRENT[1], "vi. 与…相似；与…相当"))),
        ):
            with self.subTest(task=task_id, release=release_id, changed=changed):
                self.assertEqual(self.history.lookup(task_id, release_id, changed), [])

    def test_gloss_key_sorts_exact_senses_preserving_pos_and_multiplicity(self):
        key = definition_option_key("a. 相类似的；相对应的；相类似的")
        self.assertIsNotNone(key)
        self.assertEqual(key, definition_option_key("a. 相类似的 ; 相类似的； 相对应的 "))
        self.assertNotEqual(key, definition_option_key("a. 相对应的；相类似的"))
        self.assertNotEqual(key, definition_option_key("n. 相对应的；相类似的；相类似的"))
        self.assertNotEqual(definition_option_key("vt. 相当；相似"), definition_option_key("vi. 相似；相当"))
        self.assertEqual(definition_option_keys(self.current), [definition_option_key(text) for text in CURRENT])
        self.assertEqual(question_identity(self.current), question_identity(topic(OLD)))

    def test_reading_labels_and_position_references_keep_display_order(self):
        examples = (
            (("A. A city", "B. A river", "C. A road"), "Choose the correct description."),
            (("a) A city", "b) A river", "c) A road"), "Choose the correct description."),
            (CURRENT, "Choose the definition indicated by option A."),
            (("n. 结果", "n. 原因", "n. 以上选项均可"), "Choose the best description."),
        )
        for texts, sentence in examples:
            with self.subTest(texts=texts, sentence=sentence):
                original = topic(texts, sentence=sentence)
                shuffled = topic(tuple(reversed(texts)), sentence=sentence)
                self.assertIsNone(definition_option_keys(original))
                self.assertNotEqual(question_identity(original), question_identity(shuffled))

    def test_ambiguous_or_out_of_scope_definitions_do_not_enter_normalization(self):
        for first in ("a. 相似的；n. 类比", "a. 相似的（形状；大小）；相近的", "好看的；漂亮的"):
            with self.subTest(first=first):
                self.assertIsNone(definition_option_keys(topic((first, CURRENT[0], CURRENT[2]))))
        self.assertIsNone(definition_option_keys(topic(CURRENT, mode=22)))

        ambiguous = topic((OLD[0], CURRENT[1], OLD[2]))
        shuffled = topic((CURRENT[1], OLD[0], OLD[2]))
        self.assertIsNone(definition_option_keys(ambiguous))
        attempt = self.history.begin("task", "release", ambiguous, 80)
        self.history.set_result(attempt, 1)
        self.assertEqual(self.history.lookup("task", "release", shuffled), [])


if __name__ == "__main__":
    unittest.main()
