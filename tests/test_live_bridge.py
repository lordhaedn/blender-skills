"""Opt-in integration tests against a running Blender Lab MCP session.

Run from the host with:

    python tools/run_tests.py --live

The suite skips itself when no live session answers the handshake, so normal
CI stays headless. These tests never reset the live scene; every object they
create is removed in a finally block. The GPU-only tests in test_gpu_live.py
are part of the same --live run but are separate: they reset the scene after
checking that it is pristine (or after BAS_LIVE_RESET and a checkpoint).
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills" / "blender-core" / "scripts"
sys.path.insert(0, str(SCRIPTS))

import mcp_live  # noqa: E402
from run_in_blender import find_blender  # noqa: E402

RUNNER = str(SCRIPTS / "run_in_blender.py")
TRACK_CAMERA = str(ROOT / "skills" / "blender-video-editing" / "scripts" / "track_camera.py")
PROBE = "BAS_LIVE_PROBE"
MARKER = "BAS_LIVE_MARKER"


def _records(stdout):
    rows = []
    for line in stdout.splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                rows.append(json.loads(line))
            except ValueError:
                pass
    return rows


def run_runner(args, env=None):
    proc = subprocess.run(
        [sys.executable, RUNNER, *args],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
    )
    return proc.returncode, _records(proc.stdout), proc


def execute(code):
    response = mcp_live._request(code, mcp_live.timeout_from_env())
    if response.get("status") != "ok":
        raise AssertionError(response.get("message"))
    return response.get("result")


def create_probe(name):
    return execute(
        "import bpy\n"
        "bpy.ops.object.select_all(action='DESELECT')\n"
        "bpy.ops.mesh.primitive_cube_add(size=1)\n"
        f"ob = bpy.context.active_object\nob.name = {name!r}\n"
        "result = {'name': ob.name}\n"
    )


def remove_objects(names):
    execute(
        "import bpy\n"
        f"names = {list(names)!r}\n"
        "for name in names:\n"
        "    ob = bpy.data.objects.get(name)\n"
        "    if ob is not None:\n"
        "        bpy.data.objects.remove(ob, do_unlink=True)\n"
        "result = {'removed': names}\n"
    )


class LiveBridgeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            mcp_live.probe(timeout=3)
        except mcp_live.LiveUnavailable as exc:
            raise unittest.SkipTest(f"no live Blender Lab MCP session: {exc}")
        cls.blender = find_blender()

    def test_auto_mode_uses_the_live_session(self):
        status, records, proc = run_runner(["--tool", "env_report", "--", "--limit", "0"])
        self.assertEqual(status, 0, proc.stderr)
        last = records[-1]
        self.assertEqual(last["backend"], "mcp", last)
        self.assertTrue(last["blender"].startswith("5."), last)
        self.assertIn("live_file", last)

    def test_unsaved_edits_are_visible_and_the_scene_is_not_reset(self):
        create_probe(MARKER)
        try:
            created = create_probe(PROBE)["name"]
            try:
                status, records, proc = run_runner(
                    ["--tool", "qa_check", "--", "--objects", created])
                self.assertEqual(status, 0, proc.stderr)
                self.assertIn(created, records[-1]["objects"], records[-1])
                names = execute("import bpy\nresult = {'names': [o.name for o in bpy.data.objects]}\n")
                self.assertIn(MARKER, names["names"])
            finally:
                remove_objects([created])
        finally:
            remove_objects([MARKER])

    def test_live_save_writes_a_copy_without_repothing_the_session(self):
        # Live --save is a runner-level checkpoint accepted for any runnable tool,
        # so env_report (which has no --save option on the CLI) still accepts it here.
        before = mcp_live.probe(timeout=3)["filepath"]
        handle, path = tempfile.mkstemp(suffix=".blend")
        os.close(handle)
        os.unlink(path)
        try:
            status, records, proc = run_runner(
                ["--tool", "env_report", "--", "--save", path])
            self.assertEqual(status, 0, proc.stderr)
            last = records[-1]
            self.assertEqual(last["backend"], "mcp")
            self.assertEqual(last["saved"], os.path.abspath(path), last)
            self.assertTrue(os.path.isfile(path))
            self.assertGreater(os.path.getsize(path), 0)
            self.assertEqual(mcp_live.probe(timeout=3)["filepath"], before)
        finally:
            if os.path.exists(path):
                os.unlink(path)

    def test_closed_socket_falls_back_to_cli(self):
        if not self.blender:
            self.skipTest("Blender not found for the CLI fallback")
        env = dict(os.environ, BLENDER_MCP_PORT="1")
        status, records, proc = run_runner(["--tool", "env_report", "--", "--limit", "0"], env=env)
        self.assertEqual(status, 0, proc.stderr)
        last = records[-1]
        self.assertEqual(last["backend"], "cli", last)
        self.assertIn("fallback", last)

    def test_live_only_track_camera_help_uses_the_live_runner(self):
        status, records, proc = run_runner(["--live", TRACK_CAMERA, "--", "--help"])
        self.assertEqual(status, 0, proc.stderr)
        last = records[-1]
        self.assertEqual(last["backend"], "mcp", last)
        self.assertIn("--clip", last["options"], last)

    def test_headless_only_tools_ignore_the_live_session(self):
        if not self.blender:
            self.skipTest("Blender not found for headless tools")
        for tool in ("batch_process", "check_export"):
            status, records, proc = run_runner(["--tool", tool, "--", "--help"])
            self.assertEqual(status, 0, (tool, proc.stderr))
            self.assertEqual(records[-1]["backend"], "cli", tool)


if __name__ == "__main__":
    unittest.main()
