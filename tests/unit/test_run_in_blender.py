import importlib.util
import io
import json
import os
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

MODULE_PATH = os.path.join(
    os.path.dirname(__file__),
    "..",
    "..",
    "skills",
    "blender-core",
    "scripts",
    "run_in_blender.py",
)
spec = importlib.util.spec_from_file_location("run_in_blender", MODULE_PATH)
assert spec is not None and spec.loader is not None
run_in_blender = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run_in_blender)

TRACK_CAMERA = str(
    Path(MODULE_PATH).resolve().parents[3]
    / "skills"
    / "blender-video-editing"
    / "scripts"
    / "track_camera.py"
)


class WslBlenderDetectionTests(unittest.TestCase):
    @unittest.skipIf(os.name == "nt", "WSL detection only applies on POSIX hosts")
    def test_finds_windows_blender_on_wsl_mounts(self):
        with tempfile.TemporaryDirectory() as td:
            mount_root = os.path.join(td, "mnt")
            exe = os.path.join(
                mount_root,
                "c",
                "Program Files",
                "Blender Foundation",
                "Blender 5.3",
                "blender.exe",
            )
            os.makedirs(os.path.dirname(exe))
            with open(exe, "w", encoding="utf-8") as f:
                f.write("")

            env = {"WSL_DISTRO_NAME": "Ubuntu", "WSL_MOUNT_ROOT": mount_root}
            with mock.patch.dict(os.environ, env, clear=True), \
                 mock.patch.object(run_in_blender.shutil, "which", return_value=None), \
                 mock.patch.object(run_in_blender, "_wslpath", return_value=None):
                self.assertEqual(run_in_blender.find_blender(), exe)

    def test_blender_exe_override_accepts_windows_path_on_wsl(self):
        windows_exe = r"C:\Program Files\Blender Foundation\Blender 5.3\blender.exe"
        wsl_exe = "/mnt/c/Program Files/Blender Foundation/Blender 5.3/blender.exe"
        with mock.patch.dict(os.environ, {"BLENDER_EXE": windows_exe}, clear=True), \
             mock.patch.object(run_in_blender, "is_wsl", return_value=True), \
             mock.patch.object(run_in_blender, "_wslpath", return_value=wsl_exe), \
             mock.patch.object(os.path, "exists", return_value=True), \
             mock.patch.object(os.path, "isfile", side_effect=lambda p: p == wsl_exe):
            self.assertEqual(run_in_blender.find_blender(), wsl_exe)

    def test_blender_exe_override_still_accepts_wsl_path_on_wsl(self):
        wsl_exe = "/mnt/c/Program Files/Blender Foundation/Blender 5.3/blender.exe"
        with mock.patch.dict(os.environ, {"BLENDER_EXE": wsl_exe}, clear=True), \
             mock.patch.object(run_in_blender, "is_wsl", return_value=True), \
             mock.patch.object(os.path, "isfile", side_effect=lambda p: p == wsl_exe):
            self.assertEqual(run_in_blender.find_blender(), wsl_exe)

    def test_convert_rest_paths_only_touches_known_path_flags(self):
        exe = "/mnt/c/Program Files/Blender Foundation/Blender 5.3/blender.exe"
        rest = ["--save", "out.blend", "--objects", "Cube", "--output", "render.png"]
        with mock.patch.object(run_in_blender, "is_wsl", return_value=True), \
             mock.patch.object(run_in_blender, "_wslpath", side_effect=lambda style, value: f"WIN:{value}"):
            out = run_in_blender.convert_rest_paths(rest, exe)
        self.assertEqual(out[1], f"WIN:{os.path.abspath('out.blend')}")
        self.assertEqual(out[3], "Cube")
        self.assertEqual(out[5], f"WIN:{os.path.abspath('render.png')}")

    def test_convert_rest_paths_handles_mpfb_image_flags(self):
        exe = "/mnt/c/Blender/blender.exe"
        rest = ["--reference", "ref.png", "--render-image", "rend.png", "--diff-path", "diff.png"]
        with mock.patch.object(run_in_blender, "is_wsl", return_value=True), \
             mock.patch.object(run_in_blender, "_wslpath", side_effect=lambda style, value: f"WIN:{value}"):
            out = run_in_blender.convert_rest_paths(rest, exe)
        self.assertEqual(out, ["--reference", f"WIN:{os.path.abspath('ref.png')}",
                               "--render-image", f"WIN:{os.path.abspath('rend.png')}",
                               "--diff-path", f"WIN:{os.path.abspath('diff.png')}"])

    def test_to_windows_path_does_not_rewrite_blend_relative_or_windows_paths(self):
        exe = "/mnt/c/Program Files/Blender Foundation/Blender 5.3/blender.exe"
        with mock.patch.object(run_in_blender, "is_wsl", return_value=True), \
             mock.patch.object(run_in_blender, "_wslpath", return_value="SHOULD_NOT_BE_USED"):
            self.assertEqual(run_in_blender.to_windows_path("//out.png", exe), "//out.png")
            self.assertEqual(run_in_blender.to_windows_path(r"C:\tmp\out.png", exe), r"C:\tmp\out.png")

    def test_live_matches_converts_blend_paths_for_a_windows_live_blender(self):
        with mock.patch.object(run_in_blender, "is_wsl", return_value=True), \
             mock.patch.object(run_in_blender, "_wslpath",
                               side_effect=lambda style, value: ("C:/work/Scene.blend" if "Scene" in value
                                                                else "C:/work/Other.blend")):
            self.assertTrue(run_in_blender.live_matches("/home/me/Scene.blend", r"C:\work\Scene.blend", True))
            self.assertFalse(run_in_blender.live_matches("/home/me/Other.blend", r"C:\work\Scene.blend", True))

    def test_convert_rest_paths_handles_lists_inline_values_and_missing_values(self):
        exe = "/mnt/c/Blender/blender.exe"
        rest = ["--save", "--spec=nodes.json", "--in", "assets/*.fbx", "more.glb",
                "--map=auto", "--map", "bones.json", "--hdri", "//sky.hdr", "--objects", "Cube",
                "--", "--image", "untouched.png"]
        with mock.patch.object(run_in_blender, "is_wsl", return_value=True), \
             mock.patch.object(run_in_blender, "_wslpath", side_effect=lambda style, value: f"WIN:{value}"):
            out = run_in_blender.convert_rest_paths(rest, exe)
        self.assertEqual(out, ["--save", f"--spec=WIN:{os.path.abspath('nodes.json')}", "--in",
                               f"WIN:{os.path.abspath('assets/*.fbx')}", f"WIN:{os.path.abspath('more.glb')}",
                               "--map=auto", "--map", f"WIN:{os.path.abspath('bones.json')}",
                               "--hdri", "//sky.hdr", "--objects", "Cube",
                               "--", "--image", "untouched.png"])


class RunnerCliTests(unittest.TestCase):
    def invoke(self, args, data=None, code=0, probe=None, tool=None):
        result = mock.MagicMock(stdout=io.StringIO((data or "") + ("\nerror detail" if code else "")))
        result.__enter__.return_value = result
        result.wait.return_value = code
        if probe is None:
            probe = mock.patch.object(run_in_blender.mcp_live, "probe",
                                      side_effect=run_in_blender.mcp_live.LiveUnavailable("no live"))
        elif isinstance(probe, BaseException):
            probe = mock.patch.object(run_in_blender.mcp_live, "probe", side_effect=probe)
        else:
            probe = mock.patch.object(run_in_blender.mcp_live, "probe", return_value=probe)
        if isinstance(tool, BaseException):
            run_tool = mock.patch.object(run_in_blender.mcp_live, "run_tool", side_effect=tool)
        else:
            run_tool = mock.patch.object(run_in_blender.mcp_live, "run_tool", return_value=tool or {"ok": True})
        with mock.patch("sys.argv", ["runner", *args]), \
             mock.patch.object(run_in_blender, "find_blender", return_value="blender"), \
             mock.patch.object(run_in_blender.subprocess, "Popen", return_value=result) as run, \
             probe, run_tool as live_run, \
             redirect_stdout(io.StringIO()) as stdout:
            status = run_in_blender.main()
        self.live_run = live_run
        return status, [json.loads(s) for s in stdout.getvalue().splitlines()], run

    def test_installed_tools_are_discoverable_without_blender(self):
        status, rows, run = self.invoke(["--list"])
        self.assertEqual(status, 0)
        tools = rows[0]["tools"]
        self.assertEqual(tools["qa_check"], "blender-asset-qa")
        self.assertNotIn("_bpyx", tools)
        self.assertNotIn("track_camera", tools)
        run.assert_not_called()
        status, rows, run = self.invoke(["--tool", "../unknown"])
        self.assertEqual(status, 2)
        self.assertFalse(rows[0]["ok"])
        run.assert_not_called()

    def test_partial_install_only_lists_tools_from_installed_siblings(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for name in ("blender-core", "blender-framing", "blender-unfinished", "other-tools"):
                location = root / name
                (location / "scripts").mkdir(parents=True)
                if name != "blender-unfinished":
                    (location / "SKILL.md").touch()
                (location / "scripts" / (name.rpartition("-")[-1] + ".py")).touch()
            here = root / "blender-core" / "scripts" / "run_in_blender.py"
            for hidden in ("run_in_blender.py", "_bpyx.py", "track_camera.py", "mcp_live.py"):
                (here.parent / hidden).touch()
            with mock.patch.object(run_in_blender, "__file__", str(here)):
                self.assertEqual(set(run_in_blender.catalog()), {"core", "framing"})
                (here.parent / "framing.py").touch()
                with self.assertRaisesRegex(ValueError, "ambiguous tool framing"):
                    run_in_blender.catalog()

    def test_named_tool_resolves_to_the_installed_script(self):
        status, rows, run = self.invoke(["--tool", "qa_check", "--", "--help"], '@@JSON@@{"ok":true}\n')
        self.assertEqual(status, 0)
        cmd = run.call_args.args[0]
        self.assertTrue(cmd[cmd.index("-P") + 1].endswith(os.path.join("scripts", "qa_check.py")))
        self.assertEqual(cmd[-2:], ["--", "--help"])

    def test_empty_never_resets_a_supplied_file(self):
        for args in (["--empty", "--blend", "scene.blend"], ["--user-prefs", "--empty"]):
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exc:
                self.invoke([*args, "tool.py"])
            self.assertEqual(exc.exception.code, 2)
        status, _, run = self.invoke(["--empty", "tool.py"], '@@JSON@@{"ok":true}')
        cmd = run.call_args.args[0]
        self.assertEqual(status, 0)
        self.assertLess(cmd.index("--python-expr"), cmd.index("-P"))

    def test_check_result_is_distinct_from_execution_status(self):
        data = 'Blender banner\n@@JSON@@{"ok":true,"pass":false}\n'
        self.assertEqual(self.invoke(["qa.py"], data)[0], 0)
        self.assertEqual(self.invoke(["--require-pass", "qa.py"], data)[0], 3)
        self.assertEqual(self.invoke(["--require-pass", "qa.py"], '@@JSON@@{"ok":true}')[0], 3)
        self.assertEqual(self.invoke(["--require-pass", "qa.py"], '@@JSON@@{"ok":true,"pass":true}')[0], 0)

    def test_failed_or_interrupted_stream_cannot_report_success(self):
        for data in ("Blender quit", "@@JSON@@bad", "@@JSON@@[]", '@@JSON@@{"ok":false}'):
            status, rows, _ = self.invoke(["tool.py"], data)
            self.assertEqual(status, 1)
            self.assertFalse(rows[-1]["ok"])
        status, rows, _ = self.invoke(["tool.py"], '@@JSON@@{"ok":true}\n', code=1)
        self.assertEqual(status, 1)
        self.assertEqual(rows[-1]["log_tail"], ["error detail"])
        self.assertTrue(rows[0]["ok"])

    def test_rejects_missing_option_value_before_running_blender(self):
        stderr = io.StringIO()
        with mock.patch("sys.argv", ["runner", "skill.py", "--blend"]), \
             mock.patch.object(run_in_blender, "find_blender") as find, redirect_stderr(stderr):
            with self.assertRaises(SystemExit) as exc:
                run_in_blender.main()
        self.assertEqual(exc.exception.code, 2)
        self.assertIn("--blend", stderr.getvalue())
        find.assert_not_called()

    def test_factory_startup_precedes_opening_the_input_file(self):
        status, rows, run = self.invoke(["--blend", "scene.blend", "skill.py", "--", "--objects", "Cube"],
                                        '@@JSON@@{"ok":true}\n')
        self.assertEqual(status, 0)
        self.assertEqual(run.call_args.args[0], ["blender", "-b", "--factory-startup", "scene.blend",
                                                "--python-exit-code", "1", "-P", "skill.py", "--", "--objects", "Cube"])
        self.assertEqual(rows[0]["ok"], True)
        self.assertEqual(rows[0]["backend"], "cli")
        self.assertEqual(rows[0]["fallback"], "no live")

    def test_batch_rows_are_visible_before_blender_exits(self):
        def lines():
            yield '@@JSON@@{"file":"first.blend","ok":true}\n'
            self.assertIn('first.blend', stdout.getvalue())
            yield '@@JSON@@{"file":"second.blend","ok":false}\n'
            yield '@@JSON@@{"ok":true,"pass":true}\n'

        with redirect_stdout(io.StringIO()) as stdout:
            process = mock.Mock(stdout=lines())
            process.wait.return_value = 0
            status = run_in_blender._forward(process, mock.Mock(expr=None, require_pass=True))
        self.assertEqual(status, 1)
        self.assertEqual(len(stdout.getvalue().splitlines()), 3)

    def test_cli_timeout_kills_the_process_and_reports(self):
        release = threading.Event()

        class BlockingStdout:
            def __init__(self):
                self.first = True

            def __iter__(self):
                return self

            def __next__(self):
                if self.first:
                    self.first = False
                    return "Blender banner\n"
                release.wait(5)
                raise StopIteration

        process = mock.Mock(stdout=BlockingStdout())
        process.wait.return_value = 0
        try:
            with mock.patch.dict(os.environ, {"BLENDER_TIMEOUT": "0.1"}), \
                 redirect_stdout(io.StringIO()) as stdout:
                status = run_in_blender._forward(
                    process, mock.Mock(expr=None, require_pass=False), {"backend": "cli"})
        finally:
            release.set()
        self.assertEqual(status, 1)
        process.kill.assert_called_once()
        rows = [json.loads(line) for line in stdout.getvalue().splitlines()]
        self.assertFalse(rows[-1]["ok"])
        self.assertIn("timed out", rows[-1]["error"])
        self.assertEqual(rows[-1]["backend"], "cli")

    def test_expr_free_text_output_is_bounded(self):
        def lines():
            for i in range(1500):
                yield f"line {i}\n"

        process = mock.Mock(stdout=lines())
        process.wait.return_value = 0
        with redirect_stdout(io.StringIO()) as stdout:
            status = run_in_blender._forward(process, mock.Mock(expr="print(1)", require_pass=False))
        self.assertEqual(status, 0)
        self.assertEqual(len(stdout.getvalue().splitlines()), 1000)



class RunnerRoutingTests(RunnerCliTests):
    def test_auto_falls_back_to_cli_once_with_reason(self):
        status, rows, run = self.invoke(["tool.py"], '@@JSON@@{"ok":true}\n')
        self.assertEqual(status, 0)
        self.assertEqual(run.call_count, 1)
        self.assertEqual(rows[-1]["backend"], "cli")
        self.assertEqual(rows[-1]["fallback"], "no live")

    def test_live_required_exits_two_without_spawning_blender(self):
        status, rows, run = self.invoke(["--live", "tool.py"])
        self.assertEqual(status, 2)
        self.assertFalse(rows[0]["ok"])
        run.assert_not_called()

    def test_cli_never_probes_the_live_socket(self):
        status, rows, run = self.invoke(["--cli", "tool.py"], '@@JSON@@{"ok":true}\n',
                                        probe=AssertionError("probe must not run"))
        self.assertEqual(status, 0)
        self.assertEqual(rows[-1]["backend"], "cli")
        self.assertNotIn("fallback", rows[-1])
        self.assertEqual(run.call_count, 1)

    def test_blend_routes_to_mcp_only_for_the_same_live_file(self):
        live = {"version": [5, 3, 0], "filepath": "/tmp/Scene.blend", "binary_path": "/opt/blender"}
        status, rows, run = self.invoke(["--blend", "/tmp/Scene.blend", "tool.py"], probe=live,
                                        tool={"ok": True, "pass": True})
        self.assertEqual(status, 0)
        run.assert_not_called()
        self.assertEqual(rows[-1]["backend"], "mcp")
        self.assertEqual(rows[-1]["live_file"], "/tmp/Scene.blend")
        self.assertEqual(self.live_run.call_count, 1)

        status, rows, run = self.invoke(["--blend", "/tmp/Other.blend", "tool.py"],
                                        '@@JSON@@{"ok":true}\n', probe=live)
        self.assertEqual(status, 0)
        self.assertEqual(run.call_count, 1)
        self.assertEqual(rows[-1]["backend"], "cli")
        self.assertIn("not /tmp/Other.blend", rows[-1]["fallback"])

    def test_unsaved_live_scene_never_matches_a_blend_argument(self):
        live = {"version": [5, 3, 0], "filepath": "", "binary_path": "/opt/blender"}
        status, rows, run = self.invoke(["--blend", "/tmp/Scene.blend", "tool.py"],
                                        '@@JSON@@{"ok":true}\n', probe=live)
        self.assertEqual(status, 0)
        self.assertEqual(run.call_count, 1)
        self.assertEqual(rows[-1]["backend"], "cli")
        self.assertIn("unsaved", rows[-1]["fallback"])

    def test_fixed_headless_requests_never_probe(self):
        never = AssertionError("probe must not run")
        for args in (["--empty", "tool.py"], ["--user-prefs", "tool.py"],
                     ["--expr", "print(1)"], ["--tool", "batch_process", "--", "--help"],
                     ["--tool", "check_export", "--", "--help"]):
            status, rows, run = self.invoke(args, '@@JSON@@{"ok":true}\n', probe=never)
            self.assertEqual(status, 0, args)
            self.assertEqual(run.call_count, 1, args)
            self.assertEqual(rows[-1]["backend"], "cli", args)

    def test_tool_error_after_mcp_acceptance_is_not_retried_on_cli(self):
        live = {"version": [5, 3, 0], "filepath": "", "binary_path": "/opt/blender"}
        status, rows, run = self.invoke(["tool.py"], probe=live,
                                        tool={"ok": False, "error": "live exploded"})
        self.assertEqual(status, 1)
        run.assert_not_called()
        self.assertEqual(self.live_run.call_count, 1)
        self.assertEqual(rows[-1]["backend"], "mcp")
        self.assertFalse(rows[-1]["ok"])

    def test_post_send_protocol_failure_is_reported_not_retried(self):
        live = {"version": [5, 3, 0], "filepath": "", "binary_path": "/opt/blender"}
        status, rows, run = self.invoke(["tool.py"], probe=live, tool=RuntimeError("bad response"))
        self.assertEqual(status, 1)
        run.assert_not_called()
        self.assertEqual(self.live_run.call_count, 1)
        self.assertEqual(rows[-1]["backend"], "mcp")
        self.assertFalse(rows[-1]["ok"])
        self.assertIn("bad response", rows[-1]["error"])

    def test_pre_send_live_failure_falls_back_to_cli(self):
        live = {"version": [5, 3, 0], "filepath": "", "binary_path": "/opt/blender"}
        status, rows, run = self.invoke(["tool.py"], '@@JSON@@{"ok":true}\n', probe=live,
                                        tool=run_in_blender.mcp_live.LiveUnavailable("send failed"))
        self.assertEqual(status, 0)
        self.assertEqual(run.call_count, 1)
        self.assertEqual(rows[-1]["backend"], "cli")
        self.assertEqual(rows[-1]["fallback"], "send failed")

    def test_live_only_track_camera_routes_to_mcp(self):
        live = {"version": [5, 3, 0], "filepath": "", "binary_path": "/opt/blender"}
        status, rows, run = self.invoke([TRACK_CAMERA, "--", "--help"], probe=live, tool={"ok": True})
        self.assertEqual(status, 0)
        run.assert_not_called()
        self.assertEqual(self.live_run.call_count, 1)
        self.assertEqual(rows[-1]["backend"], "mcp")

    def test_git_bash_blend_path_is_unmangled_before_live_matching(self):
        target = os.path.abspath("C:/work/Scene.blend")
        live = {"version": [5, 3, 0], "filepath": target, "binary_path": "/opt/blender"}
        with mock.patch.dict(os.environ, {"MSYSTEM": "MINGW64"}):
            status, rows, run = self.invoke(
                ["--blend", "/c/work/Scene.blend", "tool.py"], probe=live, tool={"ok": True})
        self.assertEqual(status, 0)
        run.assert_not_called()
        self.assertEqual(rows[-1]["backend"], "mcp")

    def test_git_bash_live_script_path_is_unmangled(self):
        live = {"version": [5, 3, 0], "filepath": "", "binary_path": "/opt/blender"}
        with mock.patch.dict(os.environ, {"MSYSTEM": "MINGW64"}):
            status, _, run = self.invoke(
                ["/c/repos/tool.py", "--", "--help"], probe=live, tool={"ok": True})
        self.assertEqual(status, 0)
        run.assert_not_called()
        self.assertIn("C:/repos/tool.py", self.live_run.call_args.args[0])

    def test_live_only_tool_with_mismatched_blend_exits_two(self):
        live = {"version": [5, 3, 0], "filepath": "/tmp/Live.blend", "binary_path": "/opt/blender"}
        status, rows, run = self.invoke(
            [TRACK_CAMERA, "--blend", "/tmp/Other.blend", "--", "--help"], probe=live)
        self.assertEqual(status, 2)
        self.assertFalse(rows[0]["ok"])
        self.assertIn("not /tmp/Other.blend", rows[0]["error"])
        run.assert_not_called()
        self.assertEqual(self.live_run.call_count, 0)

    def test_require_pass_and_exit_codes_are_unchanged_on_both_backends(self):
        live = {"version": [5, 3, 0], "filepath": "", "binary_path": "/opt/blender"}
        self.assertEqual(self.invoke(["--live", "tool.py"], probe=live,
                                     tool={"ok": True, "pass": False})[0], 0)
        self.assertEqual(self.invoke(["--live", "--require-pass", "tool.py"], probe=live,
                                     tool={"ok": True, "pass": False})[0], 3)
        self.assertEqual(self.invoke(["--require-pass", "tool.py"], '@@JSON@@{"ok":true}')[0], 3)
        self.assertEqual(self.invoke(["tool.py"], '@@JSON@@{"ok":false}')[0], 1)


if __name__ == "__main__":
    unittest.main()
