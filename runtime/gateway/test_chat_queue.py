"""Exercise WSGI admission and cleanup using a controlled, in-process upstream."""

from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import json
from queue import Queue
import threading
import unittest
from unittest.mock import Mock, patch

import tutor_gateway as gateway


class Response(BytesIO):
    status = 200

    def __init__(self, content=b"{}", content_type="application/json"):
        super().__init__(content)
        self.content_type = content_type

    def getheader(self, name, default=None):
        return self.content_type if name == "Content-Type" else default


class ControlledUpstream:
    def __init__(self):
        self.started = Queue()
        self.gates = {}
        self.lock = threading.Lock()
        self.running = 0
        self.peak = 0

    def connection(self, *args, **kwargs):
        conn = Mock()

        def request(method, path, *, body, headers):
            name = json.loads(body)["messages"][0]["content"]
            with self.lock:
                self.running += 1
                self.peak = max(self.peak, self.running)
            self.started.put(name)
            if name in self.gates and not self.gates[name].wait(5):
                raise AssertionError(f"Timed out releasing test request {name}")

        def close():
            with self.lock:
                self.running -= 1

        conn.request.side_effect = request
        conn.getresponse.side_effect = Response
        conn.close.side_effect = close
        return conn


class ChatQueueTests(unittest.TestCase):
    def setUp(self):
        self.app = gateway.make_app(b"offline-test-token")
        self.upstream = ControlledUpstream()
        connection = patch.object(gateway.http.client, "HTTPConnection", side_effect=self.upstream.connection)
        self.connection = connection.start()
        self.addCleanup(connection.stop)

    def use_limits(self, active, waiting, timeout):
        slots = gateway.ChatSlots(active, waiting, timeout)
        change = patch.object(gateway, "CHAT_SLOTS", slots)
        change.start()
        self.addCleanup(change.stop)
        # Signal exactly when a request reaches the condition wait, without sleeps.
        self.waiting = threading.Event()
        wait = slots._changed.wait

        def observed_wait(timeout=None):
            self.waiting.set()
            return wait(timeout)

        observe = patch.object(slots._changed, "wait", side_effect=observed_wait)
        observe.start()
        self.addCleanup(observe.stop)

    def open_request(self, name, *, path=gateway.CHAT_PATH, token="offline-test-token", stream=False):
        body = json.dumps({"model": "english-tutor:4b", "stream": stream,
                           "messages": [{"role": "user", "content": name}]}).encode()
        headers = []
        environ = {"PATH_INFO": path, "REQUEST_METHOD": "POST" if path == gateway.CHAT_PATH else "GET",
                   "HTTP_AUTHORIZATION": "Bearer " + token, "wsgi.input": BytesIO(body),
                   "CONTENT_TYPE": "application/json", "CONTENT_LENGTH": str(len(body))}
        output = self.app(environ, lambda status, fields: headers.append((int(status.split()[0]), dict(fields))))
        return headers, output

    def request(self, name, **kwargs):
        headers, output = self.open_request(name, **kwargs)
        body = b"".join(output)
        status, fields = headers[0]
        return status, fields, json.loads(body)

    def assert_busy(self, result):
        status, fields, data = result
        self.assertEqual(status, 429)
        self.assertGreater(int(fields["Retry-After"]), 0)
        self.assertIn("Retry-After", fields["Access-Control-Expose-Headers"])
        self.assertEqual(data["error"]["type"], "rate_limit_error")

    def test_full_execution_and_wait_queue_respect_fifo_while_control_routes_respond(self):
        self.assertGreater(gateway.HTTP_WORKERS, gateway.MAX_ACTIVE_CHATS + gateway.MAX_WAITING_CHATS)
        self.use_limits(3, 2, 4)
        self.upstream.gates = {name: threading.Event() for name in ("one", "two", "three", "four", "five")}
        with ThreadPoolExecutor(max_workers=gateway.HTTP_WORKERS) as workers:
            try:
                active = [workers.submit(self.request, name) for name in ("one", "two", "three")]
                self.assertCountEqual([self.upstream.started.get(timeout=2) for _ in active],
                                      ["one", "two", "three"])
                four = workers.submit(self.request, "four")
                self.assertTrue(self.waiting.wait(2))
                self.waiting.clear()
                five = workers.submit(self.request, "five")
                self.assertTrue(self.waiting.wait(2))

                self.assert_busy(workers.submit(self.request, "overflow").result(timeout=2))
                health = workers.submit(self.request, "", path="/health").result(timeout=2)
                self.assertEqual((health[0], health[2]["status"]), (200, "ok"))
                denied = workers.submit(self.request, "unauthorized", token="wrong").result(timeout=2)
                self.assertEqual(denied[0], 401)
                self.assertEqual(self.connection.call_count, 3)

                self.upstream.gates["one"].set()
                self.assertEqual(self.upstream.started.get(timeout=2), "four")
                self.upstream.gates["four"].set()
                self.assertEqual(self.upstream.started.get(timeout=2), "five")
            finally:
                for gate in self.upstream.gates.values():
                    gate.set()
            for result in [*active, four, five]:
                self.assertEqual(result.result(timeout=2)[0], 200)
        self.assertEqual(self.upstream.peak, 3)
        self.assertEqual(self.upstream.running, 0)

    def test_timeout_returns_retry_after_and_does_not_occupy_the_queue(self):
        self.use_limits(1, 1, 0.08)
        gate = self.upstream.gates["active"] = threading.Event()
        with ThreadPoolExecutor(max_workers=2) as workers:
            active = workers.submit(self.request, "active")
            try:
                self.assertEqual(self.upstream.started.get(timeout=2), "active")
                self.assert_busy(workers.submit(self.request, "expired").result(timeout=2))
                self.waiting.clear()
                replacement = workers.submit(self.request, "replacement")
                self.assertTrue(self.waiting.wait(2))
            finally:
                gate.set()
            self.assertEqual(active.result(timeout=2)[0], 200)
            self.assertEqual(replacement.result(timeout=2)[0], 200)
        self.assertEqual(self.connection.call_count, 2)

    def test_upstream_failure_releases_capacity_including_constructor_failure(self):
        self.use_limits(1, 0, 0)
        for stage in ("constructor", "request", "getresponse", "read"):
            with self.subTest(stage=stage):
                conn = Mock()
                stream = Response()
                if stage == "constructor":
                    self.connection.side_effect = ConnectionError("constructor failed")
                else:
                    self.connection.side_effect = None
                    self.connection.return_value = conn
                    conn.getresponse.return_value = stream
                    target = stream if stage == "read" else conn
                    with patch.object(target, stage, side_effect=TimeoutError("upstream timed out")):
                        self.assertEqual(self.request("failure")[0], 504)
                    conn.close.assert_called_once()
                if stage == "constructor":
                    self.assertEqual(self.request("failure")[0], 502)
                self.connection.side_effect = self.upstream.connection
                self.assertEqual(self.request("next")[0], 200)

    def test_closing_stream_before_exhaustion_closes_upstream_and_admits_next_request(self):
        self.use_limits(1, 1, 3)
        stream = Response(b"data: first\n\n" + b"x" * 20000, "text/event-stream")
        conn = Mock()
        conn.getresponse.return_value = stream
        self.connection.side_effect = None
        self.connection.return_value = conn
        headers, output = self.open_request("stream", stream=True)
        self.assertTrue(next(output).startswith(b"data: first"))
        self.assertEqual(headers[0][0], 200)
        self.connection.side_effect = self.upstream.connection
        with ThreadPoolExecutor(max_workers=1) as workers:
            next_request = workers.submit(self.request, "next")
            try:
                self.assertTrue(self.waiting.wait(2))
            finally:
                # WSGI closes the iterator when a disconnected client cannot be written to.
                output.close()
            self.assertEqual(next_request.result(timeout=2)[0], 200)
        conn.close.assert_called_once()
        self.assertTrue(stream.closed)


if __name__ == "__main__":
    unittest.main()
