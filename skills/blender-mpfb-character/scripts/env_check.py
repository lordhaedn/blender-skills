"""Stage 1 health check for the MPFB character skill.

Run inside Blender (MCP or ``blender --background --python``). It verifies the
add-on import path, service interfaces, target data, numpy availability and the
MPFB self-test operator. The MPFB unit-test operator needs pytest; when pytest is
not bundled it is reported as skipped rather than failed.

Usage:
  run_in_blender.py --tool env_check -- --payload '{"unit_tests": false}'
  Blender Lab MCP: import env_check; result = env_check.run({})
"""

import importlib.util
import os
import sys
import time

_HERE = os.path.dirname(os.path.abspath(__file__)) if "__file__" in globals() else os.getcwd()
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import _bpyx as bx  # noqa: E402
import _mpfb_common as mc  # noqa: E402
import bpy  # noqa: E402


def _check(name, fn):
    try:
        detail = fn()
        ok = True
        if isinstance(detail, dict) and "ok" in detail:
            ok = bool(detail["ok"])
        return {"name": name, "ok": ok, "detail": detail}
    except Exception as exc:
        return {"name": name, "ok": False, "error": "%s: %s" % (type(exc).__name__, exc)}


def _run_unit_tests(window=None, operator=None):
    try:
        __import__("pytest")
    except Exception:
        return {
            "ok": True,
            "status": "skipped",
            "reason": "pytest is not bundled with this Blender Python",
        }

    window = window if window is not None else bpy.context.window
    if window is None:
        return {
            "ok": True,
            "status": "skipped",
            "reason": "no window is available to run the MPFB self-test",
        }

    original_scene = window.scene
    scratch = bpy.data.scenes.new("MPFB_ENVCHECK_SCRATCH")
    before = set(bpy.data.objects)
    try:
        window.scene = scratch
        started = time.time()
        result = (operator or bpy.ops.mpfb.unit_tests)()
        finished = "FINISHED" in result
        return {
            "ok": finished,
            "status": "ran" if finished else "failed",
            "operator_result": list(result),
            "seconds": round(time.time() - started, 2),
        }
    finally:
        window.scene = original_scene
        for obj in set(bpy.data.objects) - before:
            try:
                bpy.data.objects.remove(obj, do_unlink=True)
            except Exception:
                pass
        bpy.data.scenes.remove(scratch)


def _interface_checks():
    services = mc.get_services()
    target_service = services["TargetService"]
    human_service = services["HumanService"]
    defaults = target_service.get_default_macro_info_dict()
    stack = target_service.calculate_target_stack_from_macro_info_dict(defaults)
    target_dir = services["LocationService"].get_mpfb_data("targets")
    regions = {}
    for name in sorted(os.listdir(target_dir)):
        path = os.path.join(target_dir, name)
        if not os.path.isdir(path) or name.startswith("_"):
            continue
        count = 0
        for root, _dirs, files in os.walk(path):
            count += sum(1 for file_name in files if file_name.endswith(".target.gz"))
        if count:
            regions[name] = count

    required = {
        "HumanService.create_human": human_service.create_human,
        "HumanService.serialize_to_json_string": human_service.serialize_to_json_string,
        "HumanService.deserialize_from_dict": human_service.deserialize_from_dict,
        "HumanService.get_default_deserialization_settings": human_service.get_default_deserialization_settings,
        "TargetService.get_default_macro_info_dict": target_service.get_default_macro_info_dict,
        "TargetService.calculate_target_stack_from_macro_info_dict": target_service.calculate_target_stack_from_macro_info_dict,
        "TargetService.bulk_load_targets": target_service.bulk_load_targets,
        "TargetService.get_target_value": target_service.get_target_value,
        "TargetService.set_target_value": target_service.set_target_value,
        "TargetService.get_target_stack": target_service.get_target_stack,
        "TargetService.encode_shapekey_name": target_service.encode_shapekey_name,
        "TargetService.decode_shapekey_name": target_service.decode_shapekey_name,
        "TargetService.filename_to_shapekey_name": target_service.filename_to_shapekey_name,
    }
    missing = [name for name, value in required.items() if not callable(value)]
    if missing:
        raise RuntimeError("Missing callables: " + ", ".join(missing))

    presets = human_service.get_list_of_human_presets()
    return {
        "mpfb_version": list(services["mpfb"].VERSION),
        "default_macro_keys": sorted(k for k in defaults if k != "race"),
        "default_race_keys": sorted(defaults["race"]),
        "default_stack_size": len(stack),
        "target_regions": regions,
        "target_total": sum(regions.values()),
        "human_presets": len(presets) if presets is not None else 0,
    }


def run(payload=None, unit_tests=None, **_):
    try:
        payload = mc.merge_payload(payload, unit_tests=unit_tests)
        started = time.time()
        checks = []

        checks.append(
            _check(
                "bpy",
                lambda: {
                    "version": bpy.app.version_string,
                    "engine": bpy.context.scene.render.engine,
                    "engines": [
                        item.identifier
                        for item in bpy.types.RenderSettings.bl_rna.properties["engine"].enum_items
                    ],
                },
            )
        )
        checks.append(
            _check(
                "numpy",
                lambda: {"version": __import__("numpy").__version__},
            )
        )
        checks.append(
            _check(
                "optional_modules",
                lambda: {
                    name: bool(importlib.util.find_spec(name))
                    for name in ("PIL", "scipy", "pytest")
                },
            )
        )
        checks.append(_check("mpfb_interfaces", _interface_checks))
        if payload.get("unit_tests", True):
            checks.append(_check("mpfb_unit_tests", _run_unit_tests))

        critical = []
        for check in checks:
            if check["name"] == "mpfb_unit_tests":
                detail = check.get("detail") or {}
                if detail.get("status") == "skipped":
                    continue
            critical.append(check)
        return {
            "ok": all(check["ok"] for check in critical),
            "seconds": round(time.time() - started, 2),
            "checks": checks,
            "notes": [
                "The MPFB extension namespace is bl_ext.blender_org.mpfb; a bare 'mpfb' import fails.",
                "MCP exec does not prebind bpy; scripts must import it explicitly.",
                "Blender Python has numpy but no PIL or scipy; all image work is numpy-only.",
            ],
        }
    except Exception as exc:
        return mc.error_result(exc)


if __name__ == "__main__":
    parser = bx.parser(__doc__)
    parser.add_argument("--payload", default=None, help="JSON payload object")
    parser.add_argument("--no-unit-tests", dest="unit_tests", action="store_false", default=None,
                        help="skip the MPFB self-test operator")
    parser.add_argument("--save", default=None, help="save .blend after a successful run")
    bx.cli(run, parser)
