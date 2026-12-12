import importlib.util
import json
import os
import socket
import threading
import time
import unittest
from unittest import mock

MODULE_PATH = os.path.join(
    os.path.dirname(__file__),
    "..",
    "..",
    "skills",
    "blender-core",
    "scripts",
    "mcp_live.py",
)
spec = importlib.util.spec_from_file_location("mcp_live", MODULE_PATH)
assert spec is not None and spec.loader is not None
mcp_live = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mcp_live)


class FakeServer:
    """Minimal null-delimited JSON server for one request at a time."""

    def __init__(self, handler):
        self.handler = handler
        self.requests = []
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(5)
        self.sock.settimeout(0.2)
        self.port = self.sock.getsockname()[1]
        self._stop = threading.Event()
        self.thread = threading.Thread(target=self._serve, daemon=True)

    def _serve(self):
        while not self._stop.is_set():
            try:
                conn, _ = self.sock.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            with conn:
                data = bytearray()
                while b"\0" not in data:
                    chunk = conn.recv(65536)
                    if not chunk:
                        break
                    data.extend(chunk)
                if b"\0" not in data:
                    continue
                request = json.loads(bytes(data).split(b"\0", 1)[0].decode("utf-8"))
                self.requests.append(request)
                response = self.handler(request)
                if response is None:
                    continue
                if isinstance(response, (list, tuple)):
                    for i, chunk in enumerate(response):
                        conn.sendall(chunk)
                        if i + 1 < len(response):
                            time.sleep(0.02)
                elif isinstance(response, bytes):
                    conn.sendall(response if response.endswith(b"\0") else response + b"\0")
                else:
                    conn.sendall((json.dumps(response) + "\0").encode("utf-8"))

    def __enter__(self):
        self.thread.start()
        self._env = mock.patch.dict(os.environ, {"BLENDER_MCP_HOST": "127.0.0.1",
                                                 "BLENDER_MCP_PORT": str(self.port)})
        self._env.start()
        return self

    def __exit__(self, *exc):
        self._env.stop()
        self._stop.set()
        self.sock.close()
        self.thread.join(timeout=2)


def live_result(**overrides):
    info = {
        "version": [5, 3, 0],
        "filepath": "",
        "is_saved": False,
        "background": False,
        "binary_path": "/opt/blender",
        "lab_mcp": True,
    }
    info.update(overrides)
    return {"status": "ok", "result": info}


class ProbeTests(unittest.TestCase):
    def test_accepts_a_supported_live_session(self):
        with FakeServer(lambda request: live_result()) as server:
            info = mcp_live.probe(timeout=2)
        self.assertEqual(info["version"], [5, 3, 0])
        self.assertTrue(info["lab_mcp"])
        self.assertEqual(server.requests[0]["type"], "execute")
        self.assertIs(server.requests[0]["strict_json"], True)
        self.assertIn("import bpy", server.requests[0]["code"])

    def test_rejects_missing_addon(self):
        with FakeServer(lambda request: live_result(lab_mcp=False)):
            with self.assertRaisesRegex(mcp_live.LiveUnavailable, "no Blender Lab MCP"):
                mcp_live.probe(timeout=2)

    def test_rejects_old_blender(self):
        with FakeServer(lambda request: live_result(version=[5, 1, 2])):
            with self.assertRaisesRegex(mcp_live.LiveUnavailable, "too old"):
                mcp_live.probe(timeout=2)

    def test_rejects_handshake_error_status(self):
        with FakeServer(lambda request: {"status": "error", "message": "boom"}):
            with self.assertRaisesRegex(mcp_live.LiveUnavailable, "handshake failed"):
                mcp_live.probe(timeout=2)

    def test_rejects_invalid_json(self):
        with FakeServer(lambda request: b"not-json\0"):
            with self.assertRaisesRegex(mcp_live.LiveUnavailable, "invalid response"):
                mcp_live.probe(timeout=2)

    def test_connection_refused_is_unavailable(self):
        with mock.patch.dict(os.environ, {"BLENDER_MCP_HOST": "127.0.0.1", "BLENDER_MCP_PORT": "1"}):
            with self.assertRaises(mcp_live.LiveUnavailable):
                mcp_live.probe(timeout=1)

    def test_slow_handshake_times_out_as_unavailable(self):
        def slow(request):
            time.sleep(1)
            return live_result()

        with FakeServer(slow):
            with self.assertRaises(mcp_live.LiveUnavailable):
                mcp_live.probe(timeout=0.15)


class RunToolTests(unittest.TestCase):
    def test_sends_the_tool_script_and_args(self):
        seen = {}

        def handler(request):
            seen.update(request)
            return {"status": "ok", "result": {"ok": True, "value": 7}}

        with FakeServer(handler) as server:
            result = mcp_live.run_tool("/tmp/tool.py", ["--objects", "Cube", "--save", "/tmp/out.blend"],
                                       timeout=2)
        self.assertEqual(result, {"ok": True, "value": 7})
        self.assertEqual(len(server.requests), 1)
        self.assertEqual(seen["type"], "execute")
        self.assertIs(seen["strict_json"], True)
        self.assertIn("runpy.run_path", seen["code"])
        self.assertIn("/tmp/tool.py", seen["code"])
        self.assertIn("--objects", seen["code"])

    def test_execution_error_is_returned_without_retry(self):
        with FakeServer(lambda request: {"status": "error", "message": "Traceback: bad"}) as server:
            result = mcp_live.run_tool("/tmp/tool.py", [], timeout=2)
        self.assertFalse(result["ok"])
        self.assertIn("bad", result["error"])
        self.assertEqual(len(server.requests), 1)

    def test_non_dict_result_is_rejected(self):
        with FakeServer(lambda request: {"status": "ok", "result": 3}):
            result = mcp_live.run_tool("/tmp/tool.py", [], timeout=2)
        self.assertFalse(result["ok"])

    def test_connection_refused_raises_unavailable(self):
        with mock.patch.dict(os.environ, {"BLENDER_MCP_HOST": "127.0.0.1", "BLENDER_MCP_PORT": "1"}):
            with self.assertRaises(mcp_live.LiveUnavailable):
                mcp_live.run_tool("/tmp/tool.py", [], timeout=1)

    def test_timeout_after_send_is_not_a_pre_execution_failure(self):
        def slow(request):
            time.sleep(1)
            return {"status": "ok", "result": {"ok": True}}

        with FakeServer(slow):
            with self.assertRaisesRegex(RuntimeError, "after the request was sent"):
                mcp_live.run_tool("/tmp/tool.py", [], timeout=0.15)

    def test_invalid_timeout_env_is_reported(self):
        with mock.patch.dict(os.environ, {"BLENDER_MCP_TIMEOUT": "soon"}):
            with self.assertRaisesRegex(mcp_live.LiveUnavailable, "BLENDER_MCP_TIMEOUT"):
                mcp_live.timeout_from_env()

    def test_non_finite_timeout_env_is_rejected(self):
        for value in ("nan", "inf", "-inf"):
            with mock.patch.dict(os.environ, {"BLENDER_MCP_TIMEOUT": value}), \
                    self.assertRaisesRegex(mcp_live.LiveUnavailable, "positive finite"):
                mcp_live.timeout_from_env()

    def test_reads_a_response_split_across_chunks(self):
        payload = json.dumps(live_result()).encode("utf-8")
        with FakeServer(lambda request: [payload[:10], payload[10:] + b"\0"]):
            info = mcp_live.probe(timeout=2)
        self.assertEqual(info["version"], [5, 3, 0])

    def test_missing_delimiter_is_an_invalid_response(self):
        with FakeServer(lambda request: [b'{"status": "ok", "res']), \
                self.assertRaisesRegex(mcp_live.LiveUnavailable, "invalid response"):
            mcp_live.probe(timeout=2)


if __name__ == "__main__":
    unittest.main()
