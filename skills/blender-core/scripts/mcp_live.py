"""Host-side transport for the official Blender Lab MCP add-on.

Standard library only (Python 3.9+). Speaks the add-on's null-byte-delimited
JSON socket protocol directly, so no MCP client package is required.

Protocol summary:
  request  : {"type": "execute", "code": <python>, "strict_json": true}\\0
  response : {"status": "ok", "result": {...}} or {"status": "error", "message": ...}\\0

The executed code receives a fresh namespace pre-seeded with ``result = {}`` and
must assign a dict to ``result``.

Environment:
  BLENDER_MCP_HOST     default localhost
  BLENDER_MCP_PORT     default 9876
  BLENDER_MCP_TIMEOUT  default 300 seconds

Usage:
  import mcp_live; info = mcp_live.probe(timeout=5)
  import mcp_live; result = mcp_live.run_tool(script_path, ["--objects", "Cube"])
"""
import json
import math
import os
import socket

DEFAULT_HOST = "localhost"
DEFAULT_PORT = 9876
DEFAULT_TIMEOUT = 300.0
RECV_BUFFER = 65536
MAX_RESPONSE = 64 * 1024 * 1024


class LiveUnavailable(Exception):
    """Raised only for pre-execution failures: connect, handshake, protocol."""


def connection_params():
    host = os.environ.get("BLENDER_MCP_HOST", DEFAULT_HOST)
    raw = os.environ.get("BLENDER_MCP_PORT", str(DEFAULT_PORT))
    try:
        port = int(raw)
    except ValueError:
        raise LiveUnavailable(f"invalid BLENDER_MCP_PORT {raw!r}") from None
    return host, port


def timeout_from_env():
    raw = os.environ.get("BLENDER_MCP_TIMEOUT")
    if not raw:
        return DEFAULT_TIMEOUT
    try:
        value = float(raw)
    except ValueError:
        raise LiveUnavailable(f"invalid BLENDER_MCP_TIMEOUT {raw!r}") from None
    if not math.isfinite(value) or value <= 0:
        raise LiveUnavailable(f"BLENDER_MCP_TIMEOUT must be a positive finite number, got {raw!r}")
    return value


def _read_response(sock):
    buf = bytearray()
    pos = 0
    while True:
        end = buf.find(b"\0", pos)
        if end >= 0:
            return bytes(buf[:end])
        pos = len(buf)
        chunk = sock.recv(RECV_BUFFER)
        if not chunk:
            if not buf:
                raise RuntimeError("empty response from Blender Lab MCP")
            return bytes(buf)
        buf.extend(chunk)
        if len(buf) > MAX_RESPONSE:
            raise RuntimeError("Blender Lab MCP response exceeded %d bytes" % MAX_RESPONSE)


def _request(code, timeout):
    """Send one execute request and return the decoded response dict.

    Raises LiveUnavailable before the request is fully sent; any failure after
    that point is a RuntimeError, so callers never retry an applied edit.
    """
    host, port = connection_params()
    try:
        sock = socket.create_connection((host, port), timeout=timeout)
    except OSError as exc:
        raise LiveUnavailable(
            f"cannot connect to Blender Lab MCP at {host}:{port}: {exc}"
        ) from None
    try:
        sock.settimeout(timeout)
        request = json.dumps({
            "type": "execute",
            "code": code,
            "strict_json": True,
        }) + "\0"
        try:
            sock.sendall(request.encode("utf-8"))
        except OSError as exc:
            raise LiveUnavailable(
                f"could not send request to Blender Lab MCP at {host}:{port}: {exc}"
            ) from None
        try:
            data = _read_response(sock)
        except OSError as exc:
            raise RuntimeError(
                f"Blender Lab MCP connection failed after the request was sent: {exc}"
            ) from None
    finally:
        sock.close()
    try:
        response = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"invalid response from Blender Lab MCP: {exc}") from None
    if not isinstance(response, dict):
        raise RuntimeError("Blender Lab MCP returned a non-object response")
    return response


def probe(timeout=5.0):
    """Return live Blender info, or raise LiveUnavailable with a human-readable reason."""
    code = "\n".join([
        "import bpy",
        "result = {",
        '    "version": list(bpy.app.version),',
        '    "filepath": bpy.data.filepath,',
        '    "is_saved": bpy.data.is_saved,',
        '    "background": bpy.app.background,',
        '    "binary_path": bpy.app.binary_path,',
        '    "lab_mcp": hasattr(bpy.ops.blmcp, "server_start"),',
        "}",
    ])
    try:
        response = _request(code, timeout)
    except RuntimeError as exc:
        raise LiveUnavailable(str(exc)) from None
    if response.get("status") != "ok":
        raise LiveUnavailable(
            "Blender Lab MCP handshake failed: %s" % response.get("message", response.get("status"))
        )
    info = response.get("result")
    if not isinstance(info, dict):
        raise LiveUnavailable("Blender Lab MCP handshake returned no result object")
    version = info.get("version") or []
    try:
        version = tuple(int(v) for v in version)
    except (TypeError, ValueError):
        raise LiveUnavailable(f"unreadable Blender version: {info.get('version')!r}") from None
    if not info.get("lab_mcp"):
        raise LiveUnavailable(
            "connected Blender has no Blender Lab MCP add-on (missing bpy.ops.blmcp.server_start)"
        )
    if version < (5, 2):
        raise LiveUnavailable(
            "Blender %s is too old for these skills; need 5.2 LTS or newer"
            % ".".join(str(v) for v in version)
        )
    return info


_PAYLOAD = '''\
import importlib
import os
import runpy
import sys
import traceback

records = []
script = {script!r}
rest = list({rest!r})
old_argv, old_path = sys.argv[:], sys.path[:]
try:
    save, cleaned = None, []
    skip = False
    for i, arg in enumerate(rest):
        if skip:
            skip = False
            continue
        if arg == "--save" and i + 1 < len(rest):
            save, skip = rest[i + 1], True
            continue
        if arg.startswith("--save="):
            save = arg.split("=", 1)[1]
            continue
        cleaned.append(arg)

    script_dir = os.path.dirname(script)
    if script_dir not in sys.path:
        sys.path.insert(0, script_dir)
    sys.modules.pop("_bpyx", None)
    bx = importlib.import_module("_bpyx")
    orig_emit = bx.emit
    bx.emit = lambda data: records.append(data) or data
    sys.argv = [script, "--", *cleaned]
    try:
        runpy.run_path(script, run_name="__main__")
    finally:
        bx.emit = orig_emit

    if not records:
        raise RuntimeError("tool emitted no result")
    result = records[-1]
    if not isinstance(result, dict):
        result = {{"ok": False, "error": "tool returned non-dict"}}
    if len(records) > 1:
        result["records"] = records[:-1]

    if save and "--help" not in rest and "-h" not in rest and result.get("ok", True):
        bx.save_blend(save, result, copy=True)
except SystemExit as exc:
    result = records[-1] if records else {{"ok": False, "error": "SystemExit: %s" % exc}}
except Exception:
    result = {{"ok": False, "error": traceback.format_exc(limit=6)}}
finally:
    sys.argv, sys.path = old_argv, old_path
'''


def run_tool(script_path, rest, timeout=None):
    """Execute one skill tool in the live session and return its result dict.

    ``script_path`` must be absolute and visible to the live Blender. ``rest`` is
    the tool's argument list exactly as it would follow ``--`` on the CLI. The
    tool's own parser and ``_bpyx.cli`` run inside Blender, so options, defaults
    and ``--help`` stay identical to the headless path. ``--save`` is the one
    exception: it is a runner-level checkpoint here, accepted for any runnable
    tool, while the CLI path only accepts it from tools that define the option.
    """
    if timeout is None:
        timeout = timeout_from_env()
    code = _PAYLOAD.format(script=script_path, rest=list(rest))
    response = _request(code, timeout)
    if response.get("status") != "ok":
        error = {"ok": False, "error": response.get("message", "Blender Lab MCP execution failed")}
        if response.get("stdout"):
            error["stdout"] = response["stdout"]
        if response.get("stderr"):
            error["stderr"] = response["stderr"]
        return error
    result = response.get("result")
    if not isinstance(result, dict):
        return {"ok": False, "error": "Blender Lab MCP returned a non-dict result"}
    return result
