"""Check the two-stage vocabulary decision without reading config or using the network."""

from contextlib import ExitStack
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from cidaren import a, config, local_choice
from cidaren.task_history import TaskHistory


LABELS = {"noun", "verb", "adjective", "adverb", "other"}
GLOSSES = ("n. 相似处", "a. 平行的", "vt. 与…相似")
SENTENCE = "They drew two {parallel} lines."


def question(sentence=SENTENCE, glosses=GLOSSES):
    return {
        "topic_code": "offline-definition",
        "topic_mode": 11,
        "stem": {"content": sentence, "remark": "这个中文上下文只用于选择释义。"},
        "options": [
            {"content": text, "answer_tag": tag}
            for text, tag in zip(glosses, (80, 20, 50, 36, 27))
        ],
    }


class DefinitionPartOfSpeechTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        path = Path(stack.enter_context(TemporaryDirectory())) / "history.sqlite3"
        self.history = TaskHistory(path)
        stack.enter_context(patch.object(a, "DEFAULT_PATH", path))
        for target in ("socket.socket.connect", "socket.create_connection", "socket.getaddrinfo"):
            stack.enter_context(patch(target, side_effect=AssertionError("Unexpected network access")))
        for module, name in ((a, "get_runtime_config"), (config, "get_runtime_config"), (config, "load_env_file"),
                             (a, "_bank_load"), (a, "_bank_save")):
            stack.enter_context(patch.object(module, name, side_effect=AssertionError(f"Unexpected {name}")))

    def choose(self, topic, model):
        return local_choice.choose_local(self.history, "task", "release", topic, ask_model=model)

    def test_classification_uses_sentence_alone_and_unique_matching_gloss(self):
        for sentence, label, index in (
            (SENTENCE, "adjective", 1),
            ("I see a {parallel} between these books.", "noun", 0),
            ("His story {paralleled} hers.", "verb", 2),
        ):
            with self.subTest(sentence=sentence):
                model = Mock(side_effect=[label])
                chosen = self.choose(question(sentence), model)
                self.assertEqual((chosen["source"], chosen["index"], chosen["answer"]),
                                 ("model", index, GLOSSES[index]))
                model.assert_called_once()
                payload = model.call_args.args[0]
                self.assertEqual(payload["operation"], "part_of_speech")
                self.assertEqual(set(payload["format"]["properties"]), {"part_of_speech"})
                self.assertEqual(set(payload["format"]["properties"]["part_of_speech"]["enum"]), LABELS)
                self.assertEqual(payload["format"]["required"], ["part_of_speech"])
                user, = [m["content"] for m in payload["messages"] if m["role"] == "user"]
                self.assertEqual(sentence, user)
                self.assertNotRegex(json.dumps(payload["messages"], ensure_ascii=False), r"[\u3400-\u9fff]")

    def test_verb_class_keeps_transitive_intransitive_and_generic_verb_glosses(self):
        glosses = ("n. 相似处", "vi. 奔跑", "vt. 经营", "v. 运行")
        model = Mock(side_effect=["verb", glosses[2]])
        chosen = self.choose(question("She {runs} a shop.", glosses), model)
        self.assertEqual(model.call_count, 2)
        final = model.call_args.args[0]
        self.assertEqual(final["format"]["properties"]["answer"]["enum"], list(glosses[1:]))
        self.assertEqual(chosen["index"], 2)

    def test_other_or_missing_pos_falls_back_only_to_remaining_eligible_choices(self):
        item = question()
        attempt = self.history.begin("task", "release", item, 50)
        self.history.set_result(attempt, 2)
        for label in ("other", "adverb", "verb"):
            with self.subTest(label=label):
                model = Mock(side_effect=[label, GLOSSES[0]])
                chosen = self.choose(item, model)
                self.assertEqual(model.call_count, 2)
                schema = model.call_args.args[0]["format"]
                self.assertEqual(schema["properties"]["answer"]["enum"], list(GLOSSES[:2]))
                self.assertEqual(chosen["excluded"], [GLOSSES[2]])
                self.assertEqual(chosen["answer"], GLOSSES[0])

    def test_verified_answer_bypasses_both_model_calls(self):
        item = question()
        attempt = self.history.begin("task", "release", item, 20)
        self.history.set_result(attempt, 1)
        model = Mock(side_effect=AssertionError("The graded answer is available"))
        chosen = self.choose(item, model)
        self.assertEqual((chosen["source"], chosen["index"]), ("history", 1))
        model.assert_not_called()

    def test_unmarked_or_one_class_candidates_use_only_answer_schema(self):
        cases = (
            question(glosses=("相似处", "平行的", "相类似")),
            question(glosses=("n. 平行线", "n. 相似处", "n. 差异")),
            question("They drew two parallel lines."),
            question("They {drew} two {parallel} lines."),
        )
        for item in cases:
            with self.subTest(options=item["options"]):
                model = Mock(side_effect=[item["options"][0]["content"]])
                self.assertEqual(self.choose(item, model)["index"], 0)
                model.assert_called_once()
                self.assertEqual(set(model.call_args.args[0]["format"]["properties"]), {"answer"})

    def test_class_adapter_maps_classifier_to_current_tag_without_reference_leakage(self):
        references = {"parallel": ["REFERENCE-MUST-STAY-OUT-OF-POS"]}
        with patch.object(a, "_llm_answer", return_value="adjective") as model, patch("builtins.print"):
            answer = a._class_answer(self.history, "task", "release", question(), references)
        self.assertEqual(answer, (20, "model"))
        model.assert_called_once()
        wire = model.call_args.kwargs["practice_format"]
        messages = json.dumps(wire["messages"], ensure_ascii=False)
        self.assertNotIn("REFERENCE-MUST-STAY-OUT-OF-POS", messages)
        self.assertNotRegex(messages, r"[\u3400-\u9fff]")
        self.assertIn(SENTENCE, messages)
        self.assertEqual(set(wire["response_format"]["json_schema"]["schema"]["properties"]), {"part_of_speech"})

    def test_invalid_classifier_response_cannot_create_or_submit_an_attempt(self):
        item = question()
        client = Mock(spec_set=["start_answer", "verify", "submit"])
        client.start_answer.return_value = {"data": item}
        with patch.object(a, "_llm_answer", return_value="some noun maybe"), patch("builtins.print"):
            with self.assertRaises((ValueError, RuntimeError)):
                a.run_quiz(client, "task", "release")
        client.verify.assert_not_called()
        client.submit.assert_not_called()
        self.assertEqual(self.history.lookup("task", "release", item), [])

    def test_openai_decoder_requires_a_label_in_the_supplied_enum(self):
        model = Mock(return_value="noun")
        item = question()
        self.choose(item, model)
        schema = model.call_args.args[0]["format"]
        for document, expected in (
            ({"part_of_speech": "noun"}, "noun"),
            ({"part_of_speech": "adjective"}, "adjective"),
            ({"part_of_speech": "not a label"}, None),
            ({"part_of_speech": True}, None),
            ({"part_of_speech": None}, None),
            ({"part_of_speech": "noun", "answer": GLOSSES[0]}, None),
            ({"answer": "noun"}, None),
        ):
            with self.subTest(document=document):
                response = Mock()
                response.json.return_value = {"choices": [{"finish_reason": "stop", "message": {
                    "content": json.dumps(document)}}]}
                if expected is not None:
                    self.assertEqual(a._decode_model_response(response, item, True, schema), expected)
                else:
                    with self.assertRaises(a.ModelResponseError):
                        a._decode_model_response(response, item, True, schema)

    def test_verb_class_does_not_drop_auxiliary_in_favor_of_a_different_verb_sense(self):
        glosses = ("aux. 能够", "v. 把…装罐", "n. 罐头")
        model = Mock(side_effect=["verb", glosses[0]])
        chosen = self.choose(question("She {can} swim.", glosses), model)
        self.assertEqual(chosen["answer"], glosses[0])
        self.assertEqual(model.call_count, 2)
        self.assertEqual(model.call_args.args[0]["format"]["properties"]["answer"]["enum"], list(glosses[:2]))

    def test_native_ollama_receives_classifier_schema_without_internal_operation(self):
        answer_bytes = json.dumps({"message": {"content": json.dumps({"part_of_speech": "adjective"})}})
        response = BytesIO(answer_bytes.encode())
        response.status = 200
        with patch.object(local_choice.http.client, "HTTPConnection", autospec=True) as create:
            connection = create.return_value
            connection.getresponse.return_value = response
            chosen = local_choice.choose_local(self.history, "task", "release", question())
        self.assertEqual(chosen["answer"], GLOSSES[1])
        connection.request.assert_called_once()
        request = connection.request.call_args
        body = request.args[2] if len(request.args) > 2 else request.kwargs["body"]
        payload = json.loads(body)
        self.assertNotIn("operation", payload)
        self.assertEqual(set(payload["format"]["properties"]), {"part_of_speech"})


if __name__ == "__main__":
    unittest.main()
