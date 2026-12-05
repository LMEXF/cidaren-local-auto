"""Verify local-model backpressure without a clock delay or a network connection."""

from email.utils import formatdate
import unittest
from unittest.mock import patch

from cidaren import a, config
from cidaren.test_model_recovery import completion, wire


def busy(retry_after=None):
    response = wire(429, "{}")
    if retry_after is not None:
        response.headers["Retry-After"] = retry_after
    return response


class RequestBackpressureTests(unittest.TestCase):
    def setUp(self):
        for target in ("socket.socket.connect", "socket.getaddrinfo"):
            self.enterContext(patch(target, side_effect=AssertionError("Unexpected network access")))
        self.enterContext(patch.object(config, "load_env_file", side_effect=AssertionError("Read configuration")))
        self.enterContext(patch.object(a, "get_runtime_config", return_value={
            "LLM_URL": "http://127.0.0.1:1/v1", "LLM_KEY": "offline", "LLM_MODEL": "offline",
        }))
        self.sleep = self.enterContext(patch.object(a.time, "sleep"))
        self.post = self.enterContext(patch.object(a.requests, "post"))
        self.enterContext(patch("builtins.print"))
        self.topic = {"topic_mode": 11, "stem": {"content": "Which word is a noun?"},
                      "options": [{"content": "tree"}, {"content": "quickly"}]}

    def answer(self):
        return a._llm_answer(self.topic, {}, raise_on_error=True)

    def test_retry_after_parses_finite_delays_and_http_dates(self):
        now = 1_750_000_000
        expires = formatdate(now + 17, usegmt=True)
        past = formatdate(now - 60, usegmt=True)
        with patch.object(a.time, "time", return_value=now):
            for raw, expected in (
                ("0", 0), ("9", 9), (" 4.75 ", 4.75), (expires, 17), (past, 0),
                (None, None), ("", None), ("tomorrow", None), ("-4", None),
                ("NaN", None), ("inf", None), ("-Infinity", None),
            ):
                with self.subTest(raw=raw):
                    self.assertEqual(a._retry_after_seconds(busy(raw)), expected)

    def test_repeated_429_uses_exponential_wait_and_three_total_attempts(self):
        self.post.side_effect = [busy(), busy("0"), busy("1")]
        with self.assertRaisesRegex(a.ModelResponseError, "429"):
            self.answer()
        self.assertEqual(self.post.call_count, 3)
        self.assertEqual(self.sleep.call_count, 2)
        for pause, base in zip(self.sleep.call_args_list, (5, 10)):
            delay = pause.args[0]
            self.assertGreaterEqual(delay, base)
            self.assertLessEqual(delay, base + 0.5)

    def test_larger_retry_after_and_30_second_boundary_are_respected(self):
        self.post.side_effect = [busy("12.5"), busy("30"), completion("0")]
        self.assertEqual(self.answer(), 0)
        self.assertEqual(self.post.call_count, 3)
        self.assertEqual([pause.args[0] for pause in self.sleep.call_args_list], [12.5, 30])

    def test_over_budget_http_date_reports_wait_without_an_early_retry(self):
        now = 1_750_000_000
        self.post.return_value = busy(formatdate(now + 75, usegmt=True))
        with patch.object(a.time, "time", return_value=now):
            with self.assertRaisesRegex(a.ModelResponseError, "75"):
                self.answer()
        self.post.assert_called_once()
        self.sleep.assert_not_called()


if __name__ == "__main__":
    unittest.main()
