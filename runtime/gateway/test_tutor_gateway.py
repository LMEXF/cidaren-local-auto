"""Offline API checks for the local tutor aliases."""

from io import BytesIO
import json
import secrets
import unittest
from unittest.mock import patch

import tutor_gateway as gateway


class GatewayModelTests(unittest.TestCase):
    def setUp(self):
        self.token = secrets.token_urlsafe(32)
        self.app = gateway.make_app(self.token.encode("ascii"))

    def request(self, path, data=None, *, token=None):
        body = json.dumps(data).encode("utf-8") if data is not None else b""
        environ = {
            "PATH_INFO": path, "REQUEST_METHOD": "POST" if data is not None else "GET",
            "CONTENT_TYPE": "application/json", "CONTENT_LENGTH": str(len(body)),
            "wsgi.input": BytesIO(body),
        }
        if token is not None:
            environ["HTTP_AUTHORIZATION"] = "Bearer " + token
        status = []
        output = self.app(environ, lambda line, headers: status.append(int(line.split()[0])))
        decoded = json.loads(b"".join(output))
        return status[0], decoded

    @staticmethod
    def chat(model="english-tutor:4b", **options):
        return {"model": model, "messages": [{"role": "user", "content": "A test question."}], **options}

    def test_model_list_requires_authentication_and_retains_existing_aliases(self):
        for token in (None, "incorrect"):
            with self.subTest(token_missing=token is None):
                self.assertEqual(self.request("/v1/models", token=token)[0], 401)
        status, data = self.request("/v1/models", token=self.token)
        self.assertEqual(status, 200)
        self.assertCountEqual([entry["id"] for entry in data["data"]],
                              ["english-tutor:2b", "english-tutor:3b", "english-tutor:4b"])
        with patch.object(gateway, "chat_response") as upstream:
            self.assertEqual(self.request(gateway.CHAT_PATH, self.chat(), token="incorrect")[0], 401)
            upstream.assert_not_called()

    def test_authenticated_4b_instruct_structured_chat_omits_default_effort(self):
        def echo(start, body, phrase):
            self.assertIsNone(phrase)
            start("200 OK", [("Content-Type", "application/json")])
            return [body]

        response_format = {"type": "json_object"}
        with patch.object(gateway, "chat_response", side_effect=echo):
            status, forwarded = self.request(gateway.CHAT_PATH, self.chat(response_format=response_format),
                                             token=self.token)
        self.assertEqual(status, 200)
        self.assertEqual(forwarded["model"], "english-tutor:4b")
        self.assertNotIn("reasoning_effort", forwarded)
        self.assertEqual(forwarded["response_format"], response_format)

    def test_2b_and_3b_default_parameters_are_unchanged(self):
        self.assertEqual(gateway.prepare_chat(self.chat("english-tutor:2b"))["reasoning_effort"], "none")
        self.assertNotIn("reasoning_effort", gateway.prepare_chat(self.chat("english-tutor:3b")))

    def test_explicit_efforts_are_forwarded_for_every_alias(self):
        for model in gateway.MODELS:
            for effort in ("none", "low", "medium", "high"):
                with self.subTest(model=model, effort=effort):
                    payload = gateway.prepare_chat(self.chat(model, reasoning_effort=effort))
                    self.assertEqual(payload["reasoning_effort"], effort)

    def test_invalid_efforts_and_unknown_models_do_not_reach_inference(self):
        with patch.object(gateway, "chat_response") as upstream:
            for effort in ("HIGH", "max", "", True, 1, None, [], {}):
                with self.subTest(effort=effort):
                    status, data = self.request(gateway.CHAT_PATH, self.chat(reasoning_effort=effort),
                                                token=self.token)
                    self.assertEqual(status, 400)
                    self.assertIn("reasoning_effort", data["error"]["message"])
            self.assertEqual(self.request(gateway.CHAT_PATH, self.chat("not-a-tutor"), token=self.token)[0], 400)
            upstream.assert_not_called()


if __name__ == "__main__":
    unittest.main()
