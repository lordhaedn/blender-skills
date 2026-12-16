"""Compare two silhouettes with bounding-box-normalized IoU and width profiles.

Payload::

    {
      "reference": "/path/to/photo_or_mask.png",
      "render": "/tmp/ref_compare/front_silhouette.png",
      "size": 256,
      "profile_samples": 32,
      "erode": 0,
      "bg_tolerance": 0.02,
      "segment": "auto",
      "save_diff": true
    }

Reference handling:
  * If the image has a meaningful alpha channel (renders, transparent PNGs),
    alpha > 0.5 is the mask.
  * Otherwise the subject is segmented against a robust quadratic fit to the
    frame-border background colors with a gradient-following flood fill, the
    largest connected component is kept, and enclosed holes are filled.
  * Inputs are stretched to their bounding boxes and resized to a common square,
    so translation and scale do not affect IoU. Aspect-ratio difference and
    height-sampled width profiles are reported separately.

All image work is numpy-only because Blender Python has no PIL or scipy.

Usage:
  run_in_blender.py --tool compare_silhouette -- --reference /abs/ref.png --render-image /tmp/compare/front_silhouette.png
  Blender Lab MCP: import compare_silhouette; result = compare_silhouette.run({"reference": ref, "render": out})
"""

import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__)) if "__file__" in globals() else os.getcwd()
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import _bpyx as bx  # noqa: E402
import _reference_common as rc  # noqa: E402


def run(payload=None, reference=None, render=None, size=None, erode=None,
        bg_tolerance=None, save_diff=None, diff_path=None, segment=None,
        render_segment=None, profile_samples=None, **_):
    try:
        payload = rc.merge_payload(
            payload,
            reference=reference,
            render=render,
            size=size,
            erode=erode,
            bg_tolerance=bg_tolerance,
            save_diff=save_diff,
            diff_path=diff_path,
            segment=segment,
            render_segment=render_segment,
            profile_samples=profile_samples,
        )
        reference_path = payload.get("reference")
        render_path = payload.get("render")
        if not reference_path or not render_path:
            raise ValueError("Both 'reference' and 'render' image paths are required")
        size = int(payload.get("size", 256))
        erode_value = int(payload.get("erode", 0))
        bg_tolerance_value = float(payload.get("bg_tolerance", 0.02))
        profile_samples_value = int(payload.get("profile_samples", 32))
        if size < 8:
            raise ValueError("size must be at least 8")
        if erode_value < 0:
            raise ValueError("erode must be zero or greater")
        if not 0.0 <= bg_tolerance_value <= 1.0:
            raise ValueError("bg_tolerance must be between 0 and 1")
        if profile_samples_value < 2:
            raise ValueError("profile_samples must be at least 2")

        reference_path = rc.resolve_path(reference_path)
        render_path = rc.resolve_path(render_path)
        reference_pixels, reference_size = rc.load_rgba(reference_path)
        render_pixels, render_size = rc.load_rgba(render_path)

        diff_path_value = payload.get("diff_path")
        if payload.get("save_diff", True):
            if diff_path_value:
                diff_path_value = os.path.abspath(os.path.expanduser(diff_path_value))
                rc.ensure_dir(os.path.dirname(diff_path_value) or ".")
            else:
                base = os.path.splitext(os.path.abspath(render_path))[0]
                diff_path_value = base + "_diff.png"
                rc.ensure_dir(os.path.dirname(diff_path_value) or ".")
        else:
            diff_path_value = None

        result = rc.compare_pixels(
            reference_pixels,
            reference_size,
            render_pixels,
            render_size,
            reference_mode=payload.get("segment", "auto"),
            render_mode=payload.get("render_segment", "auto"),
            bg_tolerance=bg_tolerance_value,
            erode=erode_value,
            size=size,
            profile_samples=profile_samples_value,
            save_diff=bool(payload.get("save_diff", True)),
            diff_path=diff_path_value,
        )
        result["reference"] = {
            "path": os.path.abspath(reference_path),
            "extraction": result["reference"]["extraction"],
            "stats": result["reference"]["stats"],
        }
        result["render"] = {
            "path": os.path.abspath(render_path),
            "extraction": result["render"]["extraction"],
            "stats": result["render"]["stats"],
        }
        return result
    except Exception as exc:
        return rc.error_result(exc)


if __name__ == "__main__":
    parser = bx.parser(__doc__)
    parser.add_argument("--payload", default=None, help="JSON payload object")
    parser.add_argument("--reference", default=None, help="reference photo or mask image")
    parser.add_argument("--render-image", dest="render", default=None, help="rendered silhouette image")
    parser.add_argument("--size", type=int, default=None, help="normalized comparison size")
    parser.add_argument("--profile-samples", type=int, default=None, help="height profile samples")
    parser.add_argument("--erode", type=int, default=None, help="erode both masks by N pixels")
    parser.add_argument("--bg-tolerance", type=float, default=None,
                        help="per-step color tolerance for border flood segmentation")
    parser.add_argument("--segment", default=None, choices=["auto", "alpha", "background"],
                        help="reference mask extraction mode")
    parser.add_argument("--render-segment", default=None, choices=["auto", "alpha", "background"],
                        help="render mask extraction mode")
    parser.add_argument("--no-save-diff", dest="save_diff", action="store_false", default=None,
                        help="do not write the diff image")
    parser.add_argument("--diff-path", default=None, help="explicit diff image path")
    parser.add_argument("--save", default=None, help="save .blend after a successful run")
    bx.cli(run, parser)
