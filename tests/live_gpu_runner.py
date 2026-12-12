"""In-Blender helper for tests/test_gpu_live.py.

Imported inside a live Blender Lab MCP session. It isolates each GPU test with a
factory-empty scene and restores render/shading settings between tests. Only the
host runner calls setup(), which resets the live file, so the runner checks that
nothing would be lost (or that BAS_LIVE_RESET=1 asked for a checkpoint) first.
"""
import importlib
import pathlib
import shutil
import sys
import traceback

import bpy

ROOT = pathlib.Path(__file__).resolve().parent.parent
BASELINE_KEY = "bas_gpu_baseline"


def _drop_tmp(tmp):
    if tmp is not None:
        shutil.rmtree(tmp, ignore_errors=True)


def setup():
    """Load a factory-empty file in a request of its own; operators after this can see a stale context."""
    bpy.ops.wm.read_homefile(use_factory_startup=True, use_empty=True, load_ui=False)
    bpy.app.driver_namespace.pop(BASELINE_KEY, None)
    # The live Python session outlives edits to the test files: reload the modules the
    # tests import so a long-running window runs the current code. Reloading run_all
    # creates a new TMP directory, so drop the previous run's test artifacts.
    old_tmp = getattr(sys.modules.get("run_all"), "TMP", None)
    for name in ("run_all", "fixtures", "_bpyx"):
        module = sys.modules.get(name)
        if module is not None:
            importlib.reload(module)
    _drop_tmp(old_tmp)
    return {"objects": len(bpy.data.objects), "scenes": [s.name for s in bpy.data.scenes]}


def _paths():
    for path in (str(ROOT / "tests"), str(ROOT / "shared"),
                 str(ROOT / "skills" / "blender-core" / "scripts")):
        if path not in sys.path:
            sys.path.insert(0, path)


def _capture():
    sc = bpy.context.scene
    r = sc.render
    # Snapshot the settings the GPU tests touch. When a test starts changing another
    # scene or render property, add it here and to _apply() so it cannot leak forward.
    base = {
        "engine": r.engine, "rx": r.resolution_x, "ry": r.resolution_y,
        "pct": r.resolution_percentage, "filepath": r.filepath,
        "film_transparent": r.film_transparent, "file_format": r.image_settings.file_format,
        "use_border": r.use_border, "use_compositing": r.use_compositing,
        "use_sequencer": r.use_sequencer, "pixel_aspect_x": r.pixel_aspect_x,
        "view_transform": sc.view_settings.view_transform,
        "shading_light": sc.display.shading.light,
        "shading_color_type": sc.display.shading.color_type,
        "shading_cavity": sc.display.shading.show_cavity,
        "shading_outline": sc.display.shading.show_object_outline,
        "frame_start": sc.frame_start, "frame_end": sc.frame_end,
        "frame_current": sc.frame_current,
        "world": sc.world.name if sc.world else None,
    }
    if hasattr(r.image_settings, "media_type"):
        base["media_type"] = r.image_settings.media_type
    return base


def _clear():
    sc = bpy.context.scene
    sc.active_clip = None
    for clip in list(bpy.data.movieclips):
        bpy.data.movieclips.remove(clip)
    for ob in list(bpy.data.objects):
        bpy.data.objects.remove(ob, do_unlink=True)
    for other in list(bpy.data.scenes):
        if other != sc:
            bpy.data.scenes.remove(other)
    bpy.data.orphans_purge(do_local_ids=True, do_linked_ids=True, do_recursive=True)


def _apply(base):
    sc = bpy.context.scene
    r = sc.render
    r.engine = base["engine"]
    r.resolution_x, r.resolution_y = base["rx"], base["ry"]
    r.resolution_percentage = base["pct"]
    r.filepath = base["filepath"]
    r.film_transparent = base["film_transparent"]
    if "media_type" in base and hasattr(r.image_settings, "media_type"):
        r.image_settings.media_type = base["media_type"]
    r.image_settings.file_format = base["file_format"]
    r.use_border, r.use_compositing, r.use_sequencer = (
        base["use_border"], base["use_compositing"], base["use_sequencer"])
    r.pixel_aspect_x = base["pixel_aspect_x"]
    sc.view_settings.view_transform = base["view_transform"]
    sh = sc.display.shading
    sh.light, sh.color_type = base["shading_light"], base["shading_color_type"]
    sh.show_cavity, sh.show_object_outline = base["shading_cavity"], base["shading_outline"]
    sc.camera = None
    sc.frame_start, sc.frame_end = base["frame_start"], base["frame_end"]
    sc.frame_set(base["frame_current"])
    sc.world = bpy.data.worlds.get(base["world"]) if base["world"] else None


def restore():
    base = bpy.app.driver_namespace.get(BASELINE_KEY)
    if base is None:
        base = _capture()
        bpy.app.driver_namespace[BASELINE_KEY] = base
    _clear()
    _apply(base)
    bpy.context.view_layer.update()


def run(module, function):
    _paths()
    import run_all  # noqa: F401  (sets up TMP and the shared/test paths)

    restore()
    mod = importlib.import_module(module)
    mod = importlib.reload(mod)
    fn = getattr(mod, function)
    try:
        fn()
        return {"test": f"{module}::{function}", "status": "PASS"}
    except Exception as e:  # noqa: BLE001 - report the failure, keep the live session usable
        return {"test": f"{module}::{function}", "status": "FAIL",
                "error": f"{type(e).__name__}: {e}", "traceback": traceback.format_exc(limit=8)}


def finish():
    """Leave a factory-empty, non-dirty session so the next run passes the safety gate."""
    bpy.ops.wm.read_homefile(use_factory_startup=True, use_empty=True, load_ui=False)
    bpy.app.driver_namespace.pop(BASELINE_KEY, None)
    _drop_tmp(getattr(sys.modules.get("run_all"), "TMP", None))
    return {"objects": len(bpy.data.objects), "scenes": [s.name for s in bpy.data.scenes]}
