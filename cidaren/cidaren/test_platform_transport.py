"""Exercise replay boundaries and grade persistence with scripted in-memory responses."""

from copy import deepcopy
import json
from pathlib import Path
import ssl
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import requests

from cidaren import a, config
from cidaren.task_history import TaskHistory


def response(status=200, body=None, *, malformed=False):
    reply = requests.Response()
    reply.status_code = status
    reply.url = "https://offline.invalid/exercise"
    reply._content = b"{" if malformed else json.dumps({"data": {}} if body is None else body).encode()
    return reply


class PlatformTransportTests(unittest.TestCase):
    def setUp(self):
        for target in ("socket.socket.connect", "socket.getaddrinfo"):
            self.enterContext(patch(target, side_effect=AssertionError("Unexpected network access")))
        for module, name in ((a, "get_runtime_config"), (config, "load_env_file"), (a, "_bank_load"), (a, "_bank_save")):
            self.enterContext(patch.object(module, name, side_effect=AssertionError(f"Unexpected {name}")))
        self.sleep = self.enterContext(patch.object(a.time, "sleep"))
        self.enterContext(patch("builtins.print"))
        self.enterContext(patch.object(a, "_sign", side_effect=lambda payload: f"offline-{payload['timestamp']}"))
        self.client = a.Client.__new__(a.Client)
        self.client.s = Mock(spec=requests.Session)
        self.client.s.verify = a.certifi.where()

    def test_only_known_read_endpoints_retry_transient_failures(self):
        operations = (
            (self.client.task_info, (1, 2), self.client.s.get),
            (self.client.chose_word_list, (1,), self.client.s.get),
            (self.client.study_task_list, (), self.client.s.get),
            (self.client.study_task_info, (1, "course", 3), self.client.s.get),
            (self.client.study_chose_word_list, (1, "course", 3), self.client.s.get),
            (self.client.page_task, (), self.client.s.post),
        )
        for operation, args, send in operations:
            with self.subTest(operation=operation.__name__):
                send.reset_mock()
                send.side_effect = [requests.ReadTimeout(), response(body={"data": {"ok": True}})]
                self.assertEqual(operation(*args), {"data": {"ok": True}})
                self.assertEqual(send.call_count, 2)
                for request in send.call_args_list:
                    self.assertEqual(request.kwargs["timeout"], (10, 30))
                    self.assertEqual(request.kwargs.get("verify", self.client.s.verify), a.certifi.where())

    def test_read_retries_eof_connection_retryable_http_and_non_json_only_three_times(self):
        ssl_eof = requests.exceptions.SSLError(ssl.SSLEOFError("EOF occurred in violation of protocol"))
        for failure in [ssl_eof, requests.exceptions.ChunkedEncodingError("response ended mid-body"),
                        requests.ConnectionError("connection lost"), response(malformed=True),
                        *(response(code) for code in (429, 500, 502, 503, 504))]:
            with self.subTest(cause=repr(failure)):
                send = self.client.s.get
                send.reset_mock()
                send.side_effect = [failure, failure, failure, response()]
                with self.assertRaises(a.PlatformRequestError) as raised:
                    self.client.task_info(1, 2)
                self.assertNotIsInstance(raised.exception, a.PlatformResultUncertain)
                self.assertEqual(send.call_count, 3)

    def test_read_client_errors_and_untrusted_certificates_stop_immediately(self):
        bad_cert = requests.exceptions.SSLError(ssl.SSLCertVerificationError("certificate verify failed"))
        for failure in (response(400), response(401), response(403), response(404), bad_cert):
            with self.subTest(cause=repr(failure)):
                send = self.client.s.get
                send.reset_mock()
                send.side_effect = [failure, response()]
                with self.assertRaises(a.PlatformRequestError) as raised:
                    self.client.task_info(1, 2)
                self.assertNotIsInstance(raised.exception, a.PlatformResultUncertain)
                send.assert_called_once()

    def test_fresh_payload_per_read_attempt_preserves_callers_input(self):
        for method, path, field in (
            ("get", "/Student/ClassTask/Info", "params"), ("post", "/Student/ClassTask/PageTask", "json"),
        ):
            with self.subTest(method=method):
                request_data = {"example": [1, 2]}
                original = deepcopy(request_data)
                send = getattr(self.client.s, method)
                send.side_effect = [response(503), response()]
                with patch.object(a, "_ms", side_effect=[101, 202]):
                    getattr(self.client, "_" + method)(path, request_data)
                first, second = (call.kwargs[field] for call in send.call_args_list)
                self.assertIsNot(first, second)
                self.assertEqual([first["timestamp"], second["timestamp"]], [101, 202])
                if field == "json":
                    self.assertEqual((first["sign"], second["sign"]), ("offline-101", "offline-202"))
                self.assertEqual(request_data, original)

    def test_state_changing_or_unknown_requests_are_never_replayed_on_read_timeout(self):
        operations = (
            (self.client.start_answer, (1, 2), self.client.s.get),
            (self.client.study_start_answer, (1, "course", 3), self.client.s.get),
            (self.client.verify, ("offline-question", 20), self.client.s.post),
            (self.client.submit, ("offline-question", 10), self.client.s.post),
            (self.client.study_verify, ("offline-question", 20), self.client.s.post),
            (self.client.study_submit, ("offline-question", 10), self.client.s.post),
            (self.client.signin, (), self.client.s.post),
            (self.client._post, ("/offline/unclassified", {}), self.client.s.post),
        )
        for operation, args, send in operations:
            with self.subTest(operation=operation.__name__):
                send.reset_mock()
                send.side_effect = [requests.ReadTimeout(), response()]
                with self.assertRaises(a.PlatformResultUncertain):
                    operation(*args)
                send.assert_called_once()
                self.assertEqual(send.call_args.kwargs["timeout"], (10, 60))
        self.sleep.assert_not_called()

    def test_session_uses_verified_ca_bundle(self):
        with patch.object(a.requests, "Session") as create:
            client = a.Client("offline", "offline", "offline")
        self.assertIs(client.s, create.return_value)
        self.assertEqual(client.s.verify, a.certifi.where())

    def prepare_quiz(self):
        directory = self.enterContext(TemporaryDirectory())
        path = Path(directory) / "quiz.sqlite3"
        self.enterContext(patch.object(a, "DEFAULT_PATH", path))
        self.enterContext(patch.object(a, "_class_answer", return_value=(20, "model")))
        topic = {"topic_mode": 11, "topic_code": "offline-question",
                 "stem": {"content": "The leaf was {small}."},
                 "options": [{"answer_tag": 80, "content": "huge"}, {"answer_tag": 20, "content": "tiny"}]}
        self.client.s.get.return_value = response(body={"data": topic})
        return TaskHistory(path), topic

    def test_missing_or_unknown_grade_stops_before_save_and_preserves_unknown_history(self):
        history, topic = self.prepare_quiz()
        for release, grade in enumerate(({}, {"answer_result": 7}, {"answer_result": True}, {"answer_result": "1"})):
            with self.subTest(grade=grade):
                send = self.client.s.post
                send.reset_mock()
                send.side_effect = [response(body={"data": grade}), response()]
                with self.assertRaises(a.PlatformRequestError):
                    a.run_quiz(self.client, 1, release)
                send.assert_called_once()
                self.assertTrue(send.call_args.args[0].endswith("/VerifyAnswer"))
                self.assertEqual(history.lookup(1, release, topic), [{"answer": "tiny", "result": "unknown", "count": 1}])

    def test_save_timeout_keeps_grade_and_does_not_verify_or_save_twice(self):
        history, topic = self.prepare_quiz()
        self.client.s.post.side_effect = [response(body={"data": {"answer_result": 1}}), requests.ReadTimeout()]
        with self.assertRaises(a.PlatformResultUncertain):
            a.run_quiz(self.client, 1, 2)
        self.assertEqual([call.args[0].rsplit("/", 1)[-1] for call in self.client.s.post.call_args_list],
                         ["VerifyAnswer", "SubmitAnswerAndSave"])
        self.assertEqual(history.lookup(1, 2, topic), [{"answer": "tiny", "result": "correct", "count": 1}])

    def test_lost_verification_response_leaves_attempt_ungraded_and_unsaved(self):
        history, topic = self.prepare_quiz()
        self.client.s.post.side_effect = requests.ReadTimeout()
        with self.assertRaises(a.PlatformResultUncertain):
            a.run_quiz(self.client, 1, 2)
        self.client.s.post.assert_called_once()
        self.assertTrue(self.client.s.post.call_args.args[0].endswith("/VerifyAnswer"))
        self.assertEqual(history.lookup(1, 2, topic), [{"answer": "tiny", "result": "unknown", "count": 1}])


if __name__ == "__main__":
    unittest.main()
