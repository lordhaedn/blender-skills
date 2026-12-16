---
name: blender-mpfb-character
description: Generate and tune MPFB (MakeHuman) human basemeshes in Blender. Use for environment checks, parametric macro sliders, detail targets, expressions, body measurements and region boxes, and JSON/MHM handoff for character pipelines.
license: MIT
metadata:
  author: blender-agent-skills
  version: "v2plus"
---

# MPFB human body creation

Create an MPFB human body, tune macro sliders, detail targets and expressions,
measure the body, and serialize it for downstream skills. This skill owns only
MPFB human-body services: environment checks, generation, targets, measurements
and serialization. Reference-image probing, orthographic comparison renders,
silhouettes, IoU, palettes and completion gates belong to
`blender-reference-fidelity`. The `blender-mpfb-character/` folder is standalone
and redistributable; it does not depend on being installed under `.kilo/`.

## Run a tool

Prefer installed tools through the runner and query flags with `-- --help`:

```bash
python skills/blender-core/scripts/run_in_blender.py --tool env_check -- --payload '{}'
python skills/blender-core/scripts/run_in_blender.py --empty --tool generate_human -- --name Human --macro '{"gender": 0.7}' --save human.blend
python skills/blender-core/scripts/run_in_blender.py --blend human.blend --tool targets -- --op target --object Human --target nose-base-down --value 1.0 --save tuned.blend
python skills/blender-core/scripts/run_in_blender.py --blend tuned.blend --tool measure_human -- --object Human --regions face torso hands
```

Standalone installs can call the same flags directly, for example
`blender --background --python scripts/generate_human.py -- --name Human --macro '{"gender": 0.7}'`.

Every script also defines `run(payload: dict) -> dict` for a live MCP session.
Load it by file path so `__file__` is set and it can import the shared helper:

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

import bpy
result = load("env_check").run({})
```

`run()` returns a dict with `ok`; on failure also `error` and `traceback`. Check
`ok` before using later results. Common payload keys also have individual CLI
flags, and the full object is accepted with `--payload`.

## Workflow

1. **Check the environment.** `env_check` verifies the MPFB extension namespace,
   services, target data and numpy. The MPFB self-test operator needs pytest and
   is reported as skipped when pytest is absent, which is expected.
2. **Generate the body.** `generate_human` creates a basemesh from macros and
   returns measurements. `"replace": true` replaces only a human previously
   marked `mpfb_skill_generated`.
3. **Tune shape and expression.** `targets` gets/lists data, sets macros while
   preserving detail targets, and loads detail or expression shape keys on demand.
4. **Measure.** `measure_human` returns the body bbox/height, derived
   measurements and ratios (head height from jaw anchor to crown, shoulder width
   between shoulder anchors, hip width from the pelvis-band cross-section, leg
   length from pelvis joint to ground), plus world-space `focus_box` region boxes
   for face, torso and hands. It creates no cameras and renders nothing.
5. **Save a handoff.** Serialize the human to JSON or import/export `.mhm` as
   described under Saving. Keep the source `.blend` intact.
6. **Hand off by deliverable.** For reference photos or sheets, load
   `blender-reference-fidelity` to probe references, render/compare the assembled
   asset and run `fidelity_gate`; pass `measure_human` region boxes as
   `focus_box`. For a full character, use `blender-clothing` for garments,
   `blender-hair-grooming` for hair, `blender-pbr-materials`/`blender-texturing`
   for materials, and `blender-character-rigging`/`blender-facial-shapekeys` for
   rigging and facial rigs.

Reference photos with pose, perspective, hair or clothing reduce silhouette
comparability; the reference skill handles segmentation, visual comparison,
warnings and acceptance thresholds. Never claim shape fidelity from object
existence alone.

## Script payloads

Each payload works with `run(payload)` and `--tool NAME -- --payload '<json>'`.
Common keys also have individual flags; inspect them with `--tool NAME -- --help`.

`env_check.py`

```json
{}
```

Checks the Blender build, numpy, optional modules (`PIL`, `scipy`, `pytest`),
MPFB service interfaces and target inventory; no render-engine claim is made.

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

`targets.py`

```json
{"op": "list", "region": "nose", "limit": 50}
```

```json
{"op": "get", "object": "Human"}
```

```json
{"op": "set", "object": "Human", "macro": {"gender": 0.95, "height": 0.9, "muscle": 0.8}}
```

```json
{"op": "target", "object": "Human", "target": "nose-base-down", "value": 1.0}
```

```json
{"op": "expression", "object": "Human", "set": {"mouth-open": 0.6, "eye-left-closure": 1.0}}
```

Detail target names are file stems. Unknown names return close-match suggestions.
`set` preserves detail targets and only rebuilds macro shape keys.

`measure_human.py`

```json
{
  "object": "Human",
  "regions": ["face", "torso", "hands", "hand_l", "hand_r"]
}
```

Uses evaluated base-mesh coordinates with helper MASK and SUBSURF modifiers
temporarily disabled, so macro shape keys are measured and vertex group indices
stay aligned. Measurements and ratios are in Blender world scene units (meters
when the scene metric scale is 1.0). `regions` is optional and defaults to all
five standard boxes; each box has `min`, `max`, `center`, `dimensions` and
`vertices`. Missing optional vertex groups produce warnings and null values;
face/torso requests fail explicitly when neck/jaw or neck/pelvis anchors are
missing. See [references/mpfb-api.md](references/mpfb-api.md) for definitions.

## Saving

```python
import bpy
from bl_ext.blender_org.mpfb.services import HumanService

human = bpy.data.objects["Human"]
HumanService.serialize_to_json_file(human, "/tmp/human.json", True)
```

Reload with `HumanService.deserialize_from_dict` or import an `.mhm` with
`bpy.ops.mpfb.human_from_mhm(filepath="/path/file.mhm")`. MPFB 2.0.18 has no MHM
save helper; save JSON. Serialization stores phenotype, targets, expressions,
materials, clothes and rig metadata; a default unclothed human is about 1 KB.

## Environment quirks

- The MPFB add-on must be installed and enabled. `env_check` reports a missing
  extension namespace before any character work starts.
- Import MPFB as `bl_ext.blender_org.mpfb`; a bare `import mpfb` fails.
- MCP exec does not prebind `bpy`; import it explicitly.
- Blender Python has numpy but no PIL or scipy.
- `object.dimensions` is stale until `view_layer.update()`; use evaluated
  coordinates or `measure_human`.
- `create_human` already applies the macro stack. Do not apply it twice.
- With the helper MASK enabled the evaluated mesh drops helper vertices and
  indices no longer match the base mesh; disable MASK/SUBSURF before reading
  vertex-group indices.
- The MPFB unit-test operator raises `ModuleNotFoundError: pytest`; `env_check`
  reports it as skipped.
- Do not delete user objects. Only objects marked `mpfb_skill_generated` are
  replaceable.

## References

- [references/mpfb-api.md](references/mpfb-api.md) — services, macro semantics,
  target inventory, serialization, measurement definitions and mesh quirks.
