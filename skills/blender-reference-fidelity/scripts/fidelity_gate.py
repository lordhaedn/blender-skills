"""Completion gate for reference-driven assets and checkpoints.

Payload::

    {
      "spec": "/abs/path/reference_spec.json",
      "manifest": "/abs/path/evidence_manifest.json",
      "blend": "/abs/path/pre_final.blend",
      "comparisons": ["/abs/compare/front_v1_compare.json"],
      "required_views": ["front"],
      "required_parts": ["hat_brim"],
      "qa": {"pass": true},
      "export": {"pass": true, "names": ["Body", "Hat"]},
      "require_qa": true,
      "require_export": false,
      "require_saved_blend": true
    }

The gate prevents "all objects exist" from being declared finished. Every
required part needs a manifest entry with a reference view and normalized box,
existing evidence files, ``reviewed: true`` and a non-empty note. Every required
view needs a fresh comparison passing the spec thresholds. Evidence and
comparison files must be newer than the saved blend checkpoint. ``reviewed`` is a
recorded human/agent visual-review attestation, not an automated aesthetic
judgment; the gate checks evidence and metrics, not beauty.

Gate failures are normal ``ok: true, pass: false`` results so ``--require-pass``
exits 3.

Usage:
  run_in_blender.py --tool fidelity_gate --require-pass -- --spec /abs/spec.json --manifest /abs/manifest.json --blend /abs/pre_final.blend --comparisons /abs/compare/front_v1_compare.json --qa /abs/qa.json
  Blender Lab MCP: import fidelity_gate; result = fidelity_gate.run({"spec": spec, "manifest": manifest, "blend": blend, "comparisons": [compare], "qa": qa})
"""

import json
import math
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__)) if "__file__" in globals() else os.getcwd()
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import _bpyx as bx  # noqa: E402
import _reference_common as rc  # noqa: E402

DEFAULT_ACCEPTANCE = {
    "min_iou": 0.85,
    "max_aspect_delta": 0.08,
    "max_profile_error": 0.06,
    "max_palette_delta": 0.12,
    "min_resolution": 1024,
}


def _looks_like_json(text):
    stripped = text.strip()
    return stripped.startswith("{") or stripped.startswith("[")


def _load_json_value(value, name, base_dir=None):
    if isinstance(value, (dict, list)):
        return value, None
    if isinstance(value, str):
        if _looks_like_json(value):
            return json.loads(value), None
        path = rc.resolve_path(value, base=base_dir)
        if not os.path.isfile(path):
            raise ValueError("%s file not found: %s" % (name, path))
        with open(path, "r", encoding="utf-8") as stream:
            return json.load(stream), path
    raise ValueError("%s must be a JSON object, list or file path" % name)


def _resolve_related(path_value, base_dir):
    if not isinstance(path_value, str) or not path_value.strip():
        return None
    expanded = os.path.expanduser(path_value)
    if os.path.isabs(expanded):
        return os.path.abspath(expanded)
    return os.path.abspath(os.path.join(base_dir or os.getcwd(), expanded))


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _extract_comparisons(value):
    entries = []
    if value is None:
        return entries
    if not isinstance(value, (list, tuple)):
        value = [value]
    for item in value:
        if isinstance(item, str):
            try:
                loaded, path = _load_json_value(item, "comparison")
            except Exception as exc:
                entries.append({"__error__": str(exc)})
                continue
            if isinstance(loaded, dict):
                loaded = dict(loaded)
                loaded.setdefault("__source_path__", path)
                entries.append(loaded)
            else:
                entries.append({"__error__": "comparison file %s is not a JSON object" % path})
        elif isinstance(item, dict):
            data = dict(item)
            if isinstance(data.get("compare_results"), dict) and not data.get("view"):
                for view_name, comparison in data["compare_results"].items():
                    if isinstance(comparison, dict):
                        sub = dict(comparison)
                        sub.setdefault("view", view_name)
                        entries.append(sub)
            elif isinstance(data.get("views"), dict) and not data.get("view") and not data.get("compare_results"):
                for view_name, view_info in data["views"].items():
                    if isinstance(view_info, dict):
                        metrics = view_info.get("metrics") or {}
                        sub = dict(metrics)
                        sub["view"] = view_name
                        sub["warnings"] = view_info.get("warnings") or []
                        paths = view_info.get("paths") or {}
                        if isinstance(paths, dict):
                            sub["paths"] = paths
                        if isinstance(paths, dict) and paths.get("compare_json"):
                            sub["__source_path__"] = paths["compare_json"]
                        entries.append(sub)
            else:
                entries.append(data)
        else:
            entries.append({"__error__": "comparison entry must be a path or object"})
    return entries


def _comparison_metric(comparison, name):
    for container in (comparison, comparison.get("metrics")):
        if isinstance(container, dict) and container.get(name) is not None:
            return container[name]
    return None


def _comparison_resolution(comparison, key):
    metric_key = "%s_resolution" % key
    value = _comparison_metric(comparison, metric_key)
    if isinstance(value, (list, tuple)) and len(value) == 2:
        return [int(value[0]), int(value[1])]
    block = comparison.get(key)
    if isinstance(block, dict):
        stats = block.get("stats")
        if isinstance(stats, dict):
            size = stats.get("size")
            if isinstance(size, (list, tuple)) and len(size) == 2:
                return [int(size[0]), int(size[1])]
    return None


def _comparison_timestamp(comparison, base_dir):
    source = comparison.get("__source_path__")
    if source:
        path = _resolve_related(source, base_dir)
        if path and os.path.isfile(path):
            return os.path.getmtime(path), path
    paths = comparison.get("paths")
    if isinstance(paths, dict):
        for key in ("compare_json", "diff", "silhouette"):
            value = paths.get(key)
            if value:
                path = _resolve_related(value, base_dir)
                if path and os.path.isfile(path):
                    return os.path.getmtime(path), path
    generated = comparison.get("generated_at")
    if _is_number(generated):
        return float(generated), None
    return None, None


def _validate_acceptance(spec):
    raw = spec.get("acceptance") if isinstance(spec, dict) else None
    acceptance = dict(DEFAULT_ACCEPTANCE)
    if isinstance(raw, dict):
        acceptance.update(raw)
    errors = []
    for key in ("min_iou", "max_aspect_delta", "max_profile_error"):
        if not _is_number(acceptance.get(key)):
            errors.append("spec acceptance.%s must be a number" % key)
    palette_limit = acceptance.get("max_palette_delta")
    if palette_limit is not None and not _is_number(palette_limit):
        errors.append("spec acceptance.max_palette_delta must be a number or null")
    resolution = acceptance.get("min_resolution")
    resolution_ok = (
        isinstance(resolution, (int, float))
        and not isinstance(resolution, bool)
        and math.isfinite(float(resolution))
        and float(resolution) > 0
    )
    if not resolution_ok:
        errors.append("spec acceptance.min_resolution must be a positive number")
    return acceptance, errors


def run(payload=None, spec=None, manifest=None, blend=None, comparisons=None,
        required_views=None, required_parts=None, qa=None, export=None,
        require_qa=None, require_export=None, require_saved_blend=None, **_):
    try:
        payload = rc.merge_payload(
            payload,
            spec=spec,
            manifest=manifest,
            blend=blend,
            comparisons=comparisons,
            required_views=required_views,
            required_parts=required_parts,
            qa=qa,
            export=export,
            require_qa=require_qa,
            require_export=require_export,
            require_saved_blend=require_saved_blend,
        )
        if isinstance(payload.get("required_views"), str):
            payload["required_views"] = (
                rc.json_value(payload["required_views"], "required_views")
                if payload["required_views"].strip().startswith("[")
                else [payload["required_views"]]
            )
        if isinstance(payload.get("required_parts"), str):
            payload["required_parts"] = (
                rc.json_value(payload["required_parts"], "required_parts")
                if payload["required_parts"].strip().startswith("[")
                else [payload["required_parts"]]
            )
        require_qa_flag = True if payload.get("require_qa") is None else bool(payload.get("require_qa"))
        require_export_flag = bool(payload.get("require_export", False))
        require_blend_flag = (
            True if payload.get("require_saved_blend") is None else bool(payload.get("require_saved_blend"))
        )

        errors = []
        warnings = [
            "fidelity_gate checks recorded evidence, metrics and visual-review attestations, "
            "not aesthetics; inspect the full-resolution paired images yourself."
        ]
        checks = {}
        metrics = {}

        spec_value = payload.get("spec")
        spec_data = {}
        if not spec_value:
            errors.append("spec path is required")
        else:
            try:
                loaded, spec_path = _load_json_value(spec_value, "spec")
                if not isinstance(loaded, dict) or not isinstance(loaded.get("views"), dict):
                    errors.append("spec must be a JSON object with a views mapping")
                else:
                    spec_data = loaded
            except Exception as exc:
                errors.append("could not load spec: %s" % exc)
        raw_views = spec_data.get("views")
        spec_views: dict = raw_views if isinstance(raw_views, dict) else {}
        acceptance, acceptance_errors = _validate_acceptance(spec_data)
        errors.extend(acceptance_errors)
        checks["acceptance"] = {"thresholds": acceptance, "ok": not acceptance_errors}

        blend_path = None
        blend_mtime = None
        blend_value = payload.get("blend")
        if blend_value:
            blend_path = rc.resolve_path(str(blend_value))
            if not os.path.isfile(blend_path):
                errors.append("Saved blend checkpoint not found: %s" % blend_path)
                blend_path = None
            else:
                blend_mtime = os.path.getmtime(blend_path)
        elif require_blend_flag:
            errors.append(
                "No saved blend checkpoint supplied; save pre_final.blend or a runner "
                "checkpoint copy first, then render evidence and rerun the gate"
            )
        checks["blend"] = {
            "required": require_blend_flag,
            "path": blend_path,
            "mtime": blend_mtime,
            "ok": bool(blend_mtime is not None) if require_blend_flag else True,
        }

        manifest_base = os.getcwd()
        manifest_data = {"parts": {}, "export_names": []}
        manifest_value = payload.get("manifest")
        if manifest_value is None:
            errors.append("manifest is required (path or object with parts and export_names)")
            checks["manifest"] = {"ok": False, "path": None, "error": "manifest not supplied"}
        else:
            try:
                loaded, manifest_path = _load_json_value(manifest_value, "manifest")
                if not isinstance(loaded, dict):
                    errors.append("manifest must be a JSON object")
                    checks["manifest"] = {"ok": False, "path": manifest_path}
                else:
                    manifest_data = loaded
                    if manifest_path:
                        manifest_base = os.path.dirname(manifest_path)
                    checks["manifest"] = {"ok": True, "path": manifest_path}
                    if not isinstance(loaded.get("parts", {}), dict):
                        errors.append("manifest.parts must be an object")
                        checks["manifest"]["ok"] = False
                    if not isinstance(loaded.get("export_names", []), list):
                        errors.append("manifest.export_names must be a list")
                        checks["manifest"]["ok"] = False
            except Exception as exc:
                errors.append("could not load manifest: %s" % exc)
                checks["manifest"] = {"ok": False, "path": None, "error": str(exc)}
        raw_parts = manifest_data.get("parts")
        manifest_parts: dict = raw_parts if isinstance(raw_parts, dict) else {}
        raw_export_names = manifest_data.get("export_names")
        manifest_export_names: list = raw_export_names if isinstance(raw_export_names, list) else []

        spec_part_order = []
        for view_name, view_data in spec_views.items():
            if isinstance(view_data, dict) and isinstance(view_data.get("parts"), dict):
                for part_name in view_data["parts"]:
                    if part_name not in spec_part_order:
                        spec_part_order.append(part_name)
        if payload.get("required_parts") is not None:
            requested_parts = payload.get("required_parts")
            if not isinstance(requested_parts, (list, tuple)):
                raise ValueError("required_parts must be a list")
            part_names = list(dict.fromkeys(str(name) for name in requested_parts))
        elif spec_part_order:
            part_names = spec_part_order
        elif manifest_parts:
            part_names = list(manifest_parts.keys())
        else:
            part_names = []

        part_checks = {}
        for part_name in part_names:
            part_errors = []
            entry = manifest_parts.get(part_name)
            resolved_evidence = []
            if not isinstance(entry, dict):
                part_errors.append("part %r is missing from manifest.parts" % part_name)
            else:
                view_name = entry.get("view")
                if not isinstance(view_name, str) or not view_name.strip():
                    part_errors.append("part %r needs a reference 'view'" % part_name)
                elif spec_views and view_name not in spec_views:
                    part_errors.append(
                        "part %r references view %r which is not in the spec" % (part_name, view_name)
                    )
                box = entry.get("reference_box")
                try:
                    rc.validate_normalized_box(box, "parts.%s.reference_box" % part_name)
                except ValueError as exc:
                    part_errors.append("part %r: %s" % (part_name, exc))
                evidence = entry.get("evidence")
                if not isinstance(evidence, list) or not evidence:
                    part_errors.append("part %r needs a non-empty evidence file list" % part_name)
                else:
                    for evidence_value in evidence:
                        if not isinstance(evidence_value, str) or not evidence_value.strip():
                            part_errors.append("part %r has an invalid evidence path" % part_name)
                            continue
                        evidence_path = _resolve_related(evidence_value, manifest_base)
                        if not evidence_path or not os.path.isfile(evidence_path):
                            part_errors.append(
                                "part %r evidence file does not exist: %s" % (part_name, evidence_value)
                            )
                            continue
                        if os.path.getsize(evidence_path) == 0:
                            part_errors.append(
                                "part %r evidence file is empty: %s" % (part_name, evidence_path)
                            )
                            continue
                        if blend_mtime is not None and os.path.getmtime(evidence_path) < blend_mtime:
                            part_errors.append(
                                "part %r evidence is older than the saved blend: %s"
                                % (part_name, evidence_path)
                            )
                        resolved_evidence.append(evidence_path)
                if entry.get("reviewed") is not True:
                    part_errors.append(
                        "part %r must have reviewed: true from an actual visual inspection" % part_name
                    )
                note = entry.get("note")
                if not isinstance(note, str) or not note.strip():
                    part_errors.append("part %r needs a non-empty review note" % part_name)
            part_checks[part_name] = {
                "ok": not part_errors,
                "view": entry.get("view") if isinstance(entry, dict) else None,
                "evidence": resolved_evidence,
                "errors": part_errors,
            }
            errors.extend("part %s: %s" % (part_name, message) for message in part_errors)
        checks["parts"] = {"required": part_names, "results": part_checks, "ok": all(
            item["ok"] for item in part_checks.values()
        )}

        if payload.get("required_views") is not None:
            requested_views = payload.get("required_views")
            if not isinstance(requested_views, (list, tuple)):
                raise ValueError("required_views must be a list")
            view_names = list(dict.fromkeys(str(name) for name in requested_views))
        else:
            view_names = list(spec_views.keys())

        comparison_entries = _extract_comparisons(payload.get("comparisons"))
        by_view = {}
        for entry in comparison_entries:
            if "__error__" in entry:
                errors.append("comparison input error: %s" % entry["__error__"])
                continue
            view_name = entry.get("view")
            if not isinstance(view_name, str) or not view_name.strip():
                errors.append("comparison entry has no 'view'; pass per-view comparison JSON paths")
                continue
            by_view.setdefault(view_name, []).append(entry)

        view_checks = {}
        for view_name in view_names:
            view_errors = []
            candidates = by_view.get(view_name, [])
            if not candidates:
                view_errors.append("No comparison result provided for view %r" % view_name)
                view_checks[view_name] = {"ok": False, "errors": view_errors}
                errors.extend("view %s: %s" % (view_name, message) for message in view_errors)
                continue
            timed = []
            for candidate in candidates:
                timestamp, source = _comparison_timestamp(candidate, os.getcwd())
                timed.append((timestamp if timestamp is not None else -1.0, candidate, timestamp, source))
            timed.sort(key=lambda item: item[0], reverse=True)
            if len(timed) > 1:
                warnings.append(
                    "multiple comparison results supplied for view %r; using the newest" % view_name
                )
            _, comparison, timestamp, timestamp_source = timed[0]
            if comparison.get("ok") is False:
                view_errors.append("comparison result has ok=false")
            if blend_mtime is not None:
                if timestamp is None:
                    view_errors.append(
                        "comparison result for view %r has no timestamp or compare JSON path; "
                        "pass the per-view comparison JSON so freshness can be verified" % view_name
                    )
                elif timestamp < blend_mtime:
                    view_errors.append(
                        "comparison result for view %r is older than the saved blend"
                        % view_name
                    )
            iou = _comparison_metric(comparison, "iou")
            aspect_delta = _comparison_metric(comparison, "aspect_delta")
            profile_error = _comparison_metric(comparison, "profile_max_error")
            palette_delta = _comparison_metric(comparison, "palette_delta")
            reference_resolution = _comparison_resolution(comparison, "reference")
            render_resolution = _comparison_resolution(comparison, "render")
            min_resolution = acceptance.get("min_resolution")
            if not _is_number(iou):
                view_errors.append("comparison is missing a numeric iou")
            elif iou < float(acceptance["min_iou"]):
                view_errors.append(
                    "iou %.4f is below min_iou %.4f" % (iou, float(acceptance["min_iou"]))
                )
            if not _is_number(aspect_delta):
                view_errors.append("comparison is missing a numeric aspect_delta")
            elif aspect_delta > float(acceptance["max_aspect_delta"]):
                view_errors.append(
                    "aspect_delta %.4f is above max_aspect_delta %.4f"
                    % (aspect_delta, float(acceptance["max_aspect_delta"]))
                )
            if not _is_number(profile_error):
                view_errors.append("comparison is missing a numeric profile_max_error")
            elif profile_error > float(acceptance["max_profile_error"]):
                view_errors.append(
                    "profile_max_error %.4f is above max_profile_error %.4f"
                    % (profile_error, float(acceptance["max_profile_error"]))
                )
            palette_limit = acceptance.get("max_palette_delta")
            if palette_limit is not None:
                if palette_delta is None:
                    view_errors.append(
                        "comparison is missing palette_delta required by max_palette_delta %.4f; "
                        "provide palette regions/sample_palette comparison or set "
                        "max_palette_delta to null" % float(palette_limit)
                    )
                elif not _is_number(palette_delta):
                    view_errors.append("comparison palette_delta is not numeric")
                elif palette_delta > float(palette_limit):
                    view_errors.append(
                        "palette_delta %.4f is above max_palette_delta %.4f"
                        % (palette_delta, float(palette_limit))
                    )
            if reference_resolution is None or render_resolution is None:
                view_errors.append(
                    "comparison is missing reference/render resolution evidence for min_resolution"
                )
            elif _is_number(min_resolution):
                for label, resolution in (
                    ("reference", reference_resolution),
                    ("render", render_resolution),
                ):
                    if max(resolution) < float(min_resolution):
                        view_errors.append(
                            "%s resolution %dx%d is below min_resolution %g"
                            % (label, resolution[0], resolution[1], float(min_resolution))
                        )
            metrics[view_name] = {
                "iou": iou,
                "aspect_delta": aspect_delta,
                "profile_max_error": profile_error,
                "palette_delta": palette_delta,
                "reference_resolution": reference_resolution,
                "render_resolution": render_resolution,
            }
            view_checks[view_name] = {
                "ok": not view_errors,
                "errors": view_errors,
                "timestamp": timestamp,
                "timestamp_source": timestamp_source,
                "warnings": comparison.get("warnings") or [],
            }
            for message in comparison.get("warnings") or []:
                warnings.append("view %s: %s" % (view_name, message))
            errors.extend("view %s: %s" % (view_name, message) for message in view_errors)
        checks["views"] = {"required": view_names, "results": view_checks, "ok": all(
            item["ok"] for item in view_checks.values()
        )}

        qa_checks = {"required": require_qa_flag, "ok": True}
        if require_qa_flag:
            qa_value = payload.get("qa")
            if qa_value is None:
                qa_checks["ok"] = False
                errors.append("QA result is required; run qa_check and pass its JSON")
            else:
                try:
                    qa_data, qa_path = _load_json_value(qa_value, "qa")
                    if not isinstance(qa_data, dict):
                        raise ValueError("qa result must be a JSON object")
                    qa_pass = qa_data.get("pass") is True and qa_data.get("ok", True) is not False
                    qa_checks.update({"path": qa_path, "pass": qa_data.get("pass")})
                    if not qa_pass:
                        qa_checks["ok"] = False
                        errors.append(
                            "qa_check did not pass (pass=%r); resolve its errors first"
                            % qa_data.get("pass")
                        )
                except Exception as exc:
                    qa_checks["ok"] = False
                    errors.append("could not load QA result: %s" % exc)
        checks["qa"] = qa_checks

        export_checks = {"required": require_export_flag, "ok": True}
        if require_export_flag:
            export_value = payload.get("export")
            if export_value is None:
                export_checks["ok"] = False
                errors.append(
                    "export check result is required; run check_export --names ... and pass its JSON"
                )
            else:
                try:
                    export_data, export_path = _load_json_value(export_value, "export")
                    if not isinstance(export_data, dict):
                        raise ValueError("export result must be a JSON object")
                    export_pass = export_data.get("pass") is True and export_data.get("ok", True) is not False
                    export_checks.update({"path": export_path, "pass": export_data.get("pass")})
                    if not export_pass:
                        export_checks["ok"] = False
                        errors.append(
                            "export check did not pass (pass=%r)" % export_data.get("pass")
                        )
                    expected_names = [str(name) for name in manifest_export_names]
                    if expected_names:
                        recorded = None
                        for key in ("names", "checked_names", "required_names", "export_names"):
                            if isinstance(export_data.get(key), list):
                                recorded = [str(name) for name in export_data[key]]
                                break
                        if recorded is None:
                            export_checks["ok"] = False
                            errors.append(
                                "export check result has no --names evidence; rerun check_export "
                                "with --names %s and pass its result" % " ".join(expected_names)
                            )
                        else:
                            missing = sorted(set(expected_names) - set(recorded))
                            export_checks["required_names"] = expected_names
                            export_checks["recorded_names"] = recorded
                            if missing:
                                export_checks["ok"] = False
                                errors.append(
                                    "export check --names evidence is missing: %s" % ", ".join(missing)
                                )
                except Exception as exc:
                    export_checks["ok"] = False
                    errors.append("could not load export result: %s" % exc)
        checks["export"] = export_checks

        passed = not errors
        if passed:
            next_message = (
                "Gate passed. Proceed with export/check_export using manifest export_names and "
                "report the inspected evidence, metrics and attestations."
            )
        else:
            next_message = (
                "Gate failed. Resolve every error (checkpoint, fresh comparisons, manifest "
                "evidence/reviewed notes, QA or export names) and rerun fidelity_gate."
            )
        return {
            "ok": True,
            "pass": passed,
            "errors": errors,
            "warnings": warnings,
            "checks": checks,
            "metrics": metrics,
            "next": next_message,
        }
    except Exception as exc:
        return rc.error_result(exc)


if __name__ == "__main__":
    parser = bx.parser(__doc__)
    parser.add_argument("--payload", default=None, help="JSON payload object")
    parser.add_argument("--spec", default=None, help="reference spec JSON path")
    parser.add_argument("--manifest", default=None, help="manifest JSON path or object string")
    parser.add_argument("--blend", default=None, help="saved checkpoint .blend path")
    parser.add_argument("--comparisons", nargs="+", default=None,
                        help="comparison JSON paths or render_compare result objects")
    parser.add_argument("--required-views", dest="required_views", nargs="+", default=None,
                        help="required spec view names")
    parser.add_argument("--required-parts", dest="required_parts", nargs="+", default=None,
                        help="required manifest part names")
    parser.add_argument("--qa", default=None, help="qa_check result JSON path or object string")
    parser.add_argument("--export", default=None, help="check_export result JSON path or object string")
    parser.add_argument("--no-require-qa", dest="require_qa", action="store_false", default=None,
                        help="do not require a qa_check result")
    parser.add_argument("--require-export", dest="require_export", action="store_true", default=None,
                        help="require a passing check_export result with --names evidence")
    parser.add_argument("--no-require-saved-blend", dest="require_saved_blend",
                        action="store_false", default=None,
                        help="allow a gate without a saved blend checkpoint")
    bx.cli(run, parser)
