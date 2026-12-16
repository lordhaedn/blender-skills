---
name: blender-reference-fidelity
description: Probe reference images, render orthographic comparison passes for any assembled Blender asset, compare silhouettes, width profiles and palettes, and gate completion with fresh visual-review evidence. Use for reference matching, IoU, contact sheets and fidelity checks without MPFB dependencies.
license: MIT
metadata:
  author: blender-agent-skills
  version: "v2plus"
---

# Reference fidelity and visual comparison

Use this skill for any Blender asset that must match a reference image or
character sheet, and to judge render evidence before delivery. It works on
object names, world-space boxes and images; it never imports MPFB or requires
the MPFB add-on. The folder is standalone and redistributable.

MPFB body creation stays in `blender-mpfb-character`; this skill measures and
judges whatever is assembled (body plus hat, coat, sash, hair, accessories).
`blender-asset-qa` is technical QA, not fidelity.

## Run a tool

Prefer installed tools through the runner and inspect `-- --help`:

```bash
python skills/blender-core/scripts/run_in_blender.py --tool reference_probe -- --reference /abs/ref_front.png --view front --parts '{"hat_brim": [0.25, 0.05, 0.75, 0.25]}' --palette-regions '{"coat": [0.3, 0.35, 0.7, 0.65]}' --out /abs/spec/reference_spec.json
python skills/blender-core/scripts/run_in_blender.py --blend assembled.blend --tool render_compare -- --spec /abs/spec/reference_spec.json --objects Body Hat Coat --output-dir /abs/compare --tag v1
python skills/blender-core/scripts/run_in_blender.py --blend assembled.blend --tool render_compare -- --reference /abs/ref_front.png --objects Body --output-dir /abs/compare --tag v1
python skills/blender-core/scripts/run_in_blender.py --tool sample_palette -- --spec /abs/spec/reference_spec.json --view front --render /abs/compare/front_v1_shaded.png --out /abs/compare/front_v1_swatches.png
python skills/blender-core/scripts/run_in_blender.py --tool fidelity_gate --require-pass -- --spec /abs/spec/reference_spec.json --manifest /abs/evidence_manifest.json --blend /abs/pre_final.blend --comparisons /abs/compare/front_v1_compare.json --qa /abs/qa.json
```

Every script defines `run(payload: dict, ...) -> dict` for a live MCP session;
load by file path so `__file__` is set and it can import the shared helper:

```python
import importlib.util, sys, os
SKILL_DIR = "/absolute/path/to/blender-reference-fidelity"  # folder containing SKILL.md

def load(name):
    path = os.path.join(SKILL_DIR, "scripts", name + ".py")
    spec = importlib.util.spec_from_file_location("ref_skill_" + name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module

import bpy
result = load("compare_silhouette").run({"reference": "/abs/ref.png", "render": "/abs/sil.png"})
```

`run()` returns a dict with `ok`; failures also include `error` and `traceback`.
Checks return `pass`; use `--require-pass` (exit 3 on a failed gate or check).
Common payload keys also have individual CLI flags and `--payload '<json>'`.

## Required stage order

Do not skip stages or judge color before shape.

1. **Probe before modeling.** `reference_probe` writes the spec with aspect,
   normalized bbox, part boxes, width profile, palette and acceptance thresholds
   before building geometry. Review and edit thresholds explicitly in the spec
   if the reference needs different acceptance settings.
2. **Block silhouette and major masses.** Build the base body and dominant
   volumes. Render orthographic `silhouette` and `clay`; pass silhouette and
   profile checks on the assembled asset before adding detail.
3. **Add secondary volumes.** Hat brim/crown, open-coat taper, sash, neckline and
   cuffs are measured and compared as an assembled silhouette, not just the body.
   Record each part's evidence in the manifest.
4. **Add trim, detail and materials only after silhouette passes.** Compare
   detail crops at native resolution and use `sample_palette` sRGB values and
   swatch deltas; separate albedo from lighting.
5. **Face, hair and pose.** Render closeups and a pose sheet; aim eyes and check
   hand shapes and gestures against the reference.
6. **Checkpoint and verify.** Save `pre_final.blend` (or a runner checkpoint
   copy) before destructive apply/export; render that saved state; run
   `qa_check`, `fidelity_gate`, export, and `check_export --names`; include all
   results. Keep the source and ordered build script and avoid stale modifier
   stacks.
7. **One idempotent build script when possible.** Use explicit object names,
   never dedupe/reduce MPFB body topology destructively, and keep references and
   renders at full resolution. Contact sheets are overviews only.

## Tools

- **`compare_silhouette`** — normalize two masks by bbox, report IoU, aspect
  delta, height-sampled width profiles, `profile_max_error`, diff image and
  segmentation warnings. Alpha masks stay native; opaque photos use robust
  border-fit plus gradient flood segmentation. Read `segment` and `erode`.
- **`reference_probe`** — crop/segment a reference view, save its mask crop and
  write a version 1 spec atomically (`reference_spec.json`). Boxes and crop use
  normalized `[0, 1]` top-left coordinates (x right, y down); Blender image rows
  are flipped. Records part sizes relative to the subject and region palettes.
- **`render_compare`** — temporary orthographic camera/light/world/material
  override renderer for assembled objects with `shaded`, `clay` and
  `silhouette` passes, `focus_box` framing, full-resolution panels, per-view
  comparison JSON and a paired contact sheet. Restores all scene state and removes
  temporary data in `finally`; never creates persistent `REF_CAMERAS` objects.
  Hides non-selected renderables only during the render.
- **`sample_palette`** — deterministic sRGB/linear/hex dominant colors per
  normalized region (transparent pixels ignored), optional render delta and
  neutral swatch sheet. `srgb` values pass directly to `build_pbr_material
  --color`.
- **`fidelity_gate`** — requires fresh comparisons passing `min_iou`,
  `max_aspect_delta`, `max_profile_error`, optional `max_palette_delta` (set
  to `null` when palette regions are intentionally not sampled) and
  `min_resolution`, manifest entries with `view`, `reference_box`, existing
  evidence files newer than the saved blend, `reviewed: true`, non-empty `note`,
  plus QA and optional export `--names` results. Gate failure is `ok: true,
  pass: false` so `--require-pass` exits 3.

## Rules for judging

- Judge shape before color. Never judge from a 560 px thumbnail; inspect the
  separate full-resolution images (reference crop, shaded, clay, silhouette,
  diff) returned by `render_compare`.
- IoU, profiles and palette deltas never prove facial features, trim or material
  fidelity. Always inspect full-resolution paired images and detail crops.
- Inspect before/after for every destructive operation and keep the saved
  checkpoint.
- State which renders, comparisons and checks were actually inspected in the
  report. Report failures and warnings honestly rather than turning them into
  "finished".
- `reviewed: true` in the manifest is an agent/human attestation of visual
  inspection, not an automated aesthetic score.
- Keep reference paths absolute for `reference_probe`; outputs stay inside the
  output directory and path escapes are rejected.

See [references/reference-spec.md](references/reference-spec.md) for the spec
schema, coordinate and measurement definitions, segmentation limits and review
rules, and [references/workflow.md](references/workflow.md) for the build loop,
manifest schema, script template and definition of done.
