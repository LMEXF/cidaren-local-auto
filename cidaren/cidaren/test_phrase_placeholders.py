"""Check the displayed slot patterns without reading existing tasks or calling a provider."""

import json
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from cidaren import a
from cidaren.phrase_history import _word_bank
from cidaren.task_history import TaskHistory


def make_topic(template, choices=("a", "few", "at", "once"), meaning="组词"):
    return {
        "topic_mode": 32, "answer_num": 1, "stem": {"content": template, "remark": meaning},
        "options": [{"content": word, "answer_tag": i + 10} for i, word in enumerate(choices)],
    }


class PhrasePlaceholderTests(unittest.TestCase):
    def test_integer_slot_count_works_through_class_loop_and_progress_stays_bounded(self):
        topic = dict(make_topic(2, ("at", "once", "soon"), "立即"), topic_code="offline-count",
                     topic_done_num=1, topic_total=1)
        client = Mock(spec_set=["start_answer", "verify", "submit"])
        client.start_answer.return_value = {"data": topic}
        client.verify.return_value = {"data": {"answer_result": 1}}
        client.submit.return_value = {"data": {}}
        output = StringIO()
        with (
            TemporaryDirectory() as directory,
            patch.object(a, "DEFAULT_PATH", Path(directory) / "history.sqlite3"),
            patch.object(a, "_llm_answer", return_value="at once"),
            patch("socket.socket.connect", side_effect=AssertionError("Unexpected network access")),
            redirect_stdout(output),
        ):
            a.run_quiz(client, "task", "release")
        client.verify.assert_called_once_with("offline-count", "at,once")
        self.assertIn("全部完成 1/1", output.getvalue())

    def test_observed_punctuation_does_not_add_a_slot(self):
        for template, count in [
            ("_  _  ...  ", 2),
            ("_  ...    _  ...  ", 2),
            ("_  _  _  ...  ", 3),
            ("_  ...    _", 2),
            ("_  _-  _  _", 4),
            ("_  _  .    _  .    _", 4),
        ]:
            with self.subTest(template=template):
                self.assertEqual(_word_bank(make_topic(template))[2], count)

    def test_html_whitespace_fullwidth_symbols_and_legacy_counts(self):
        for template, count in [
            ("＿&nbsp;＿&nbsp;．．．", 2),
            ("_\u00a0＿\u3000_", 3),
            ("１", 1),
            (3, 3),
            ("____", 4),
            ("___ ___", 2),
        ]:
            with self.subTest(template=template):
                self.assertEqual(_word_bank(make_topic(template))[2], count)

    def test_does_not_guess_a_count_from_answer_num_or_word_bank(self):
        for template in (None, "", "&nbsp;", "...", "take _ of _", "part_number", 0, "_ _ _ _ _"):
            with self.subTest(template=template), self.assertRaises(ValueError):
                _word_bank(make_topic(template))
        missing = make_topic("")
        del missing["stem"]["content"]
        with self.assertRaises(ValueError):
            _word_bank(missing)

    def test_class_model_receives_display_template_and_current_task_history(self):
        cases = [
            ("_  ...    _  ...  ", ["at", "once", "on"], "立即", "once,at", "at,once"),
            ("_  _-  _  _", ["make", "the", "most", "of"], "充分利用", "the,make,most,of", "make,the,most,of"),
        ]
        with (
            TemporaryDirectory() as directory,
            patch("socket.socket.connect", side_effect=AssertionError("Unexpected network access")),
            patch.object(a, "get_runtime_config", side_effect=AssertionError("Unexpected credential read")),
            patch("builtins.print"),
        ):
            history = TaskHistory(Path(directory) / "synthetic.sqlite3")
            for template, choices, meaning, wrong, correct in cases:
                with self.subTest(template=template):
                    topic = make_topic(template, choices, meaning)
                    shuffled = make_topic(template, list(reversed(choices)), meaning)
                    attempt = history.begin("task", "release", topic, wrong)
                    history.set_result(attempt, 0)

                    for task, release, blocked in [
                        ("task", "release", True), ("other", "release", False), ("task", "other", False)
                    ]:
                        with self.subTest(task=task, release=release):
                            with patch.object(a, "_llm_answer", return_value=correct) as model:
                                chosen = a._class_answer(history, task, release, shuffled, {})
                            self.assertEqual(chosen, (correct, "model"))
                            model.assert_called_once()
                            settings = model.call_args.kwargs["practice_format"]
                            question = json.loads(settings["messages"][-1]["content"])
                            self.assertEqual(question["displayed_template"], template)
                            self.assertEqual(question["number of entries"], len(correct.split(",")))
                            self.assertEqual(question["word bank"], list(reversed(choices)))
                            if blocked:
                                self.assertEqual(question["excluded_history_count"], 1)
                                self.assertNotIn("previously_graded_wrong_sequences", question)
                            else:
                                self.assertEqual(question["previously_graded_wrong_sequences"], [])
                            schema = settings["response_format"]["json_schema"]["schema"]
                            self.assertEqual(schema["properties"]["phrase"]["type"], "string")
                            if blocked:
                                eligible = schema["properties"]["phrase"]["enum"]
                                self.assertIn(correct, eligible)
                                self.assertNotIn(wrong, eligible)
                            else:
                                self.assertNotIn("enum", schema["properties"]["phrase"])


if __name__ == "__main__":
    unittest.main()
