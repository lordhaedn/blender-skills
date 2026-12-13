"""Compare two silhouettes with bounding-box-normalized IoU.

Payload::

    {
      "reference": "/path/to/photo_or_mask.png",
      "render": "/tmp/mpfb_verify/CAM_FRONT_silhouette.png",
      "size": 256,
      "erode": 0,
      "bg_tolerance": 0.02,
      "save_diff": true
    }

Reference handling:
  * If the image has a meaningful alpha channel (renders, transparent PNGs),
    alpha > 0.5 is the mask.
  * Otherwise the subject is segmented against a robust quadratic fit to the
    frame-border background colors, the largest connected component is kept,
    and enclosed holes are filled.
  * Inputs are stretched to their bounding boxes and resized to a common square,
    so translation and scale do not affect IoU. Aspect-ratio difference is
    reported separately.

All image work is numpy-only because Blender Python has no PIL or scipy.

Usage:
  run_in_blender.py --tool compare_silhouette -- --reference /abs/ref.png --render-image /tmp/verify/CAM_FRONT_silhouette.png
  Blender Lab MCP: import compare_silhouette; result = compare_silhouette.run({"reference": ref, "render": out})
"""

import os
import sys
from collections import deque

_HERE = os.path.dirname(os.path.abspath(__file__)) if "__file__" in globals() else os.getcwd()
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import _bpyx as bx  # noqa: E402
import _mpfb_common as mc  # noqa: E402
import bpy  # noqa: E402
import numpy as np  # noqa: E402


def _to_srgb(rgb):
    return np.where(
        rgb <= 0.0031308,
        rgb * 12.92,
        1.055 * np.power(np.clip(rgb, 0.0, None), 1.0 / 2.4) - 0.055,
    )


def _load_rgba(path):
    if not os.path.isfile(path):
        raise ValueError("Image not found: %s" % path)
    image = bpy.data.images.load(path, check_existing=False)
    try:
        width, height = image.size
        if width == 0 or height == 0:
            raise ValueError("Image has zero size: %s" % path)
        buffer = np.empty(width * height * 4, dtype=np.float32)
        image.pixels.foreach_get(buffer)
        return buffer.reshape(height, width, 4), [width, height]
    finally:
        bpy.data.images.remove(image)


def _resize_nearest(mask, out_height, out_width):
    in_height, in_width = mask.shape
    if in_height == out_height and in_width == out_width:
        return mask
    rows = (np.arange(out_height) * in_height / float(out_height)).astype(np.int32)
    cols = (np.arange(out_width) * in_width / float(out_width)).astype(np.int32)
    return mask[rows][:, cols]


def _downscale(mask, max_dim):
    height, width = mask.shape
    scale = float(max_dim) / float(max(height, width))
    if scale >= 1.0:
        return mask
    return _resize_nearest(mask, max(1, int(height * scale)), max(1, int(width * scale)))


def _label_largest_component(mask):
    height, width = mask.shape
    visited = np.zeros_like(mask, dtype=bool)
    best = None
    best_count = 0
    offsets = [
        (-1, -1), (-1, 0), (-1, 1),
        (0, -1), (0, 1),
        (1, -1), (1, 0), (1, 1),
    ]
    for start_y in range(height):
        row = mask[start_y]
        for start_x in np.nonzero(row & ~visited[start_y])[0]:
            if visited[start_y, start_x]:
                continue
            component = np.zeros_like(mask, dtype=bool)
            stack = [(start_y, int(start_x))]
            visited[start_y, start_x] = True
            count = 0
            while stack:
                y, x = stack.pop()
                component[y, x] = True
                count += 1
                for dy, dx in offsets:
                    ny, nx = y + dy, x + dx
                    if (
                        0 <= ny < height
                        and 0 <= nx < width
                        and mask[ny, nx]
                        and not visited[ny, nx]
                    ):
                        visited[ny, nx] = True
                        stack.append((ny, nx))
            if count > best_count:
                best_count = count
                best = component
    if best is None:
        return np.zeros_like(mask, dtype=bool), 0
    return best, best_count


def _fill_holes(mask):
    height, width = mask.shape
    background = ~mask
    reachable = np.zeros_like(mask, dtype=bool)
    queue = deque()
    for x in range(width):
        for y in (0, height - 1):
            if background[y, x] and not reachable[y, x]:
                reachable[y, x] = True
                queue.append((y, x))
    for y in range(height):
        for x in (0, width - 1):
            if background[y, x] and not reachable[y, x]:
                reachable[y, x] = True
                queue.append((y, x))
    while queue:
        y, x = queue.popleft()
        for ny, nx in ((y - 1, x), (y + 1, x), (y, x - 1), (y, x + 1)):
            if (
                0 <= ny < height
                and 0 <= nx < width
                and background[ny, nx]
                and not reachable[ny, nx]
            ):
                reachable[ny, nx] = True
                queue.append((ny, nx))
    return mask | (background & ~reachable)


def _dilate(mask):
    padded = np.pad(mask, 1, mode="constant", constant_values=False)
    height, width = mask.shape
    result = np.zeros_like(mask, dtype=bool)
    for dy in range(3):
        for dx in range(3):
            result |= padded[dy : dy + height, dx : dx + width]
    return result


def _erode(mask, iterations):
    result = mask
    for _ in range(iterations):
        result = ~_dilate(~result)
    return result


def _design_matrix(nx, ny):
    """Quadratic basis: linear ramps plus radial/vignette curvature."""
    return np.stack(
        [np.ones_like(nx), nx, ny, nx * nx, nx * ny, ny * ny],
        axis=-1,
    )


def _eval_poly(coef, nx, ny):
    c = coef.astype(np.float32)
    return (
        c[0]
        + c[1] * nx[..., None]
        + c[2] * ny[..., None]
        + c[3] * (nx * nx)[..., None]
        + c[4] * (nx * ny)[..., None]
        + c[5] * (ny * ny)[..., None]
    )


def _robust_border_fit(rgb, border, keep_fraction=0.55, iterations=4):
    """Fit a smooth background surface to border pixels, trimming foreground.

    The subject often occupies part of the frame border (cropped shoulders,
    feet, hair, clothing) so a plain least-squares fit would bend the surface
    toward the subject. Iterative trimming follows the dominant smooth
    structure, which is the background in a typical studio photo.

    The returned ``coef`` and ``residual`` are always refit to the final ``keep``
    set so the mask, coefficients and residuals describe the same samples.
    """
    ys, xs = np.nonzero(border)
    samples = rgb[ys, xs]
    height, width = rgb.shape[:2]
    nx = (xs.astype(np.float32) / max(width - 1, 1)) * 2.0 - 1.0
    ny = (ys.astype(np.float32) / max(height - 1, 1)) * 2.0 - 1.0
    design = _design_matrix(nx, ny)
    min_keep = design.shape[1] + 8
    keep = np.ones(samples.shape[0], dtype=bool)
    coef = None
    residual = np.zeros(samples.shape[0], dtype=np.float32)
    for _ in range(iterations):
        if keep.sum() < min_keep:
            break
        coef, _, _, _ = np.linalg.lstsq(design[keep], samples[keep], rcond=None)
        residual = np.linalg.norm(samples - design @ coef, axis=1)
        cutoff = max(float(np.percentile(residual, keep_fraction * 100.0)), 1e-4)
        next_keep = residual <= cutoff
        if next_keep.sum() < min_keep:
            break
        keep = next_keep
    fit_mask = keep if keep.sum() >= min_keep else np.ones(samples.shape[0], dtype=bool)
    coef, _, _, _ = np.linalg.lstsq(design[fit_mask], samples[fit_mask], rcond=None)
    residual = np.linalg.norm(samples - design @ coef, axis=1)
    return coef, residual, keep


def _area_downscale(rgb, max_dim):
    """Average-pool an RGB image so fine noise does not drive the flood fill."""
    height, width = rgb.shape[:2]
    if max(height, width) <= max_dim:
        return rgb.copy()
    factor = int(np.ceil(max(height, width) / float(max_dim)))
    usable_h = (height // factor) * factor
    usable_w = (width // factor) * factor
    cropped = rgb[:usable_h, :usable_w]
    return cropped.reshape(
        usable_h // factor, factor, usable_w // factor, factor, 3
    ).mean(axis=(1, 3)).astype(np.float32)


def _flood_background(rgb, tolerance):
    """Grow a background region inward from the frame border.

    Each pixel joins when it is within ``tolerance`` of the neighbor it grew
    from, so the fill follows smooth vignettes and gradients but stops at the
    comparatively sharp subject boundary. This keeps a bright-center gradient
    from being mistaken for foreground.
    """
    height, width = rgb.shape[:2]
    reachable = np.zeros((height, width), dtype=bool)
    queue = deque()
    for x in range(width):
        for y in (0, height - 1):
            if not reachable[y, x]:
                reachable[y, x] = True
                queue.append((y, x))
    for y in range(height):
        for x in (0, width - 1):
            if not reachable[y, x]:
                reachable[y, x] = True
                queue.append((y, x))
    while queue:
        y, x = queue.popleft()
        color = rgb[y, x]
        for ny, nx in ((y - 1, x), (y + 1, x), (y, x - 1), (y, x + 1)):
            if 0 <= ny < height and 0 <= nx < width and not reachable[ny, nx]:
                if np.abs(rgb[ny, nx] - color).max() <= tolerance:
                    reachable[ny, nx] = True
                    queue.append((ny, nx))
    return reachable


SEGMENT_MAX_DIM = 1024


def _segment_background(pixels, bg_tolerance=0.02, max_dim=SEGMENT_MAX_DIM):
    """Segment an opaque image against its background.

    Heavy fit/flood/label work is bounded to ``max_dim`` on the longest side.
    The resulting mask is resized back to the source dimensions so callers get
    a native-resolution mask and IoU.
    """
    source_height, source_width = pixels.shape[:2]
    rgb = _area_downscale(_to_srgb(np.clip(pixels[:, :, :3], 0.0, 1.0)), max_dim)
    height, width = rgb.shape[:2]
    band = max(2, int(min(height, width) * 0.04))
    border = np.zeros((height, width), dtype=bool)
    border[:band, :] = True
    border[-band:, :] = True
    border[:, :band] = True
    border[:, -band:] = True

    yy, xx = np.mgrid[0:height, 0:width]
    nx = (xx.astype(np.float32) / max(width - 1, 1)) * 2.0 - 1.0
    ny = (yy.astype(np.float32) / max(height - 1, 1)) * 2.0 - 1.0

    coef, residual, keep = _robust_border_fit(rgb, border)
    background = np.clip(_eval_poly(coef, nx, ny), 0.0, 1.0)
    distance = np.linalg.norm(rgb - background, axis=2)

    kept_residual = residual[keep] if keep.any() else residual
    noise = float(np.percentile(kept_residual, 99.0))
    threshold = max(0.09, noise * 1.6 + 0.03)

    # The color model catches clothing that is far from the background color,
    # while the flood fill removes gradient regions the model mispredicts (a
    # vignette corner, a separator band). Foreground must satisfy both.
    reachable = _flood_background(_area_downscale(rgb, 320), bg_tolerance)
    reachable = _resize_nearest(reachable, height, width)
    mask = (distance > threshold) & ~reachable

    component, count = _label_largest_component(_downscale(mask, 320))
    if count == 0:
        return np.zeros((source_height, source_width), dtype=bool), {
            "threshold": round(threshold, 4),
            "background_noise": round(noise, 4),
            "bg_tolerance": bg_tolerance,
            "component_count": 0,
            "coverage": 0.0,
        }
    component = _fill_holes(component)
    component = _resize_nearest(component, height, width)
    mask = component & mask
    coverage = float(mask.mean())

    # A textured or cluttered frame can let the model swallow the whole image.
    # Raise the threshold until the largest component looks like a subject.
    retries = 0
    while coverage > 0.9 and retries < 3:
        retries += 1
        threshold *= 1.5
        mask = (distance > threshold) & ~reachable
        component, count = _label_largest_component(_downscale(mask, 320))
        if count == 0:
            break
        component = _fill_holes(component)
        component = _resize_nearest(component, height, width)
        mask = component & mask
        coverage = float(mask.mean())

    mask = _resize_nearest(mask, source_height, source_width)
    return mask, {
        "threshold": round(threshold, 4),
        "background_noise": round(noise, 4),
        "bg_tolerance": bg_tolerance,
        "component_count": count,
        "coverage": round(float(mask.mean()), 5),
        "retries": retries,
    }


def _mask_from_pixels(pixels, mode, bg_tolerance=0.02):
    alpha = pixels[:, :, 3]
    transparent = float((alpha < 0.5).mean())
    if mode == "auto":
        mode = "alpha" if 0.01 < transparent < 0.999 else "background"
    if mode == "alpha":
        return alpha > 0.5, {"source": "alpha", "transparent_fraction": round(transparent, 4)}
    mask, info = _segment_background(pixels, bg_tolerance)
    info["source"] = "background"
    return mask, info


def _mask_stats(mask, image_size):
    height, width = mask.shape
    ys, xs = np.nonzero(mask)
    if len(xs) == 0:
        return {
            "bbox": None,
            "aspect": None,
            "component_fraction": 0.0,
            "pixels": 0,
            "size": image_size,
        }
    bbox = [int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())]
    bbox_width = bbox[2] - bbox[0] + 1
    bbox_height = bbox[3] - bbox[1] + 1
    return {
        "bbox": bbox,
        "aspect": round(float(bbox_width) / float(bbox_height), 4),
        "component_fraction": round(float(mask.mean()), 5),
        "pixels": int(mask.sum()),
        "size": image_size,
    }


def _normalize(mask, size):
    ys, xs = np.nonzero(mask)
    if len(xs) == 0:
        return np.zeros((size, size), dtype=bool)
    cropped = mask[ys.min() : ys.max() + 1, xs.min() : xs.max() + 1]
    return _resize_nearest(cropped, size, size)


def _save_diff(reference_mask, render_mask, path):
    height, width = reference_mask.shape
    rgb = np.zeros((height, width, 3), dtype=np.float32)
    rgb[reference_mask] = (0.85, 0.15, 0.15)
    rgb[render_mask] = (0.15, 0.75, 0.25)
    both = reference_mask & render_mask
    rgb[both] = (0.95, 0.95, 0.95)
    rgba = np.ones((height, width, 4), dtype=np.float32)
    rgba[:, :, :3] = rgb
    image = bpy.data.images.new("MPFB_IOU_DIFF", width=width, height=height, alpha=True)
    try:
        image.pixels.foreach_set(rgba.ravel())
        image.filepath_raw = path
        image.file_format = "PNG"
        image.save()
    finally:
        bpy.data.images.remove(image)
    return path


def run(payload=None, reference=None, render=None, size=None, erode=None,
        bg_tolerance=None, save_diff=None, diff_path=None, **_):
    try:
        payload = mc.merge_payload(
            payload,
            reference=reference,
            render=render,
            size=size,
            erode=erode,
            bg_tolerance=bg_tolerance,
            save_diff=save_diff,
            diff_path=diff_path,
        )
        reference_path = payload.get("reference")
        render_path = payload.get("render")
        if not reference_path or not render_path:
            raise ValueError("Both 'reference' and 'render' image paths are required")
        size = int(payload.get("size", 256))
        erode = int(payload.get("erode", 0))
        bg_tolerance = float(payload.get("bg_tolerance", 0.02))
        if size < 8:
            raise ValueError("size must be at least 8")
        if erode < 0:
            raise ValueError("erode must be zero or greater")
        if not 0.0 <= bg_tolerance <= 1.0:
            raise ValueError("bg_tolerance must be between 0 and 1")

        reference_pixels, reference_size = _load_rgba(reference_path)
        render_pixels, render_size = _load_rgba(render_path)

        reference_mask, reference_info = _mask_from_pixels(
            reference_pixels, payload.get("segment", "auto"), bg_tolerance
        )
        render_mask, render_info = _mask_from_pixels(
            render_pixels, payload.get("render_segment", "auto"), bg_tolerance
        )
        if erode > 0:
            reference_mask = _erode(reference_mask, erode)
            render_mask = _erode(render_mask, erode)

        reference_stats = _mask_stats(reference_mask, reference_size)
        render_stats = _mask_stats(render_mask, render_size)
        reference_norm = _normalize(reference_mask, size)
        render_norm = _normalize(render_mask, size)
        intersection = int(np.logical_and(reference_norm, render_norm).sum())
        union = int(np.logical_or(reference_norm, render_norm).sum())
        iou = float(intersection) / float(union) if union else 0.0

        warnings = []
        for label, stats in (("reference", reference_stats), ("render", render_stats)):
            fraction = stats["component_fraction"]
            if fraction == 0.0:
                warnings.append("%s mask is empty" % label)
            elif fraction < 0.02:
                warnings.append(
                    "%s mask covers only %.2f%% of the frame; segmentation may have failed"
                    % (label, fraction * 100.0)
                )
            elif fraction > 0.95:
                warnings.append(
                    "%s mask covers %.2f%% of the frame; background extraction likely failed"
                    % (label, fraction * 100.0)
                )
        if reference_stats["aspect"] and render_stats["aspect"]:
            ratio = max(reference_stats["aspect"], render_stats["aspect"]) / min(
                reference_stats["aspect"], render_stats["aspect"]
            )
            if ratio > 1.25:
                warnings.append(
                    "Aspect ratios differ by %.2fx; bbox normalization hides proportion "
                    "differences, so inspect the shaded render visually" % ratio
                )
        if iou < 0.85 and union:
            warnings.append(
                "IoU %.3f is low; defer to visual review of the shaded render" % iou
            )
        if reference_info.get("source") == "background":
            warnings.append(
                "Reference was segmented by background color; change the background or "
                "pass a mask if extraction looks wrong"
            )

        diff_path = None
        if payload.get("save_diff", True):
            if payload.get("diff_path"):
                diff_path = payload["diff_path"]
            else:
                base = os.path.splitext(os.path.abspath(render_path))[0]
                diff_path = base + "_diff.png"
            mc.ensure_dir(os.path.dirname(diff_path) or ".")
            _save_diff(reference_norm, render_norm, diff_path)

        return {
            "ok": True,
            "iou": round(iou, 5),
            "intersection": intersection,
            "union": union,
            "normalized_size": size,
            "reference": {
                "path": os.path.abspath(reference_path),
                "extraction": reference_info,
                "stats": reference_stats,
            },
            "render": {
                "path": os.path.abspath(render_path),
                "extraction": render_info,
                "stats": render_stats,
            },
            "diff_path": diff_path,
            "warnings": warnings,
        }
    except Exception as exc:
        return mc.error_result(exc)


if __name__ == "__main__":
    parser = bx.parser(__doc__)
    parser.add_argument("--payload", default=None, help="JSON payload object")
    parser.add_argument("--reference", default=None, help="reference photo or mask image")
    parser.add_argument("--render-image", dest="render", default=None, help="rendered silhouette image")
    parser.add_argument("--size", type=int, default=None, help="normalized comparison size")
    parser.add_argument("--erode", type=int, default=None, help="erode both masks by N pixels")
    parser.add_argument("--bg-tolerance", type=float, default=None,
                        help="per-step color tolerance for border flood segmentation")
    parser.add_argument("--no-save-diff", dest="save_diff", action="store_false", default=None,
                        help="do not write the diff image")
    parser.add_argument("--diff-path", default=None, help="explicit diff image path")
    parser.add_argument("--save", default=None, help="save .blend after a successful run")
    bx.cli(run, parser)
