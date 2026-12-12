"""Opt-in GPU tests inside a running Blender Lab MCP session.

Run from the host with:

    python tools/run_tests.py --live

These tests render with EEVEE/Workbench and need a real Blender window/GPU, so
they cannot run in the normal `-b --factory-startup` suite. They reset the live
session to a factory-empty scene, so they run only when nothing is at risk: the
session must be empty, unsaved and non-dirty (one scene), or BAS_LIVE_RESET=1
must be set (a checkpoint copy is written to a temporary .blend first). The
session is left factory-empty; reopen the printed checkpoint to recover forced
data.
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills" / "blender-core" / "scripts"
TESTS = ROOT / "tests"
sys.path.insert(0, str(SCRIPTS))

import mcp_live  # noqa: E402

_STATE = (
    "import bpy\n"
    "result = {'objects': len(bpy.data.objects), 'scenes': [s.name for s in bpy.data.scenes],\n"
    "          'filepath': bpy.data.filepath, 'is_saved': bpy.data.is_saved,\n"
    "          'is_dirty': bpy.data.is_dirty}\n"
)


def _execute(code):
    response = mcp_live._request(code, mcp_live.timeout_from_env())
    if response.get("status") != "ok":
        raise AssertionError(response.get("message"))
    return response.get("result")


def _code(call):
    return (
        "import importlib\n"
        "import sys\n"
        f"sys.path.insert(0, {str(TESTS)!r})\n"
        "import live_gpu_runner as r\n"
        "r = importlib.reload(r)\n"  # the live Python session outlives edits to the helper
        f"result = {call}\n"
    )


class LiveGpuTests(unittest.TestCase):
    checkpoint = None

    @classmethod
    def setUpClass(cls):
        try:
            info = mcp_live.probe(timeout=3)
        except mcp_live.LiveUnavailable as exc:
            raise unittest.SkipTest(f"no live Blender Lab MCP session: {exc}")
        if info.get("background"):
            raise unittest.SkipTest("live Blender is in background mode; GPU tests need a window")
        state = _execute(_STATE)
        scenes = state.get("scenes") or []
        safe = (state.get("objects") == 0 and len(scenes) == 1
                and not state.get("filepath") and not state.get("is_saved")
                and not state.get("is_dirty"))
        if not safe:
            if os.environ.get("BAS_LIVE_RESET") != "1":
                msg = (f"live session is not pristine ({state.get('objects')} objects, "
                       f"{len(scenes)} scene(s), saved={state.get('is_saved')}, "
                       f"dirty={state.get('is_dirty')}); set BAS_LIVE_RESET=1 to checkpoint and reset it")
                raise unittest.SkipTest(msg)
            cls.checkpoint = cls._checkpoint()
        setup = _execute(_code("r.setup()"))
        if setup.get("objects") != 0:
            raise AssertionError(f"live scene was not reset: {setup}")

    @classmethod
    def _checkpoint(cls):
        handle, path = tempfile.mkstemp(prefix="bas_live_", suffix=".blend")
        os.close(handle)
        os.unlink(path)
        saved = _execute(
            "import bpy\n"
            f"bpy.ops.wm.save_as_mainfile(filepath={path!r}, copy=True)\n"
            f"result = {{'saved': {path!r}}}\n"
        )
        if saved.get("saved") != path or not os.path.isfile(path):
            raise AssertionError(f"could not checkpoint the live scene: {saved}")
        print(f"live scene checkpoint: {path}", flush=True)
        return path

    @classmethod
    def tearDownClass(cls):
        _execute(_code("r.finish()"))

    def _run(self, module, function):
        outcome = _execute(_code(f"r.run({module!r}, {function!r})"))
        self.assertEqual(outcome.get("status"), "PASS", outcome)

    # Keep these in sync with the functions that call requires_gpu() in tests/test_*.py.
    def test_toon_scene_lighting_eevee(self):
        self._run("test_npr", "test_toon_scene_lighting_eevee")

    def test_wire_review_restores_color_and_movie_settings(self):
        self._run("test_preservation", "test_wire_review_restores_color_and_movie_settings")

    def test_review_shots_renders_sheet(self):
        self._run("test_qa", "test_review_shots_renders_sheet")

    def test_review_shots_material_mode(self):
        self._run("test_qa", "test_review_shots_material_mode_shows_image_textures")

    def test_render_stills_cycles_eevee_workbench(self):
        self._run("test_rendering", "test_render_stills_cycles_eevee_workbench")

    def test_lookdev_turntable_and_studio(self):
        self._run("test_rendering", "test_lookdev_turntable_and_studio")

    def test_track_camera_solves_in_ui_session(self):
        self._run("test_video", "test_track_camera_solves_in_ui_session")


if __name__ == "__main__":
    unittest.main()
