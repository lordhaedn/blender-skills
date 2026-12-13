"""Inspect and modify MPFB macro sliders, detail targets and expressions.

Operations (payload ``op``):

``list``
    ``{"op": "list", "region": "nose", "limit": 200}``
    List target names in a data region. Use ``region="expression"`` for the
    expression unit targets.

``get``
    ``{"op": "get", "object": "Human"}``
    Return macro values, active detail/expression targets and mesh stats.

``set``
    ``{"op": "set", "object": "Human", "macro": {"gender": 0.9, "height": 0.8}}``
    Set macro sliders and reapply the macro stack. Detail targets are preserved.

``target``
    ``{"op": "target", "object": "Human", "target": "nose-base-down", "value": 1.0}``
    Load (on demand) and set one detail target shape key.

``expression``
    ``{"op": "expression", "object": "Human",
       "set": {"mouth-open": 0.6, "eye-left-closure": 1.0}}``
    Load/set raw expression unit targets from ``targets/expression/units``.

Detail target values are usually 0..1. Negative values are accepted for targets
that support an inverse direction.

Usage:
  run_in_blender.py --tool targets -- --op list --region nose --limit 50
  run_in_blender.py --tool targets -- --op target --object Human --target nose-base-down --value 1.0
  Blender Lab MCP: import targets; result = targets.run({"op": "get", "object": "Human"})
"""

import difflib
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__)) if "__file__" in globals() else os.getcwd()
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import _bpyx as bx  # noqa: E402
import _mpfb_common as mc  # noqa: E402
import bpy  # noqa: E402


def _target_root(services):
    return services["LocationService"].get_mpfb_data("targets")


def _all_target_names(target_root):
    names = set()
    for root, _dirs, files in os.walk(target_root):
        for file_name in files:
            if file_name.endswith(".target.gz") or file_name.endswith(".target"):
                stem = file_name[:-10] if file_name.endswith(".target.gz") else file_name[:-7]
                names.add(stem)
    return names


def _suggest(target_root, name):
    names = _all_target_names(target_root)
    lowered = str(name).lower()
    matches = [candidate for candidate in names if lowered in candidate.lower()]
    matches.extend(difflib.get_close_matches(name, sorted(names), n=8, cutoff=0.55))
    return sorted(set(matches))[:12]


def _list_targets(services, region, limit):
    target_root = _target_root(services)
    region_dir = os.path.join(target_root, region) if region else target_root
    if not os.path.isdir(region_dir):
        available = sorted(
            name
            for name in os.listdir(target_root)
            if os.path.isdir(os.path.join(target_root, name)) and not name.startswith("_")
        )
        raise ValueError(
            "No target region %r. Available: %s" % (region, ", ".join(available))
        )
    names = set()
    for root, _dirs, files in os.walk(region_dir):
        for file_name in files:
            if file_name.endswith(".target.gz") or file_name.endswith(".target"):
                path = os.path.join(root, file_name)
                names.add(services["TargetService"].filename_to_shapekey_name(path))
    ordered = sorted(names)
    return {
        "ok": True,
        "region": region,
        "count": len(ordered),
        "names": ordered[:limit] if limit else ordered,
        "truncated": bool(limit and len(ordered) > limit),
    }


def _find_shapekey(human, shapekey_name):
    if not human.data.shape_keys or not human.data.shape_keys.key_blocks:
        return None
    return human.data.shape_keys.key_blocks.get(shapekey_name)


def _set_target(human, services, name, value):
    target_service = services["TargetService"]
    path = target_service.target_full_path(name)
    if path is None:
        raise ValueError(
            "Unknown target %r. Suggestions: %s"
            % (name, ", ".join(_suggest(_target_root(services), name)) or "(none)")
        )
    shapekey_name = target_service.filename_to_shapekey_name(path)
    key = _find_shapekey(human, shapekey_name)
    if key is not None:
        key.value = float(value)
        created = False
    elif float(value) != 0.0:
        target_service.load_target(human, path, weight=float(value), name=shapekey_name)
        created = True
    else:
        created = False
    bpy.context.view_layer.update()
    return {
        "target": name,
        "resolved_path": path,
        "shapekey": shapekey_name,
        "value": float(value),
        "created": created,
    }


def _dominant_race(human, services, target_service):
    macro = target_service.get_macro_info_dict_from_basemesh(human)
    race = macro.get("race", {})
    if not race:
        return None
    return max(race.items(), key=lambda item: item[1])[0]


def _expression_path(services, human, name):
    target_service = services["TargetService"]
    target_root = _target_root(services)
    race = _dominant_race(human, services, target_service)
    if race:
        for extension in (".target.gz", ".target"):
            candidate = os.path.join(
                target_root, "expression", "units", race, name + extension
            )
            if os.path.isfile(candidate):
                return candidate
    path = target_service.target_full_path(name)
    if path and "/expression/" in path.replace("\\", "/"):
        return path
    return None


def _set_expression(human, services, name, value):
    target_service = services["TargetService"]
    path = _expression_path(services, human, name)
    if path is None:
        raise ValueError(
            "Unknown expression target %r. Run op=list with region='expression'."
            % name
        )
    shapekey_name = target_service.filename_to_shapekey_name(path)
    key = _find_shapekey(human, shapekey_name)
    if key is not None:
        key.value = float(value)
        created = False
    elif float(value) != 0.0:
        target_service.load_target(human, path, weight=float(value), name=shapekey_name)
        created = True
    else:
        created = False
    bpy.context.view_layer.update()
    return {
        "expression": name,
        "resolved_path": path,
        "shapekey": shapekey_name,
        "value": float(value),
        "created": created,
    }


def _delta(before, after):
    return {
        "height": round(after["height"] - before["height"], 5),
        "dimensions": [
            round(after["dimensions"][index] - before["dimensions"][index], 5)
            for index in range(3)
        ],
        "shapekeys": after["shapekeys"] - before["shapekeys"],
    }


def run(payload=None, op=None, object=None, region=None, limit=None, macro=None,
        target=None, value=None, set=None, name=None, **_):
    try:
        payload = mc.merge_payload(
            payload,
            op=op,
            object=object,
            region=region,
            limit=limit,
            target=target,
            value=value,
            name=name,
        )
        if macro is not None:
            payload["macro"] = mc.json_value(macro, "macro")
        if set is not None:
            payload["set"] = mc.json_value(set, "set")
        op = payload.get("op", "get")
        services = mc.get_services()
        target_service = services["TargetService"]
        human_props = services["HumanObjectProperties"]

        if op == "list":
            return _list_targets(
                services, payload.get("region", "nose"), int(payload.get("limit", 200))
            )

        human = mc.get_human(payload)

        if op == "get":
            return {"ok": True, "stats": mc.object_stats(human)}

        if op == "set":
            before = mc.object_stats(human)
            current = target_service.get_macro_info_dict_from_basemesh(human)
            macro = mc.merge_macro_info(current, payload.get("macro"))
            for key, value in macro.items():
                if key == "race":
                    for race_key, race_value in value.items():
                        human_props.set_value(race_key, race_value, entity_reference=human)
                else:
                    human_props.set_value(key, value, entity_reference=human)
            target_service.reapply_macro_details(human)
            bpy.context.view_layer.update()
            after = mc.object_stats(human)
            return {
                "ok": True,
                "object": human.name,
                "macro": target_service.get_macro_info_dict_from_basemesh(human),
                "before": before,
                "after": after,
                "delta": _delta(before, after),
            }

        if op in {"target", "set_target"}:
            before = mc.object_stats(human)
            change = _set_target(
                human, services, payload["target"], payload.get("value", 1.0)
            )
            after = mc.object_stats(human)
            return {
                "ok": True,
                "object": human.name,
                "change": change,
                "before": before,
                "after": after,
                "delta": _delta(before, after),
            }

        if op == "expression":
            before = mc.object_stats(human)
            values = payload.get("set") or {}
            if payload.get("name") is not None:
                values = {payload["name"]: payload.get("value", 1.0)}
            if not isinstance(values, dict) or not values:
                raise ValueError("expression op needs a non-empty 'set' dict")
            changes = [
                _set_expression(human, services, name, value)
                for name, value in values.items()
            ]
            after = mc.object_stats(human)
            return {
                "ok": True,
                "object": human.name,
                "changes": changes,
                "before": before,
                "after": after,
                "delta": _delta(before, after),
            }

        raise ValueError(
            "Unknown op %r. Use list, get, set, target or expression." % op
        )
    except Exception as exc:
        return mc.error_result(exc)


if __name__ == "__main__":
    parser = bx.parser(__doc__)
    parser.add_argument("--payload", default=None, help="JSON payload object")
    parser.add_argument("--op", default=None,
                        choices=["list", "get", "set", "target", "expression"], help="operation")
    parser.add_argument("--object", default=None, help="MPFB human object name")
    parser.add_argument("--region", default=None, help="target data region for list")
    parser.add_argument("--limit", type=int, default=None, help="maximum listed targets")
    parser.add_argument("--macro", default=None, help="macro slider JSON object")
    parser.add_argument("--target", default=None, help="detail target name")
    parser.add_argument("--value", type=float, default=None, help="target or expression value")
    parser.add_argument("--set", default=None, help="expression target JSON object")
    parser.add_argument("--name", default=None, help="single expression target name")
    parser.add_argument("--save", default=None, help="save .blend after a successful run")
    bx.cli(run, parser)
