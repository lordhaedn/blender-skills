"""Extract a measurable reference spec from a reference view image.

Payload::

    {
      "reference": "/abs/path/to/reference.png",
      "view": "front",
      "crop": [0.0, 0.0, 1.0, 1.0],
      "parts": {"hat_brim": [0.25, 0.05, 0.75, 0.25]},
      "palette_regions": {"coat": [0.3, 0.35, 0.7, 0.65]},
      "size": 32,
      "colors": 4,
      "bg_tolerance": 0.02,
      "segment": "auto",
      "out": "/abs/path/reference_spec.json",
      "mask_out": "/abs/path/front_mask.png"
    }

All normalized coordinates use ``[0, 1]`` with the origin at the top-left,
x increasing right and y increasing down. ``crop`` is normalized in the source
image; ``parts`` and ``palette_regions`` boxes are normalized within the cropped
view frame. The subject is segmented with the shared robust background or alpha
mask code, and the spec, measurements, width profile and palette are written
atomically. An existing version 1 spec at ``out`` keeps its other views and any
edited acceptance thresholds.

Usage:
  run_in_blender.py --tool reference_probe -- --reference /abs/ref.png --view front --out /abs/spec/reference_spec.json --parts '{"hat_brim": [0.25, 0.05, 0.75, 0.25]}'
  Blender Lab MCP: import reference_probe; result = reference_probe.run({"reference": ref, "out": spec})
"""

import json
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__)) if "__file__" in globals() else os.getcwd()
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import _bpyx as bx  # noqa: E402
import _reference_common as rc  # noqa: E402
import numpy as np  # noqa: E402

DEFAULT_ACCEPTANCE = {
    "min_iou": 0.85,
    "max_aspect_delta": 0.08,
    "max_profile_error": 0.06,
    "max_palette_delta": 0.12,
    "min_resolution": 1024,
}

COORDINATE_SYSTEM = {
    "origin": "top-left",
    "x": "right",
    "y": "down",
    "range": [0, 1],
    "blender_conversion": "flip y: blender_row = height - 1 - top_left_row",
}


def _box_map(value, name):
    if value is None:
        return {}
    parsed = rc.json_value(value, name)
    if parsed is None:
        return {}
    if not isinstance(parsed, dict):
        raise ValueError("%s must be an object mapping names to boxes" % name)
    result = {}
    for key, box in parsed.items():
        if not isinstance(key, str) or not key.strip():
            raise ValueError("%s names must be non-empty strings" % name)
        result[key] = rc.validate_normalized_box(box, "%s.%s" % (name, key))
    return result


def _existing_spec(path):
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as stream:
            data = json.load(stream)
    except Exception as exc:
        raise ValueError("Existing spec %s is not valid JSON: %s" % (path, exc)) from exc
    if not isinstance(data, dict) or data.get("version") != 1:
        raise ValueError("Existing spec %s must be a version 1 JSON object" % path)
    if not isinstance(data.get("views", {}), dict):
        raise ValueError("Existing spec %s has invalid views" % path)
    return data


def _measure_part(box, mask, width, height, subject_bbox):
    px0, py0, px1, py1 = rc.normalized_box_to_pixels(box, width, height)
    part_width = box[2] - box[0]
    part_height = box[3] - box[1]
    result = {
        "box": box,
        "pixel_box": [px0, py0, px1, py1],
        "width": round(part_width, 6),
        "height": round(part_height, 6),
        "aspect": round(part_width / part_height, 6),
        "relative_width": None,
        "relative_height": None,
        "relative_area": None,
        "center": [round((box[0] + box[2]) * 0.5, 6), round((box[1] + box[3]) * 0.5, 6)],
        "relative_center": None,
        "coverage": round(float(mask[py0:py1, px0:px1].mean()), 5) if py1 > py0 and px1 > px0 else 0.0,
    }
    if subject_bbox is not None:
        sx0, sy0, sx1, sy1 = subject_bbox
        subject_width = sx1 - sx0
        subject_height = sy1 - sy0
        if subject_width > 0 and subject_height > 0:
            result["relative_width"] = round(part_width / subject_width, 6)
            result["relative_height"] = round(part_height / subject_height, 6)
            result["relative_area"] = round(
                (part_width * part_height) / (subject_width * subject_height), 6
            )
            result["relative_center"] = [
                round((result["center"][0] - sx0) / subject_width, 6),
                round((result["center"][1] - sy0) / subject_height, 6),
            ]
    return result


def run(payload=None, reference=None, view=None, crop=None, parts=None,
        palette_regions=None, size=None, colors=None, bg_tolerance=None,
        segment=None, out=None, mask_out=None, **_):
    try:
        payload = rc.merge_payload(
            payload,
            reference=reference,
            view=view,
            crop=crop,
            size=size,
            colors=colors,
            bg_tolerance=bg_tolerance,
            segment=segment,
            out=out,
            mask_out=mask_out,
        )
        if parts is not None:
            payload["parts"] = parts
        if palette_regions is not None:
            payload["palette_regions"] = palette_regions
        if crop is not None:
            payload["crop"] = rc.json_value(crop, "crop") if isinstance(crop, str) else crop

        reference_value = payload.get("reference")
        if not reference_value:
            raise ValueError("'reference' image path is required")
        reference_path = os.path.expanduser(str(reference_value))
        if not os.path.isabs(reference_path):
            raise ValueError("reference must be an absolute image path")
        reference_path = os.path.abspath(reference_path)
        if not os.path.isfile(reference_path):
            raise ValueError("Image not found: %s" % reference_path)

        out_value = payload.get("out")
        if not out_value:
            raise ValueError("'out' spec path is required")
        spec_path = rc.resolve_path(str(out_value))
        if os.path.isdir(spec_path):
            raise ValueError("out must name a JSON file, not a directory")
        out_dir = rc.ensure_dir(os.path.dirname(spec_path) or ".")

        view_name = "front" if payload.get("view") is None else str(payload.get("view")).strip()
        if not view_name:
            raise ValueError("view must be a non-empty name")
        size_value = int(payload.get("size", 32))
        if size_value < 2:
            raise ValueError("size must be at least 2 profile samples")
        colors_value = int(payload.get("colors", 4))
        if colors_value < 1:
            raise ValueError("colors must be a positive integer")
        bg_tolerance_value = float(payload.get("bg_tolerance", 0.02))
        if not 0.0 <= bg_tolerance_value <= 1.0:
            raise ValueError("bg_tolerance must be between 0 and 1")
        segment_mode = payload.get("segment", "auto")
        if segment_mode not in {"auto", "alpha", "background"}:
            raise ValueError("segment must be auto, alpha or background")

        crop_box = [0.0, 0.0, 1.0, 1.0]
        if payload.get("crop") is not None:
            crop_box = rc.validate_normalized_box(payload["crop"], "crop")
        parts_input = _box_map(payload.get("parts"), "parts")
        palette_input = _box_map(payload.get("palette_regions"), "palette_regions")

        pixels, source_size = rc.load_rgba_top(reference_path)
        source_height, source_width = pixels.shape[:2]
        px0, py0, px1, py1 = rc.normalized_box_to_pixels(crop_box, source_width, source_height)
        cropped = pixels[py0:py1, px0:px1, :].copy()
        frame_height, frame_width = cropped.shape[:2]
        if frame_height == 0 or frame_width == 0:
            raise ValueError("crop selects an empty image region")

        mask, extraction = rc.mask_from_pixels(cropped, segment_mode, bg_tolerance_value)
        mask_file = None
        if payload.get("mask_out") is not None:
            mask_file = rc.contained_path(out_dir, payload.get("mask_out"), "mask_out")
        else:
            mask_file = rc.safe_output_path(out_dir, view_name, "mask")
        os.makedirs(os.path.dirname(mask_file) or ".", exist_ok=True)

        pixel_bbox = rc.mask_bbox(mask)
        if pixel_bbox is None:
            normalized_bbox = None
            aspect = None
        else:
            bx0, by0, bx1, by1 = pixel_bbox
            normalized_bbox = [
                round(bx0 / float(frame_width), 6),
                round(by0 / float(frame_height), 6),
                round((bx1 + 1) / float(frame_width), 6),
                round((by1 + 1) / float(frame_height), 6),
            ]
            aspect = round((bx1 - bx0 + 1) / float(by1 - by0 + 1), 6)
        profile = rc.width_profile(mask, size_value)
        coverage = round(float(mask.mean()), 5)

        parts_result = {
            name: _measure_part(box, mask, frame_width, frame_height, normalized_bbox)
            for name, box in parts_input.items()
        }
        palette_result = {}
        for name, box in palette_input.items():
            sampled = rc.sample_box_palette(
                cropped, box, colors_value, mask=mask, name="palette_regions.%s" % name
            )
            palette_result[name] = sampled

        mask_visual = np.zeros((frame_height, frame_width, 4), dtype=np.float32)
        mask_visual[:, :, :3] = np.where(mask[:, :, None], np.clip(cropped[:, :, :3], 0.0, 1.0), 0.0)
        mask_visual[:, :, 3] = mask.astype(np.float32)
        rc.save_rgba_top(mask_file, mask_visual)

        warnings = []
        if coverage == 0.0:
            warnings.append("subject mask is empty")
        elif coverage < 0.02:
            warnings.append(
                "subject mask covers only %.2f%% of the frame; segmentation may have failed"
                % (coverage * 100.0)
            )
        elif coverage > 0.95:
            warnings.append(
                "subject mask covers %.2f%% of the frame; background extraction likely failed"
                % (coverage * 100.0)
            )
        if extraction.get("source") == "background":
            warnings.append(
                "Reference was segmented by background color; change the background or "
                "pass a mask if extraction looks wrong"
            )
        for name, entry in parts_result.items():
            if entry["relative_width"] is None:
                warnings.append("part %r has no subject bbox for relative measurements" % name)
        for name, entry in palette_result.items():
            if not entry["dominant"]:
                warnings.append("palette region %r has no opaque pixels" % name)

        view_data = {
            "reference": reference_path,
            "crop": [round(value, 6) for value in crop_box],
            "mask": mask_file,
            "frame_size": [frame_width, frame_height],
            "source_size": [int(source_width), int(source_height)],
            "aspect": aspect,
            "bbox": normalized_bbox,
            "coverage": coverage,
            "width_profile": profile,
            "profile_samples": size_value,
            "parts": parts_result,
            "palette": palette_result,
            "extraction": extraction,
        }

        existing = _existing_spec(spec_path)
        acceptance = dict(DEFAULT_ACCEPTANCE)
        views = {}
        if existing is not None:
            views.update(existing.get("views") or {})
            if isinstance(existing.get("acceptance"), dict):
                acceptance.update(existing["acceptance"])
        views[view_name] = view_data
        spec = {
            "version": 1,
            "coordinate_system": COORDINATE_SYSTEM,
            "views": views,
            "acceptance": acceptance,
        }
        rc.atomic_write_json(spec_path, spec)

        return {
            "ok": True,
            "view": view_name,
            "spec_path": spec_path,
            "mask_path": mask_file,
            "reference": reference_path,
            "crop": view_data["crop"],
            "frame_size": view_data["frame_size"],
            "source_size": view_data["source_size"],
            "aspect": aspect,
            "bbox": normalized_bbox,
            "coverage": coverage,
            "width_profile": profile,
            "parts": parts_result,
            "palette": palette_result,
            "extraction": extraction,
            "acceptance": acceptance,
            "warnings": warnings,
        }
    except Exception as exc:
        return rc.error_result(exc)


if __name__ == "__main__":
    parser = bx.parser(__doc__)
    parser.add_argument("--payload", default=None, help="JSON payload object")
    parser.add_argument("--reference", default=None, help="absolute reference image path")
    parser.add_argument("--view", default=None, help="view name such as front or left")
    parser.add_argument("--crop", nargs=4, type=float, default=None,
                        metavar=("X0", "Y0", "X1", "Y1"),
                        help="normalized top-left crop box in the source image")
    parser.add_argument("--parts", default=None, help="JSON object of part name to normalized box")
    parser.add_argument("--palette-regions", dest="palette_regions", default=None,
                        help="JSON object of region name to normalized box")
    parser.add_argument("--size", type=int, default=None, help="width profile sample count")
    parser.add_argument("--colors", type=int, default=None, help="dominant colors per region")
    parser.add_argument("--bg-tolerance", type=float, default=None,
                        help="per-step color tolerance for border flood segmentation")
    parser.add_argument("--segment", default=None, choices=["auto", "alpha", "background"],
                        help="reference mask extraction mode")
    parser.add_argument("--out", default=None, help="spec JSON output path")
    parser.add_argument("--mask-out", default=None, help="mask crop PNG path inside the out directory")
    bx.cli(run, parser)
