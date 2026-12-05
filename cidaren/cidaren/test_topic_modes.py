"""Exercise unfamiliar vocabulary question modes without a platform or model connection."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from cidaren import a
from cidaren.local_choice import choose_local
from cidaren.question_identity import question_identity
from cidaren.task_history import TaskHistory


class TopicModeTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = Path(directory.name) / "synthetic.sqlite3"
        self.history = TaskHistory(self.db)
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("Unexpected network access")))
        self.enterContext(patch.object(a, "get_runtime_config", side_effect=AssertionError("Read real settings")))
        self.topic = {
            "topic_mode": 22, "topic_code": "synthetic-first", "answer_num": 1,
            "stem": {"content": "dim", "remark": None},
            "options": [{"answer_tag": tag, "content": text}
                        for tag, text in [(10, "大量的"), (20, "暗淡的"), (30, "庞大的"), (40, "空的")]],
        }

    def test_unfamiliar_and_unspecified_modes_preserve_mode_in_prompt(self):
        for change in [{"topic_mode": 22}, {"topic_mode": 21}, {"topic_mode": 41},
                       {"topic_mode": 1234}, {"topic_mode": None}, {}]:
            with self.subTest(change=change):
                topic = {key: value for key, value in self.topic.items() if key != "topic_mode"}
                topic.update(change)
                model = Mock(return_value="暗淡的")
                result = choose_local(self.history, "task-a", "release", topic, ask_model=model)
                self.assertEqual(result["index"], 1)
                prompt = json.loads(model.call_args.args[0]["messages"][-1]["content"])
                self.assertEqual(prompt["topic_mode"], change.get("topic_mode"))

    def test_unknown_numeric_mode_requires_an_explicit_single_answer(self):
        model = Mock()
        for answer_num in (None, 2):
            topic = {**self.topic, "topic_mode": 41, "answer_num": answer_num}
            if answer_num is None:
                del topic["answer_num"]
            with self.subTest(topic=topic), self.assertRaises(ValueError):
                choose_local(self.history, "task-a", "release", topic, ask_model=model)
        model.assert_not_called()

    def test_known_mode_22_accepts_null_remark_without_an_answer_count(self):
        topic = {key: value for key, value in self.topic.items() if key != "answer_num"}
        result = choose_local(self.history, "task-a", "release", topic, ask_model=Mock(return_value="暗淡的"))
        self.assertEqual((result["answer"], result["index"]), ("暗淡的", 1))

    def test_unknown_mode_cannot_fall_back_with_unreadable_or_identical_choices(self):
        model = Mock()
        for options in ([{"content": "暗淡的"}, {"image": "drawing"}],
                        [{"content": "暗淡的"}, {"content": " 暗淡的 "}]):
            with self.subTest(options=options), self.assertRaises(ValueError):
                choose_local(self.history, "task-a", "release", {**self.topic, "topic_mode": 41, "options": options},
                             ask_model=model)
        model.assert_not_called()

    def test_numeric_mode_string_normalizes_and_preserves_question_identity(self):
        text_mode = {**self.topic, "topic_mode": "22"}
        self.assertEqual(question_identity(text_mode), question_identity(self.topic))
        normalized = a._get_topic({"data": {"topic_info": text_mode}})
        self.assertIs(type(normalized["topic_mode"]), int)
        self.assertEqual(normalized["topic_mode"], 22)

    def test_missing_options_on_unknown_mode_reports_the_missing_structure(self):
        topic = {key: value for key, value in {**self.topic, "topic_mode": 41}.items() if key != "options"}
        model = Mock()
        with self.assertRaisesRegex(ValueError, "选项|候选"):
            choose_local(self.history, "task-a", "release", topic, ask_model=model)
        model.assert_not_called()

    def test_word_order_questions_stay_on_the_phrase_path(self):
        model = Mock()
        with self.assertRaises(ValueError):
            choose_local(self.history, "task-a", "release", {**self.topic, "topic_mode": 32}, ask_model=model)
        model.assert_not_called()

    def test_list_remarks_require_explicit_multi_selection_context(self):
        topic = {**self.topic, "topic_mode": 31,
                 "stem": {**self.topic["stem"], "remark": [{"relation": "暗淡的"}]}, "answer_num": 2}
        model = Mock(return_value="暗淡的")
        with self.assertRaises(ValueError):
            choose_local(self.history, "task-a", "release", topic, ask_model=model)
        model.assert_not_called()
        for already_selected in ([], ["庞大的"]):
            with self.subTest(already_selected=already_selected):
                result = choose_local(self.history, "task-a", "release", topic,
                                      ask_model=model, selected=already_selected)
                self.assertEqual(result["answer"], "暗淡的")
                prompt = json.loads(model.call_args.args[0]["messages"][-1]["content"])
                self.assertEqual(prompt["already_selected"], already_selected)

    def test_two_rounds_reassign_tags_and_isolate_tasks(self):
        self.enterContext(patch.object(a, "DEFAULT_PATH", self.db))
        self.enterContext(patch.object(a, "_sleep"))
        self.enterContext(patch("builtins.print"))
        model = self.enterContext(patch.object(a, "_llm_answer"))

        def model_choice(topic, definitions, *, practice_format, raise_on_error=False):
            self.assertTrue(raise_on_error)
            prompt = json.loads(practice_format["messages"][-1]["content"])
            self.assertEqual(prompt["topic_mode"], 22)
            choices = practice_format["response_format"]["json_schema"]["schema"]["properties"]["answer"]["enum"]
            answer = "大量的" if "大量的" in choices else "暗淡的"
            return [option["content"] for option in topic["options"]].index(answer)

        model.side_effect = model_choice
        shuffled = {**self.topic, "topic_code": "synthetic-shuffled",
                    "options": [{"answer_tag": 10, "content": "暗淡的"},
                                {"answer_tag": 20, "content": "空的"},
                                {"answer_tag": 30, "content": "大量的"},
                                {"answer_tag": 40, "content": "庞大的"}]}
        # The gold answer is the displayed definition, independent of index and tag.
        for topic, task, expected, tag in [
            (self.topic, "task-a", "大量的", 10), (shuffled, "task-a", "暗淡的", 10),
            (shuffled, "task-b", "大量的", 30)
        ]:
            with self.subTest(task=task, expected=expected):
                by_tag = {option["answer_tag"]: option["content"] for option in topic["options"]}
                client = Mock(spec_set=["start_answer", "verify", "submit"])
                client.start_answer.return_value = {"data": topic}
                client.verify.side_effect = lambda code, tag: {"data": {"answer_result": int(by_tag[tag] == "暗淡的")}}
                client.submit.return_value = {"data": {}}
                a.run_quiz(client, task, "release")
                client.verify.assert_called_once_with(topic["topic_code"], tag)
                self.assertEqual(by_tag[client.verify.call_args.args[1]], expected)
                client.submit.assert_called_once()
        self.assertEqual(model.call_count, 3)


if __name__ == "__main__":
    unittest.main()
