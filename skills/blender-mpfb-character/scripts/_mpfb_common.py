"""Shared helpers for the MPFB character skill.

All scripts run inside a live Blender session (through the Blender Lab MCP add-on)
or a headless process started by ``run_in_blender.py``. Blender's Python has numpy
but no PIL or scipy, so every image operation in this skill is numpy-only.

Usage:
  Import this helper from sibling scripts; it has no command line of its own.
"""

import importlib
import json
import os
import re
import traceback

import bpy
from mathutils import Vector


def import_mpfb():
    """Import the MPFB add-on, trying the Blender 4.2+ extension namespace first."""
    errors = []
    for module_name in ("bl_ext.blender_org.mpfb", "mpfb"):
        try:
            return importlib.import_module(module_name)
        except Exception as exc:  # pragma: no cover - environment dependent
            errors.append("%s: %r" % (module_name, exc))
    raise ImportError("Could not import MPFB. Tried: " + "; ".join(errors))


def _disabled_mpfb_error():
    return RuntimeError(
        "MPFB is installed but not enabled; enable it in Preferences > Extensions"
    )


def _mpfb_registered(mpfb):
    """Return True/False, or None when registration cannot be determined.

    A module can be importable while the extension is disabled; in that state the
    service submodules fail to initialize. ``preferences.addons`` is the stable
    registration marker across the legacy ``mpfb`` and ``bl_ext...`` namespaces.
    """
    preferences = getattr(bpy.context, "preferences", None)
    addons = getattr(preferences, "addons", None)
    if addons is None:
        return None
    try:
        return mpfb.__name__ in addons
    except Exception:
        return None


def _disabled_symptom(exc):
    """True for the failure mode of importing services while MPFB is disabled."""
    return isinstance(exc, TypeError) and "'NoneType' object is not subscriptable" in str(exc)


def get_services():
    """Return the MPFB service classes and the add-on module."""
    mpfb = import_mpfb()
    registered = _mpfb_registered(mpfb)
    if registered is False:
        raise _disabled_mpfb_error()
    try:
        services = importlib.import_module(mpfb.__name__ + ".services")
        props = importlib.import_module(mpfb.__name__ + ".entities.objectproperties")
        human_props = props.HumanObjectProperties
    except Exception as exc:
        if registered is None and _disabled_symptom(exc):
            raise _disabled_mpfb_error() from exc
        raise
    if human_props is None:
        if registered is None:
            raise _disabled_mpfb_error()
        raise RuntimeError(
            "MPFB is enabled but did not expose HumanObjectProperties; reinstall or update MPFB"
        )
    return {
        "mpfb": mpfb,
        "HumanService": services.HumanService,
        "TargetService": services.TargetService,
        "MeshService": services.MeshService,
        "FaceService": services.FaceService,
        "LocationService": services.LocationService,
        "HumanObjectProperties": human_props,
    }


def is_human(obj, human_props=None):
    if obj is None or obj.type != "MESH":
        return False
    if human_props is None:
        human_props = get_services()["HumanObjectProperties"]
    try:
        return bool(
            human_props.get_value("is_human_project", False, entity_reference=obj)
        )
    except Exception:
        return False


def get_human(payload=None, required=True):
    """Resolve a human basemesh from a payload.

    Accepts ``{"object": "Human"}``. Without ``object``, uses the active object
    when it is an MPFB human, otherwise the only MPFB human in the file. The
    ``name`` key is not consulted here because ``targets`` uses it for a single
    expression target.
    """
    payload = payload or {}
    services = get_services()
    human_props = services["HumanObjectProperties"]
    name = payload.get("object")
    if name:
        obj = bpy.data.objects.get(name)
        if obj is None:
            raise ValueError("No object named %r" % name)
        if not is_human(obj, human_props):
            raise ValueError("%r is not an MPFB human basemesh" % name)
        return obj

    active = bpy.context.view_layer.objects.active
    if is_human(active, human_props):
        return active

    candidates = [
        obj for obj in bpy.context.scene.objects if is_human(obj, human_props)
    ]
    if len(candidates) == 1:
        return candidates[0]
    if not candidates:
        if required:
            raise ValueError(
                "No MPFB human found. Run generate_human first or pass object=<name>."
            )
        return None
    raise ValueError(
        "Several MPFB humans found (%s). Pass object=<name>."
        % ", ".join(sorted(obj.name for obj in candidates))
    )


def mark_generated(obj, macro=None):
    obj["mpfb_skill_generated"] = True
    if macro is not None:
        obj["mpfb_skill_macro"] = json.dumps(macro, sort_keys=True)


def merge_macro_info(defaults, overrides):
    """Merge and validate a partial macro dict (including nested ``race``)."""
    macro = dict(defaults)
    macro["race"] = dict(defaults.get("race", {}))
    overrides = overrides or {}
    for key, value in overrides.items():
        if key == "race":
            if not isinstance(value, dict):
                raise ValueError("race override must be a dict")
            for race_key, race_value in value.items():
                if race_key not in macro["race"]:
                    raise ValueError(
                        "Unknown race %r. Valid: %s"
                        % (race_key, ", ".join(sorted(macro["race"])))
                    )
                macro["race"][race_key] = float(race_value)
        else:
            if key not in macro:
                raise ValueError(
                    "Unknown macro %r. Valid: %s"
                    % (key, ", ".join(k for k in sorted(macro) if k != "race"))
                )
            macro[key] = float(value)
    for key, value in macro.items():
        if key == "race":
            for race_key, race_value in value.items():
                if not -0.01 <= race_value <= 1.01:
                    raise ValueError("race.%s must be in [0, 1]" % race_key)
        elif not -0.01 <= value <= 1.01:
            raise ValueError("%s must be in [0, 1]" % key)
    return macro


def _depsgraph():
    bpy.context.view_layer.update()
    return bpy.context.evaluated_depsgraph_get()


def evaluated_bbox(obj, include_helpers=False):
    """World-space bounding box of the evaluated (visible) mesh."""
    states = []
    if include_helpers:
        for mod in obj.modifiers:
            if mod.type == "MASK" and mod.show_viewport:
                states.append((mod, mod.show_viewport))
                mod.show_viewport = False
    try:
        depsgraph = _depsgraph()
        evaluated = obj.evaluated_get(depsgraph)
        mesh = evaluated.to_mesh()
        world = evaluated.matrix_world
        points = [world @ vertex.co for vertex in mesh.vertices]
        evaluated.to_mesh_clear()
    finally:
        for mod, state in states:
            mod.show_viewport = state
        _depsgraph()

    if not points:
        raise ValueError("Human has no evaluated vertices")
    minimum = Vector(
        (
            min(point.x for point in points),
            min(point.y for point in points),
            min(point.z for point in points),
        )
    )
    maximum = Vector(
        (
            max(point.x for point in points),
            max(point.y for point in points),
            max(point.z for point in points),
        )
    )
    return {
        "min": minimum,
        "max": maximum,
        "center": (minimum + maximum) * 0.5,
        "dimensions": maximum - minimum,
    }


def evaluated_vertex_coordinates(obj):
    """Return evaluated world coordinates aligned with base-mesh vertex indices.

    The MPFB helper MASK modifier removes vertices, so it is temporarily disabled.
    Subdivision is also disabled because it changes topology. Armature and other
    deform-only modifiers are left enabled.
    """
    states = []
    for mod in obj.modifiers:
        if mod.type in {"MASK", "SUBSURF"} and mod.show_viewport:
            states.append((mod, mod.show_viewport))
            mod.show_viewport = False
    try:
        depsgraph = _depsgraph()
        evaluated = obj.evaluated_get(depsgraph)
        mesh = evaluated.to_mesh()
        world = evaluated.matrix_world
        coordinates = [world @ vertex.co for vertex in mesh.vertices]
        evaluated.to_mesh_clear()
        return coordinates
    finally:
        for mod, state in states:
            mod.show_viewport = state
        _depsgraph()


def target_stack_detail(obj):
    """Return the non-macro shape keys (detail and expression targets)."""
    services = get_services()
    target_service = services["TargetService"]
    stack = target_service.get_target_stack(obj)
    detail = []
    for entry in stack:
        raw_name = entry["target"]
        if raw_name.startswith("$md"):
            continue
        name = target_service.decode_shapekey_name(raw_name)
        detail.append(
            {
                "target": name,
                "shapekey": entry["target"],
                "value": round(float(entry["value"]), 6),
            }
        )
    return detail


def object_stats(obj):
    services = get_services()
    bbox = evaluated_bbox(obj)
    shape_keys = obj.data.shape_keys.key_blocks if obj.data.shape_keys else []
    return {
        "object": obj.name,
        "vertices": len(obj.data.vertices),
        "polygons": len(obj.data.polygons),
        "shapekeys": len(shape_keys),
        "bbox_min": [round(v, 5) for v in bbox["min"]],
        "bbox_max": [round(v, 5) for v in bbox["max"]],
        "dimensions": [round(v, 5) for v in bbox["dimensions"]],
        "height": round(bbox["dimensions"].z, 5),
        "macros": services["TargetService"].get_macro_info_dict_from_basemesh(obj),
        "detail_targets": target_stack_detail(obj),
    }


def ensure_dir(path):
    if not path:
        raise ValueError("output path is required")
    os.makedirs(path, exist_ok=True)
    return os.path.abspath(path)


_UNSAFE_FILENAME = re.compile(r"[^A-Za-z0-9_-]+")


def sanitize_filename_component(value, fallback="output"):
    """Reduce a camera name or tag to a conservative ``[A-Za-z0-9_-]`` stem."""
    text = "" if value is None else str(value)
    cleaned = _UNSAFE_FILENAME.sub("_", text).strip("_")
    return cleaned or fallback


def safe_output_path(output_dir, *parts, extension=".png"):
    """Join sanitized components under ``output_dir`` and reject any escape.

    Every component is reduced by :func:`sanitize_filename_component`; the result
    is resolved with ``os.path.abspath`` and must stay inside ``output_dir``.
    """
    if not output_dir:
        raise ValueError("output_dir is required")
    root = os.path.abspath(output_dir)
    names = [sanitize_filename_component(part, "part") for part in parts if part not in (None, "")]
    if not names:
        raise ValueError("output name requires at least one component")
    name = "_".join(names) + extension
    target = os.path.abspath(os.path.join(root, name))
    if os.path.commonpath([root, target]) != root:
        raise ValueError("Refusing to write outside output_dir: %r" % target)
    return target


def payload_dict(payload=None):
    """Return a payload mapping from a dict or a JSON object string."""
    if payload is None:
        return {}
    if isinstance(payload, dict):
        return dict(payload)
    if isinstance(payload, str):
        if not payload.strip():
            return {}
        parsed = json.loads(payload)
        if not isinstance(parsed, dict):
            raise TypeError("payload JSON must be an object")
        return parsed
    raise TypeError("payload must be a dict or a JSON object string")


def merge_payload(payload=None, **overrides):
    """Overlay non-None keyword overrides (CLI flags) on a payload mapping."""
    data = payload_dict(payload)
    for key, value in overrides.items():
        if value is not None:
            data[key] = value
    return data


def json_value(value, name="value"):
    """Parse a JSON command-line argument, leaving non-strings untouched."""
    if not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except ValueError as exc:
        raise ValueError("%s must be valid JSON: %s" % (name, exc)) from exc


def error_result(exc):
    return {
        "ok": False,
        "error": "%s: %s" % (type(exc).__name__, exc),
        "traceback": traceback.format_exc(),
    }
