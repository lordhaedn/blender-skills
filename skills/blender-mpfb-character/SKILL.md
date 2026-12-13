---
name: blender-mpfb-character
description: Generate, tune, render and verify MPFB (MakeHuman) human basemeshes in Blender. Use for parametric macro sliders, detail targets, fixed orthographic silhouette renders, reference-image segmentation and bounding-box-normalized IoU matching of character silhouettes.
license: MIT
metadata:
  author: blender-agent-skills
  version: "v2plus"
---

# MPFB character generation and verification

Generate an MPFB human, tune it with macro sliders and detail targets, render a
fixed orthographic rig, and compare the silhouette against a reference image.
The scripts run through the Blender Lab MCP session or a headless Blender CLI with
`run_in_blender.py`. The `blender-mpfb-character/` folder is standalone and
redistributable; it does not depend on being installed under `.kilo/`.

## Run a tool

Prefer the installed tools. Query their flags with `-- --help`:

```bash
python skills/blender-core/scripts/run_in_blender.py --tool env_check -- --payload '{}'
python skills/blender-core/scripts/run_in_blender.py --empty --tool generate_human -- --name Human --macro '{"gender": 0.7}' --save human.blend
python skills/blender-core/scripts/run_in_blender.py --blend human.blend --tool setup_cameras -- --object Human
python skills/blender-core/scripts/run_in_blender.py --blend human.blend --tool render_views -- --object Human --cameras CAM_FRONT CAM_LEFT --output-dir /tmp/mpfb_verify
python skills/blender-core/scripts/run_in_blender.py --tool compare_silhouette -- --reference /abs/ref.png --render-image /tmp/mpfb_verify/CAM_FRONT_v1_silhouette.png
```

Standalone installs can call the same flags directly, for example
`blender --background --python scripts/generate_human.py -- --name Human --macro '{"gender": 0.7}'`.

Every script also defines `run(payload: dict) -> dict` for a live MCP session.
Load it by file path so its `__file__` is set and it can import the shared helper:

```python
import importlib.util, sys, os
SKILL_DIR = "/absolute/path/to/blender-mpfb-character"  # folder containing SKILL.md

def load(name):
    path = os.path.join(SKILL_DIR, "scripts", name + ".py")
    spec = importlib.util.spec_from_file_location("mpfb_skill_" + name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module

# Example (MCP exec requires an explicit import bpy)
import bpy
result = load("env_check").run({})
```

`run()` always returns a dict with `ok`. On failure it also returns `error` and
`traceback`. Check `ok` before using later results. Common payload keys also have
individual CLI flags, and the full object is always accepted with `--payload`:

```bash
python skills/blender-core/scripts/run_in_blender.py --tool targets -- --payload '{"op": "target", "object": "Human", "target": "nose-base-down", "value": 1.0}'
```

## Workflow

1. **Check the environment.** `load("env_check").run({})` verifies the MPFB
   extension namespace, services, target data, numpy, and the render engine.
   The MPFB self-test is skipped when pytest is absent, which is expected.
2. **Generate.** `load("generate_human").run({...})` creates a basemesh from
   macros and returns its measurements. Pass `"replace": true` to replace only a
   human previously marked `mpfb_skill_generated`.
3. **Set up cameras.** `load("setup_cameras").run({"object": "Human"})` creates or
   refreshes `CAM_FRONT/BACK/LEFT/RIGHT` plus `CAM_FACE`, `CAM_HANDS`,
   `CAM_HAND_L/R`, and `CAM_TORSO`. It sets a square resolution and makes
   `CAM_FRONT` active; `render_views` restores the previous settings.
4. **Render.** `load("render_views").run({...})` writes a shaded PNG and a
   transparent silhouette PNG per camera. It re-frames the rig by default.
5. **Compare.** `load("compare_silhouette").run({"reference": ..., "render": ...})`
   segments the reference, normalizes both masks by bounding box, and returns IoU,
   a diff image, and warnings.
6. **Review visually.** Read the shaded render and diff image with the image tool.
   Silhouette IoU does not measure facial features.
7. **Iterate.** Use `targets` to change macros, one detail target, or expressions,
   then re-render and re-compare.
8. **Save.** Serialize when the match is good.

Keep the reference image path absolute. The scripts never delete user objects;
only generated humans are replaceable.

## Script payloads

Each payload below works with `run(payload)` in a live session and with
`--tool NAME -- --payload '<json>'` through the runner. Common keys also have
individual flags; inspect them with `--tool NAME -- --help`.

`env_check.py`

```json
{}
```

`generate_human.py`

```json
{
  "name": "Human",
  "macro": {
    "gender": 0.72, "age": 0.42, "muscle": 0.55, "weight": 0.52,
    "proportions": 0.6, "height": 0.55,
    "race": {"asian": 0.2, "caucasian": 0.6, "african": 0.2}
  },
  "replace": true,
  "scale": 0.1
}
```

Macro values are 0..1. `gender`: 0 female, 1 male. `age`: 0 baby, 0.1875 child,
0.5 young, 1 old. See `references/mpfb-api.md` for the full table.

`setup_cameras.py`

```json
{
  "object": "Human",
  "detail": ["face", "hands", "torso"],
  "margin": 1.12,
  "resolution": 1024
}
```

`resolution` must be positive and margins greater than zero. The rig collection,
pivot, cameras and key light are tagged as owned; an unowned fixed name is
reported as an error and left untouched.

`render_views.py`

```json
{
  "object": "Human",
  "cameras": ["CAM_FRONT", "CAM_LEFT", "CAM_FACE"],
  "output_dir": "/tmp/mpfb_verify",
  "resolution": 1024,
  "samples": 16,
  "shaded": true,
  "silhouette": true,
  "tag": "v1",
  "auto_frame": true
}
```

Use `"cameras": ["all"]` for every camera in `REF_CAMERAS`. `auto_frame` defaults
to true and refreshes framing from the current evaluated human, which is required
after a macro change. `resolution` and `samples` must be positive. The rig
collection, cameras and key light must be owned by this skill. Camera names and
`tag` are sanitized to `[A-Za-z0-9_-]` and outputs must stay inside `output_dir`.
A render fails when the operator does not finish or the PNG is missing, empty or
wrongly sized. `render_views` restores the camera, resolution, world and color
settings from before the call.

`targets.py`

```json
{"op": "list", "region": "nose", "limit": 50}
```

```json
{"op": "get", "object": "Human"}
```

```json
{"op": "set", "object": "Human",
 "macro": {"gender": 0.95, "height": 0.9, "muscle": 0.8}}
```

```json
{"op": "target", "object": "Human", "target": "nose-base-down", "value": 1.0}
```

```json
{"op": "expression", "object": "Human",
 "set": {"mouth-open": 0.6, "eye-left-closure": 1.0}}
```

Detail target names are file stems. Unknown names return close-match suggestions.
`set` preserves detail targets and only rebuilds macro shape keys.

`compare_silhouette.py`

```json
{
  "reference": "/absolute/path/to/reference.png",
  "render": "/tmp/mpfb_verify/CAM_FRONT_v1_silhouette.png",
  "size": 256,
  "erode": 0,
  "bg_tolerance": 0.02,
  "save_diff": true
}
```

The reference may be a transparent mask or an ordinary photo. Photos are
segmented by combining a robust quadratic fit to the frame-border background
with a gradient-following flood fill grown inward from the border; the largest
connected component is kept and holes are filled. The fit catches clothing that
differs from the background color, while the flood removes vignette corners and
separator bands the fit mispredicts. `bg_tolerance` (default 0.02) controls how
much per-step color change the flood accepts; lower it if the fill leaks into
low-contrast clothing, raise it for stronger gradients. Background segmentation
is capped at 1024 px and resized back to the source; alpha masks stay native.
`size` >= 8, `erode` >= 0, and `bg_tolerance` in `[0, 1]`. Read the returned
warnings: below 2% or above 95% frame coverage usually means extraction failed,
so rely on visual review.

## Verification loop

1. Modify macros or targets.
2. Re-render with `auto_frame: true` (the default).
3. Compare the new silhouette to the reference and read the diff image.
4. Inspect the shaded render for face and proportion errors.
5. Repeat while IoU improves or a visible feature still differs.

IoU is bbox-normalized, so framing and subject scale do not need to match.
Aspect ratio is reported separately. Use roughly: ≥0.95 excellent, 0.85–0.95
good, 0.70–0.85 meaningful mismatch, <0.70 large mismatch or bad extraction.
A self-comparison of the same silhouette gives exactly 1.0.

For face work, render `CAM_FACE` and use `nose-*`, `chin-*`, `cheek-*`,
`forehead-*`, `eyes-*`, `mouth-*` targets. For body proportions, change
`height`/`weight`/`proportions` before chasing silhouette IoU.

## Saving

```python
import bpy, importlib.util, sys, os
from bl_ext.blender_org.mpfb.services import HumanService

human = bpy.data.objects["Human"]
HumanService.serialize_to_json_file(human, "/tmp/human.json", True)
```

Reload with `HumanService.deserialize_from_dict` or import an `.mhm` with
`bpy.ops.mpfb.human_from_mhm(filepath="/path/file.mhm")`. MPFB 2.0.18 has no MHM
save helper; save JSON.

## Environment quirks

- The MPFB add-on must be installed and enabled. `env_check` reports a missing
  extension namespace before any character work starts.
- Run the scripts through `run_in_blender.py`; use `--payload` or the individual
  flags for nested values such as `macro`, `race` and expression sets.
- Import MPFB as `bl_ext.blender_org.mpfb`; a bare `import mpfb` fails.
- MCP exec does not prebind `bpy`; import it explicitly.
- Blender Python has numpy but no PIL or scipy.
- `object.dimensions` is stale until `view_layer.update()`. Use the scripts or
  evaluated-mesh coordinates for measurements.
- `create_human` already applies the macro stack. Do not apply it twice.
- The MPFB unit-test operator raises `ModuleNotFoundError: pytest`; `env_check`
  reports it as skipped.
- Only `BLENDER_EEVEE` is available as a render engine.
- Reference photos with pose, perspective, hair, or clothes reduce IoU
  reliability; defer to visual review.

## References

- `references/mpfb-api.md` — services, macro semantics, target inventory,
  serialization, mesh quirks.
- `references/verification.md` — camera rig details, segmentation algorithm,
  IoU interpretation, per-region iteration guidance.
