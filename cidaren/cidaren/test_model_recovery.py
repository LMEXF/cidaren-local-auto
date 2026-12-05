"""Offline checks for the model client's bounded retries and failure reporting."""

from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from io import StringIO
import json
import unittest
from unittest.mock import Mock, patch

import requests

from cidaren import a


def wire(status, body):
    response = requests.Response()
    response.status_code = status
    response.url = "http://127.0.0.1:1/v1/chat/completions"
    response.encoding = "utf-8"
    response._content = body.encode("utf-8")
    return response


def completion(content, reason="stop"):
    return wire(200, json.dumps({
        "choices": [{"finish_reason": reason, "message": {"role": "assistant", "content": content}}],
    }))


class ModelRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.key = "synthetic-recovery-secret"
        self.enterContext(patch.object(a, "get_runtime_config", return_value={
            "LLM_URL": "http://127.0.0.1:1/v1", "LLM_KEY": self.key, "LLM_MODEL": "synthetic",
        }))
        self.enterContext(patch.object(a.time, "sleep"))
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("Unexpected network call")))
        self.post = self.enterContext(patch.object(a.requests, "post"))
        self.output = StringIO()
        self.enterContext(redirect_stdout(self.output))
        self.enterContext(redirect_stderr(self.output))
        self.topic = {
            "topic_mode": 22, "topic_code": "synthetic-recovery-question",
            "stem": {"content": "Choose the meaning of tiny.", "remark": None},
            "options": [{"content": "huge"}, {"content": "small"}],
        }
        self.settings = {
            "messages": [{"role": "system", "content": "Choose the matching English definition."},
                         {"role": "user", "content": "tiny: huge or small?"}],
            "max_tokens": 32, "temperature": 0,
            "response_format": {"type": "json_schema", "json_schema": {
                "name": "task_answer", "strict": True, "schema": {
                    "type": "object", "properties": {
                        "clue": {"type": "string"}, "answer": {"type": "string", "enum": ["huge", "small"]},
                    }, "required": ["clue", "answer"], "additionalProperties": False,
                },
            }},
        }
        self.valid = completion('{"clue":"It describes something very small.","answer":"small"}')

    def queue(self, *responses):
        self.sent = []
        sequence = iter(responses)

        def send(url, **kwargs):
            self.assertEqual(url, "http://127.0.0.1:1/v1/chat/completions")
            self.assertEqual(kwargs["headers"]["Authorization"], "Bearer " + self.key)
            self.sent.append(deepcopy(kwargs["json"]))
            return next(sequence)

        self.post.side_effect = send

    def answer(self):
        return a._llm_answer(self.topic, {}, practice_format=self.settings, raise_on_error=True)

    def tearDown(self):
        self.assertNotIn(self.key, self.output.getvalue())
        self.assertNotIn("Authorization: Bearer", self.output.getvalue())

    def test_transient_http_failures_retry_once_when_next_reply_succeeds(self):
        for status in (429, 500, 502, 503, 504):
            with self.subTest(status=status):
                self.queue(wire(status, "temporary service error"), self.valid)
                self.assertEqual(self.answer(), 1)
                self.assertEqual(len(self.sent), 2)

    def test_invalid_responses_are_retried_instead_of_manufacturing_answers(self):
        bad = {
            "outer JSON": wire(200, "bad upstream response reflecting Authorization: Bearer " + self.key),
            "missing choices": wire(200, "{}"),
            "empty choices": wire(200, '{"choices":[]}'),
            "empty content": completion("  "),
            # Closing these delimiters would silently select "huge" rather than requesting a fresh reply.
            "cut off answer": completion('{"answer":"huge'),
        }
        for cause, response in bad.items():
            with self.subTest(cause=cause):
                self.queue(response, self.valid)
                self.assertEqual(self.answer(), 1)
                self.assertEqual(len(self.sent), 2)

    def test_truncation_retry_gets_more_tokens_and_only_the_required_answer(self):
        original = deepcopy(self.settings)
        # Even a parseable partial response cannot be trusted when the provider marks it as cut off.
        self.queue(completion('{"answer":"huge"}', "length"), completion('{"answer":"small"}'))
        self.assertEqual(self.answer(), 1)
        self.assertEqual(len(self.sent), 2)
        first, retried = self.sent
        self.assertGreater(retried["max_tokens"], first["max_tokens"])
        shape = retried["response_format"]["json_schema"]["schema"]
        self.assertEqual(list(shape["properties"]), ["answer"])
        self.assertEqual(shape["required"], ["answer"])
        self.assertEqual(shape["properties"]["answer"]["enum"], ["huge", "small"])
        self.assertEqual(self.settings, original)

    def test_truncation_does_not_double_an_already_excessive_budget(self):
        self.settings["max_tokens"] = 1_000_000
        original = deepcopy(self.settings)
        self.queue(completion('{"answer":"s', "length"), completion('{"answer":"small"}'))
        self.assertEqual(self.answer(), 1)
        self.assertLessEqual(self.sent[1]["max_tokens"], 4096)
        self.assertEqual(self.settings, original)

    def test_model_errors_are_opt_in_and_do_not_expose_credentials(self):
        rejected = wire(401, "Authorization: Bearer " + self.key)
        self.queue(rejected)
        with self.assertRaises(a.ModelResponseError) as error:
            self.answer()
        self.assertEqual(len(self.sent), 1)
        self.assertIn("401", str(error.exception))
        self.assertNotIn(self.key, str(error.exception))
        self.queue(rejected)
        self.assertIsNone(a._llm_answer(self.topic, {}, practice_format=self.settings))
        self.assertEqual(len(self.sent), 1)

    def test_one_budget_across_http_and_parse_errors_fails_before_history_or_submission(self):
        self.queue(wire(500, "temporary service error"), wire(200, "broken outer JSON"),
                   completion('{"answer":"small', "length"))
        client = Mock(spec_set=["start_answer", "verify", "submit"])
        client.start_answer.return_value = {"data": self.topic}
        history = Mock()
        history.lookup.return_value = []
        with patch.object(a, "TaskHistory", return_value=history), self.assertRaises(a.ModelResponseError) as err:
            a.run_quiz(client, "synthetic-task", "synthetic-release")
        self.assertTrue(str(err.exception).strip())
        self.assertEqual(len(self.sent), 3)
        first = self.sent[0]
        self.assertGreaterEqual(first["max_tokens"], 256)
        self.assertEqual(list(first["response_format"]["json_schema"]["schema"]["properties"]), ["answer"])
        history.begin.assert_not_called()
        client.verify.assert_not_called()
        client.submit.assert_not_called()

    def test_current_question_survives_http_and_json_failures_with_one_recorded_answer(self):
        self.queue(wire(500, "temporary error"), completion('{"answer":"sma', "length"),
                   completion('{"answer":"small"}'))
        client = Mock(spec_set=["start_answer", "verify", "submit"])
        client.start_answer.return_value = {"data": self.topic}
        client.verify.return_value = {"data": {"answer_result": 1}}
        client.submit.return_value = {"data": {}}
        history = Mock()
        history.lookup.return_value = []
        history.begin.return_value = 123
        with patch.object(a, "TaskHistory", return_value=history):
            a.run_quiz(client, "synthetic-task", "synthetic-release")
        self.assertEqual(len(self.sent), 3)
        history.begin.assert_called_once_with("synthetic-task", "synthetic-release", self.topic, 1)
        history.set_result.assert_called_once_with(123, 1)
        client.verify.assert_called_once_with("synthetic-recovery-question", 1)
        client.submit.assert_called_once()


if __name__ == "__main__":
    unittest.main()
