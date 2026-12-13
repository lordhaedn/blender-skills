#!/usr/bin/env python3
"""Run a skill script in a live Blender Lab MCP session or headless Blender; print only its JSON result.

Host-side (system Python 3.9+, no bpy). Prefers the Blender Lab MCP add-on when a
live Blender answers its socket, otherwise falls back to a headless process unless
--live is given. --cli always uses the headless path.

Finds Blender automatically: $BLENDER_EXE > PATH > standard install dirs (newest
version wins), including WSL2 + Windows Blender. On WSL2, WSL paths passed to a
Windows blender.exe are converted with wslpath.

Usage:
  python run_in_blender.py --list
  python run_in_blender.py --empty --tool splat -- --file scan.spz --save scan.blend
  python run_in_blender.py --tool qa_check -- --help
  python run_in_blender.py --live --blend FILE --tool qa_check --require-pass -- --objects Chair
  python run_in_blender.py --cli --blend FILE --tool qa_check -- --objects Chair
  python run_in_blender.py [--blend FILE] [--user-prefs] SCRIPT.py [-- script args]
  python run_in_blender.py --expr "import bpy; print(bpy.app.version_string)"
  python run_in_blender.py --which          # print the Blender path it would use
Exit codes: 0 ran, 1 execution failed, 2 invalid request, Blender unavailable or a
required live session missing, 3 --require-pass was requested and the last result
did not have pass=true.
"""
import argparse
import glob
import json
import math
import os
import platform
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mcp_live  # noqa: E402

MARK = "@@JSON@@"
HEADLESS_ONLY = {"batch_process", "check_export"}
LIVE_ONLY = {"track_camera"}
DEFAULT_CLI_TIMEOUT = 300.0


def parse_timeout(env_name, default, allow_zero=False):
    """Read a deadline in seconds from an environment variable."""
    raw = os.environ.get(env_name)
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw)
    except ValueError:
        raise ValueError(f"{env_name} must be a number of seconds, got {raw!r}") from None
    if not math.isfinite(value) or value < 0 or (value == 0 and not allow_zero):
        kind = "finite and non-negative" if allow_zero else "finite and positive"
        raise ValueError(f"{env_name} must be {kind}, got {raw!r}")
    return value


def cli_timeout():
    """CLI deadline in seconds from BLENDER_TIMEOUT (0 disables it)."""
    return parse_timeout("BLENDER_TIMEOUT", DEFAULT_CLI_TIMEOUT, allow_zero=True)


def catalog():
    """Only discover installed siblings. Keep symlinked partial installs scoped to their root."""
    root = Path(__file__).absolute().parents[2]
    tools = {}
    for path in sorted(root.glob("blender-*/scripts/*.py")):
        if path.name.startswith("_") or path.stem in {"run_in_blender", "mcp_live", "track_camera"}:
            continue
        if (path.parents[1] / "SKILL.md").is_file():
            if path.stem in tools:
                raise ValueError(f"ambiguous tool {path.stem}: use a script path")
            tools[path.stem] = path
    return tools


def _ver(path):
    m = re.search(r"(\d+)\.(\d+)", path)
    return (int(m.group(1)), int(m.group(2))) if m else (0, 0)


def _wslpath(style, value):
    """Run WSL's path converter; return None when unavailable or invalid."""
    if not isinstance(value, str) or not value:
        return None
    try:
        p = subprocess.run(["wslpath", style, value], capture_output=True, text=True, check=True)
        return p.stdout.strip() or None
    except (OSError, subprocess.CalledProcessError):
        return None


def is_wsl():
    """Detect WSL2/WSL1 without requiring user-provided environment hints."""
    if os.name != "posix" or sys.platform.startswith("win"):
        return False
    if os.environ.get("WSL_DISTRO_NAME") or os.environ.get("WSL_INTEROP"):
        return True
    release = platform.release().lower()
    if "microsoft" in release or "wsl" in release:
        return True
    return os.path.exists("/proc/sys/fs/binfmt_misc/WSLInterop") or os.path.exists("/run/WSL")


def _windows_to_wsl(value):
    """Best-effort conversion of a Windows drive path to a WSL path."""
    if not isinstance(value, str) or not value:
        return value
    converted = _wslpath("-u", value)
    if converted and os.path.exists(converted):
        return converted
    m = re.match(r"^([A-Za-z]):[\\/](.*)$", value)
    if m:
        drive = m.group(1).lower()
        rest = m.group(2).replace("\\", "/").lstrip("/")
        return f"/mnt/{drive}/{rest}"
    return value


def _wsl_windows_roots(mount_root="/mnt"):
    """Windows drive mounts exposed by WSL, normally /mnt/c, /mnt/d, ..."""
    roots = [p for p in glob.glob(os.path.join(mount_root, "*")) if os.path.isdir(p)]
    roots = [p for p in roots if re.match(r"^[A-Za-z]$", os.path.basename(p))]
    return sorted(roots)


def _native_windows_patterns():
    return [
        r"C:\Program Files\Blender Foundation\Blender *\blender.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Programs\Blender Foundation\Blender *\blender.exe"),
        r"C:\Program Files (x86)\Steam\steamapps\common\Blender\blender.exe",
    ]


def _wsl_windows_patterns(mount_root="/mnt"):
    pats = []
    for root in _wsl_windows_roots(mount_root):
        pats.extend([
            os.path.join(root, "Program Files", "Blender Foundation", "Blender *", "blender.exe"),
            os.path.join(root, "Program Files (x86)", "Blender Foundation", "Blender *", "blender.exe"),
            os.path.join(root, "Program Files (x86)", "Steam", "steamapps", "common", "Blender", "blender.exe"),
            os.path.join(root, "Program Files", "Steam", "steamapps", "common", "Blender", "blender.exe"),
            os.path.join(root, "Users", "*", "AppData", "Local", "Programs", "Blender Foundation", "Blender *", "blender.exe"),
        ])
    return pats


def find_blender():
    env = os.environ.get("BLENDER_EXE")
    if env:
        if os.path.isfile(env):
            return env
        if is_wsl():
            converted = _windows_to_wsl(env)
            if os.path.isfile(converted):
                return converted
    hit = shutil.which("blender") or shutil.which("blender.exe")
    if hit:
        return hit
    if sys.platform == "win32":
        pats = _native_windows_patterns()
    elif sys.platform == "darwin":
        pats = ["/Applications/Blender*.app/Contents/MacOS/Blender",
                os.path.expanduser("~/Applications/Blender*.app/Contents/MacOS/Blender")]
    else:
        pats = ["/usr/bin/blender", "/opt/blender*/blender", "/snap/bin/blender",
                os.path.expanduser("~/blender*/blender")]
    if is_wsl():
        mount_root = os.environ.get("WSL_MOUNT_ROOT", "/mnt")
        pats = pats + _wsl_windows_patterns(mount_root)
    found = [p for pat in pats for p in glob.glob(pat) if os.path.isfile(p)]
    return max(found, key=_ver) if found else None


def unmangle(arg):
    """Undo Git Bash (MSYS) path rewriting, so no MSYS_NO_PATHCONV prefix is needed.

    MSYS turns a one-part blend-relative path `//out.png` into `/out.png`; every real
    Unix-style absolute path is already rewritten to `C:/...`, so a leftover `/name` can
    only have been `//name`. With MSYS_NO_PATHCONV=1 set anyway,
    `/c/Users/...` arrives untouched, so it becomes `C:/Users/...`.
    """
    if not os.environ.get("MSYSTEM") or not isinstance(arg, str):
        return arg
    m = re.match(r"^/([A-Za-z])/(.*)$", arg)
    if m:
        return f"{m.group(1).upper()}:/{m.group(2)}"
    if re.match(r"^/[^/]", arg):
        return "/" + arg
    return arg


def needs_windows_paths(exe):
    """WSL -> Windows blender.exe needs Windows-visible paths, not raw /home or /mnt."""
    return bool(exe) and is_wsl() and isinstance(exe, str) and exe.lower().endswith(".exe")


def to_windows_path(arg, exe, force_absolute=False):
    """Convert a WSL path to a Windows path for a Windows Blender executable."""
    if not needs_windows_paths(exe) or not isinstance(arg, str) or not arg:
        return arg
    value = os.path.expanduser(arg)
    # Blend-relative `//...` and already-Windows paths must not be rewritten.
    if value.startswith("//") or value.startswith("\\\\"):
        return value
    if re.match(r"^[A-Za-z]:[\\/]", value):
        return value
    absolute = os.path.abspath(value) if force_absolute or not os.path.isabs(value) else value
    converted = _wslpath("-w", absolute)
    return converted or absolute


def convert_rest_paths(rest, exe):
    """Convert known file-path args passed to skill scripts, not names/enums."""
    if not needs_windows_paths(exe):
        return rest
    path_flags = {
        "--save", "--output", "--output-dir", "--out", "--out-dir",
        "--filepath", "--output-path", "--save-as",
        "--save-to", "--script", "--audio", "--hdri", "--image", "--spec",
        "--heightmap", "--export-heightmap", "--export-splat", "--export-points",
        "--curvature-map", "--ao-map", "--map", "--file", "--plate", "--source-dir",
        "--reference", "--render-image", "--diff-path",
    }
    list_flags = {"--in", "--clips", "--textures"}
    value_flags = path_flags | list_flags

    def convert(flag, value):
        if flag == "--map" and value == "auto":
            return value
        return to_windows_path(value, exe)

    out, pending = [], None
    for arg in rest:
        if arg == "--":
            out.extend(rest[len(out):])
            break
        if arg.startswith("-"):
            flag, equals, value = arg.partition("=")
            if equals and flag in value_flags:
                arg = flag + equals + convert(flag, value)
            pending = flag if not equals and flag in value_flags else None
        elif pending:
            arg = convert(pending, arg)
            if pending in path_flags:
                pending = None
        out.append(arg)
    return out


def argument_parser():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0], allow_abbrev=False)
    scene = parser.add_mutually_exclusive_group()
    scene.add_argument("--blend", metavar="FILE")
    scene.add_argument("--empty", action="store_true", help="start without the factory cube, camera or light")
    parser.add_argument("--user-prefs", action="store_true")
    transport = parser.add_mutually_exclusive_group()
    transport.add_argument("--live", action="store_true",
                           help="require the open Blender Lab MCP session (exit 2 when unavailable)")
    transport.add_argument("--cli", action="store_true",
                           help="never probe Blender Lab MCP; run a headless Blender process")
    parser.add_argument("--require-pass", action="store_true", help="exit 3 unless the final check returns pass=true")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--list", action="store_true", help="list installed headless tools without launching Blender")
    mode.add_argument("--tool", metavar="NAME", help="run an installed tool by name (use -- --help for JSON options)")
    mode.add_argument("--which", action="store_true", help="print the Blender executable path")
    mode.add_argument("--expr", help="run a Python expression")
    mode.add_argument("script", metavar="SCRIPT.py", nargs="?", help="skill script to run")
    return parser


def _normalized(path):
    return os.path.normcase(os.path.realpath(os.path.abspath(os.path.expanduser(path))))


def _windows_key(path):
    """Compare a Windows path without touching the POSIX filesystem (WSL + Windows Blender)."""
    return os.path.normcase(path.replace("\\", "/")).rstrip("/").lower()


def _is_windows_path(path):
    return bool(path) and bool(re.match(r"^[A-Za-z]:[\\/]", path))


def live_matches(blend_arg, live_file, live_windows=False):
    """True only when the live scene is the same file as the requested --blend."""
    if not blend_arg or not live_file:
        return False
    if _is_windows_path(live_file):
        live_key = _windows_key(live_file)
    else:
        live_key = _normalized(live_file)
    candidates = {_normalized(blend_arg)}
    if is_wsl() and live_windows:
        candidates.add(_windows_key(to_windows_path(blend_arg, "blender.exe")))
    return live_key in candidates


def _emit_live_result(result, args, live_file):
    if not isinstance(result, dict):
        result = {"ok": False, "error": "tool returned non-dict"}
    failed = False
    records = result.pop("records", None)
    if isinstance(records, list):
        for record in records:
            if isinstance(record, dict):
                failed |= record.get("ok") is False
                print(json.dumps(record, separators=(",", ":")), flush=True)
            else:
                failed = True
                print(json.dumps({"ok": False, "error": "non-dict progress record"}), flush=True)
    result["backend"] = "mcp"
    result["live_file"] = live_file
    print(json.dumps(result, separators=(",", ":")), flush=True)
    failed |= result.get("ok") is False
    if failed:
        return 1
    if args.require_pass and result.get("pass") is not True:
        return 3
    return 0


def main():
    argv = sys.argv[1:]
    end = argv.index("--") if "--" in argv else len(argv)
    parser = argument_parser()
    args = parser.parse_args(argv[:end])
    if args.empty and args.user_prefs:
        parser.error("--empty uses factory settings and cannot be combined with --user-prefs")
    rest = [unmangle(arg) for arg in argv[end + 1:]]
    if args.list or args.tool is not None:
        try:
            tools = catalog()
        except ValueError as exc:
            print(json.dumps({"ok": False, "error": str(exc)}))
            return 2
        if args.list:
            print(json.dumps({"ok": True, "tools": {name: p.parents[1].name for name, p in tools.items()}}))
            return 0
        if args.tool not in tools:
            print(json.dumps({"ok": False, "error": f"Unknown headless tool {args.tool!r}. Check --list."}))
            return 2
        args.script = str(tools[args.tool])
    if args.which:
        exe = find_blender()
        if not exe:
            print(json.dumps({"ok": False, "error": "Blender not found; set BLENDER_EXE"}))
            return 2
        print(exe)
        return 0

    stem = Path(args.script).stem if args.script else None
    fixed_cli = args.empty or args.user_prefs or args.expr is not None
    headless_tool = stem in HEADLESS_ONLY
    live_tool = stem in LIVE_ONLY

    if args.live and fixed_cli:
        print(json.dumps({"ok": False, "error": "--live cannot be combined with --empty, --user-prefs or --expr"}))
        return 2
    if args.live and headless_tool:
        print(json.dumps({"ok": False, "error": f"{stem} must stay headless; do not pass --live"}))
        return 2
    if args.cli and live_tool:
        print(json.dumps({"ok": False, "error": f"{stem} needs a live Blender Lab MCP session; do not pass --cli"}))
        return 2

    use_live, fallback, live_file, live_windows = False, None, "", False
    if not (fixed_cli or headless_tool or args.cli):
        try:
            info = mcp_live.probe()
        except mcp_live.LiveUnavailable as exc:
            if args.live or live_tool:
                print(json.dumps({"ok": False, "error": str(exc)}))
                return 2
            fallback = str(exc)
        else:
            live_file = info.get("filepath") or ""
            live_windows = _is_windows_path(info.get("binary_path", ""))
            if args.blend and not live_matches(unmangle(args.blend), live_file, live_windows):
                reason = f"live scene is {live_file or '(unsaved)'}, not {args.blend}"
                if args.live or live_tool:
                    print(json.dumps({"ok": False, "error": reason}))
                    return 2
                fallback = reason
            else:
                use_live = True

    if use_live:
        script, live_rest = os.path.abspath(unmangle(args.script)), rest
        if is_wsl() and live_windows:
            script = to_windows_path(script, "blender.exe", force_absolute=True)
            live_rest = convert_rest_paths(rest, "blender.exe")
        try:
            result = mcp_live.run_tool(script, live_rest, mcp_live.timeout_from_env())
        except mcp_live.LiveUnavailable as exc:
            if args.live or live_tool:
                print(json.dumps({"ok": False, "error": str(exc)}))
                return 2
            fallback = str(exc)
        except Exception as exc:  # request was accepted; never retry on the CLI
            print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}",
                              "backend": "mcp", "live_file": live_file}))
            return 1
        else:
            return _emit_live_result(result, args, live_file)

    exe = find_blender()
    if not exe:
        print(json.dumps({"ok": False, "error": "Blender not found; set BLENDER_EXE"}))
        return 2
    cmd = [exe, "-b"]
    if not args.user_prefs:
        cmd.append("--factory-startup")
    if args.blend:
        cmd.append(to_windows_path(unmangle(args.blend), exe))
    cmd += ["--python-exit-code", "1"]
    if args.empty:
        cmd += ["--python-expr", "import bpy; bpy.ops.wm.read_factory_settings(use_empty=True)"]
    if args.expr is not None:
        cmd += ["--python-expr", args.expr]
    else:
        cmd += ["-P", to_windows_path(unmangle(args.script), exe)]
    cmd += ["--"] + convert_rest_paths(rest, exe)
    extra = {"backend": "cli"}
    if fallback:
        extra["fallback"] = fallback
    try:
        timeout = cli_timeout()
    except ValueError as exc:
        print(json.dumps({"ok": False, "error": str(exc), "backend": "cli"}))
        return 2
    try:
        # Keep a bounded diagnostic tail and forward each completed record immediately.
        with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                              encoding="utf-8", errors="replace") as process:
            return _forward(process, args, extra, timeout)
    except OSError as exc:
        print(json.dumps({"ok": False, "error": f"Blender process error: {exc}"}))
        return 2


def _forward(process, args, extra=None, timeout=None):
    if timeout is None:
        timeout = cli_timeout()
    tail = deque(maxlen=15)
    free_text = deque(maxlen=1000) if args.expr is not None else None
    noise = ("Blender ", "Read prefs", "Read blend", "Blender quit", "Color management")
    last = None
    failed = False
    pending = None
    eof = object()
    lines = queue.Queue()
    ack = queue.Queue()

    def reader():
        try:
            for raw in process.stdout:
                lines.put(raw)
                ack.get()
        except (OSError, ValueError):
            pass
        finally:
            lines.put(eof)

    thread = threading.Thread(target=reader, name="blender-stdout", daemon=True)
    thread.start()
    deadline = None if timeout == 0 else time.monotonic() + timeout
    timed_out = False
    while True:
        try:
            remaining = None if deadline is None else deadline - time.monotonic()
            if remaining is not None and remaining <= 0:
                raise queue.Empty
            raw = lines.get(timeout=remaining)
        except queue.Empty:
            timed_out = True
            break
        if raw is eof:
            break
        line = raw.rstrip("\r\n")
        if not line.startswith(MARK):
            if line:
                tail.append(line[-1000:])
                if free_text is not None and not line.startswith(noise):
                    free_text.append(line)
            ack.put(True)
            continue
        payload = line[len(MARK):]
        try:
            last = json.loads(payload)
            if not isinstance(last, dict):
                raise ValueError("expected an object")
            payload = json.dumps(last, separators=(",", ":"))
        except ValueError:
            last = {"ok": False, "error": "Expected a JSON object after @@JSON@@", "line": payload[:200]}
            payload = json.dumps(last)
        failed |= last.get("ok") is False
        if extra is None:
            print(payload, flush=True)
        else:
            # Stream every record but hold the last one until metadata can be merged.
            if pending is not None:
                print(pending, flush=True)
            pending = payload
        ack.put(True)
    if timed_out:
        try:
            process.kill()
        except OSError:
            pass
        ack.put(True)  # release a reader blocked on the last handed-off line
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass
        thread.join(timeout=0.5)
        try:
            while True:  # collect complete lines the reader already handed off
                raw = lines.get_nowait()
                if raw is eof:
                    break
                line = raw.rstrip("\r\n")
                if line:
                    tail.append(line[-1000:])
        except queue.Empty:
            pass
        error = {"ok": False, "error": f"Blender timed out after {timeout:g}s", "log_tail": list(tail)}
        if extra:
            error.update(extra)
        print(json.dumps(error), flush=True)
        return 1
    code = process.wait()
    if pending is not None:
        last = json.loads(pending)
        if extra:
            last.update(extra)
        print(json.dumps(last, separators=(",", ":")), flush=True)
    if free_text is not None and last is None:
        print("\n".join(free_text))
    if code and (last is None or last.get("ok") is not False):
        error = {"ok": False, "returncode": code, "log_tail": list(tail)}
        if extra:
            error.update(extra)
        print(json.dumps(error))
    if code or failed:
        return 1
    if last is None and args.expr is None:
        error = {"ok": False, "error": "Script emitted no @@JSON@@ result",
                 "log_tail": list(tail)[-8:]}
        if extra:
            error.update(extra)
        print(json.dumps(error))
        return 1
    if args.require_pass and (not last or last.get("pass") is not True):
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
