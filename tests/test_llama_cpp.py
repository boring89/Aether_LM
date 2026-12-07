"""LlamaCppModel against a local fake OpenAI-compatible server."""

import json
import socketserver
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

from aether.components.lm import LlamaCppModel, ModelError


class _LoopbackHTTPServer(HTTPServer):

    def server_bind(self):
        # HTTPServer.server_bind calls socket.getfqdn(), which can block on
        # reverse DNS for tens of seconds on some machines.
        socketserver.TCPServer.server_bind(self)
        self.server_name = "127.0.0.1"
        self.server_port = self.server_address[1]


class FakeServer:

    def __init__(self):
        self.requests = []
        self.responses = []
        server = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers["Content-Length"])
                server.requests.append(json.loads(self.rfile.read(length)))
                status, body = server.responses.pop(0)
                data = body.encode() if isinstance(body, str) else json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        self.httpd = _LoopbackHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_port}/v1/chat/completions"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class LlamaCppModelTest(unittest.TestCase):

    def setUp(self):
        self.server = FakeServer()
        self.model = LlamaCppModel(self.server.url, timeout=5, temperature=0.2)

    def tearDown(self):
        self.server.close()

    def test_text_reply_and_request_body(self):
        self.server.responses.append((200, {"choices": [{"message": {"role": "assistant", "content": "hi"}}]}))
        reply = self.model.chat([{"role": "user", "content": "hello"}])
        self.assertEqual((reply.content, reply.tool_calls), ("hi", ()))
        self.assertEqual(self.server.requests[0], {
            "messages": [{"role": "user", "content": "hello"}],
            "temperature": 0.2,
        })

    def test_tools_and_tool_calls(self):
        tools = [{"type": "function", "function": {"name": "A__B", "parameters": {"type": "object"}}}]
        self.server.responses.append((200, {"choices": [{"message": {
            "role": "assistant",
            "content": None,
            "tool_calls": [{"id": "x", "type": "function", "function": {"name": "A__B", "arguments": "{\"q\": 1}"}}],
        }}]}))
        reply = self.model.chat([{"role": "user", "content": "go"}], tools)
        self.assertEqual(self.server.requests[0]["tools"], tools)
        self.assertEqual((reply.tool_calls[0].name, reply.tool_calls[0].arguments), ("A__B", {"q": 1}))

    def test_errors(self):
        self.server.responses.append((500, {"error": {"message": "model not loaded"}}))
        with self.assertRaisesRegex(ModelError, "model not loaded"):
            self.model.chat([])

        self.server.responses.append((502, "<html>bad gateway</html>"))
        with self.assertRaisesRegex(ModelError, "HTTP 502"):
            self.model.chat([])

        self.server.responses.append((200, {"choices": []}))
        with self.assertRaisesRegex(ModelError, "unexpected response"):
            self.model.chat([])

    def test_unreachable(self):
        self.server.close()
        with self.assertRaisesRegex(ModelError, "cannot reach llama-server"):
            LlamaCppModel(self.server.url, timeout=1).chat([])
        self.server.close = lambda: None


if __name__ == "__main__":
    unittest.main()
