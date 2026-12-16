# MPFB API cheatsheet

Facts verified against Blender 5.3.0 and MPFB 2.0.18. Use these interfaces rather
than guessing at operator names or file layouts.

## Import path and environment

- The add-on is a Blender extension. Import it as `bl_ext.blender_org.mpfb`.
  A bare `import mpfb` fails.
- In Blender MCP tool calls, `bpy` is not prebound. Every snippet must
  `import bpy`.
- Blender Python bundles numpy but not PIL or scipy. Use `bpy.data.images` plus
  numpy for pixels.
- The MPFB unit-test operator (`bpy.ops.mpfb.unit_tests`) needs pytest, which is
  not bundled. It raises `ModuleNotFoundError: No module named 'pytest'`.
- Render engine enum contains only `BLENDER_EEVEE`.

```python
import bpy
from bl_ext.blender_org.mpfb.services import (
    HumanService, TargetService, MeshService, FaceService, LocationService,
)
from bl_ext.blender_org.mpfb.entities.objectproperties import HumanObjectProperties
```

## Human creation

```python
human = HumanService.create_human(
    mask_helpers=True,
    detailed_helpers=True,
    extra_vertex_groups=True,
    feet_on_ground=True,
    scale=0.1,
    macro_detail_dict=macro_dict,   # optional
)
```

- `create_human` already applies the macro target stack from `macro_detail_dict`.
  Do not call `bulk_load_targets` again with the calculated macro stack.
- It adds a `Hide helpers` MASK modifier (vertex group `body`) and a
  `Subdivision` modifier (viewport level 0, render level 1).
- It leaves the object selected and active; `feet_on_ground=True` puts the lowest
  point at z=0 and applies transforms.
- Default result: 19,158 vertices / 18,486 polygons, human name `Human`.

## Macro sliders

`TargetService.get_default_macro_info_dict()` returns:

```python
{
  "gender": 0.5, "age": 0.5, "muscle": 0.5, "weight": 0.5,
  "proportions": 0.5, "height": 0.5, "cupsize": 0.5, "firmness": 0.5,
  "race": {"asian": 0.33, "caucasian": 0.33, "african": 0.33},
}
```

| Slider | 0.0 | 0.5 | 1.0 |
| --- | --- | --- | --- |
| gender | female | blend | male |
| age | baby | young | old |
| muscle | minimum | average | maximum |
| weight | minimum | average | maximum |
| proportions | uncommon | neutral | ideal |
| height | short | neutral | tall |
| cupsize | minimum | average | maximum (female only) |
| firmness | minimum | average | maximum |
| race | weights, normalized by MPFB | | |

Age breakpoints: baby 0.0, child 0.1875, young 0.5, old 1.0. Height has a small
neutral gap around 0.5, so exactly 0.5 contributes no height target.

Read and write macros through the object properties:

```python
info = TargetService.get_macro_info_dict_from_basemesh(human)
HumanObjectProperties.set_value("gender", 0.9, entity_reference=human)
HumanObjectProperties.set_value("caucasian", 0.8, entity_reference=human)
TargetService.reapply_macro_details(human)   # rebuilds only $md- shape keys
```

`reapply_macro_details` preserves detail and expression targets.

## Target stack

```python
stack = TargetService.calculate_target_stack_from_macro_info_dict(macro_info, cutoff=0.01)
# [[target name, weight], ...]
TargetService.bulk_load_targets(human, [{"target": name, "value": weight}, ...])
```

Macro targets are shape keys prefixed `$md-` and encoded because Blender limits
shape-key name length:

- `$md` macrodetail, `$fe` female, `$ma` male, `$ca/$as/$af` races,
  `$av` average, `$wg` weight, `$hg` height, `$mu` muscle, `$pr` proportions,
  `$fi` firmness, `$yn` young, `$ch` child.
- Use `decode_shapekey_name` for display and `encode_shapekey_name` when writing.

Detail targets are ordinary shape keys whose name is the target file stem, for
example `nose-base-down`. Longer names can be encoded.

## Detail targets

Files live under `LocationService.get_mpfb_data("targets")/<region>/*.target.gz`.

| Region | Count | Region | Count | Region | Count |
| --- | ---: | --- | ---: | --- | ---: |
| arms | 50 | expression | 102 | hands | 22 |
| asym | 62 | eyebrows | 6 | head | 27 |
| breast | 228 | eyes | 68 | hip | 14 |
| buttocks | 2 | feet | 30 | legs | 58 |
| cheek | 16 | forehead | 8 | macrodetails | 348 |
| chin | 15 | genitals | 6 | mouth | 44 |
| ears | 44 | neck | 20 | nose | 42 |
| pelvis | 4 | stomach | 8 | torso | 34 |

Total: 1,258 target files.

Resolve and apply a target:

```python
path = TargetService.target_full_path("nose-base-down")
# exact basename match wins; prefix match is a fallback
name = TargetService.filename_to_shapekey_name(path)
TargetService.load_target(human, path, weight=1.0, name=name)
# or, when the shape key already exists:
TargetService.set_target_value(human, name, 1.0)
```

`set_target_value` only changes an existing shape key. Load the target first when
it is missing. `get_target_stack(human)` returns `{"target", "value"}` entries;
filter out names beginning `$md` for detail targets.

## Expressions

`data/targets/expression/units/<race>/<name>.target.gz` contains 34 raw expression
targets per race (102 files). Example names: `mouth-open`, `mouth-elevation`,
`eye-left-closure`, `eyebrows-left-inner-up`.

These are not ARKit face units. `FaceService.set_expression` and
`is_faceunits01_installed` target a separate `faceunits01` asset pack which is not
installed here, so load the raw target files instead:

```python
path = TargetService.target_full_path("mouth-open")  # may pick any race
name = TargetService.filename_to_shapekey_name(path) # "mouth-open"
TargetService.load_target(human, path, weight=0.8, name=name)
```

Expression shape keys use the same names as their target files and survive
serialization through the ordinary `targets` list.

## Serialization and saving

```python
json_string = HumanService.serialize_to_json_string(human)
HumanService.serialize_to_json_file(human, "/path/human.json", True)

human_info = json.loads(json_string)
settings = HumanService.get_default_deserialization_settings()
settings["load_clothes"] = False
human2 = HumanService.deserialize_from_dict(human_info, settings)
```

- Serialization stores `phenotype` (macros), `targets` (all non-`$md`, non-`!ex-`
  shape keys), `expressions`, materials, clothes and rig metadata.
- A default unclothed human serializes to about 1 KB. Details and expressions
  round-trip exactly.
- Import an `.mhm` file with `bpy.ops.mpfb.human_from_mhm(filepath="/path/file.mhm")`.
  MPFB 2.0.18 has an MHM importer but exposes no corresponding MHM save helper;
  save JSON with `serialize_to_json_file` instead.
- `get_list_of_human_presets()` is empty on this installation. Generate from
  macros rather than presets.

## Mesh measurement quirks

- `object.dimensions` is stale until `bpy.context.view_layer.update()`. For
  reliable framing and IoU use evaluated-mesh vertices in world space.
- With the helper MASK enabled, the evaluated mesh has 13,380 vertices (helpers
  removed) and indices no longer match the base mesh. To read vertex-group
  indices, temporarily disable MASK and SUBSURF (`show_viewport=False`), evaluate,
  then restore.
- Subdivision render level is 1 while viewport level is 0, so the rendered
  silhouette can differ very slightly from viewport measurements.

## Operators of interest

`bpy.ops.mpfb.create_human`, `create_random_human`, `human_from_mhm`,
`unit_tests`, `bake_shapekeys`, `save_new_human_presets`, `export_copy`.
About 140 `bpy.ops.mpfb.*` operators are registered. The skill scripts use
services directly, which is easier to script than operator context.


## Body measurement definitions (`measure_human`)

`measure_human` evaluates base-mesh world coordinates with the helper MASK and
SUBSURF modifiers temporarily disabled, so shape keys/macros are measured and
vertex-group indices stay aligned with the base mesh. Regions use the MPFB
`body`, `ears`, `joint-jaw`, `joint-neck`, `joint-pelvis`, `joint-l/r-shoulder`
and `fingernails` vertex groups.

- `body_height`: body-group bbox height.
- `head_height`: crown (body bbox max z) minus mean `joint-jaw` anchor z.
- `head_height_ratio`: `head_height / body_height`.
- `shoulder_width`: absolute X distance between mean `joint-l-shoulder` and
  `joint-r-shoulder` anchors (anchors are the mean of their 8-vertex groups).
- `hip_width`: X span of body vertices within +/-1.5% of `body_height` around the
  mean `joint-pelvis` anchor z, limited to a central band near shoulder width so
  arms and hands do not join the cross-section.
- `leg_length`: mean `joint-pelvis` anchor z minus body bbox min z.
- Ratios divide each measurement by `body_height`. Values are world scene units
  (meters at metric unit scale 1.0).

Missing optional groups produce warnings and null measurements; `face`/`torso`
regions raise explicit errors when their neck/jaw or neck/pelvis anchors are
missing. Returned region boxes (`min`, `max`, `center`, `dimensions`, `vertices`)
can be passed as `focus_box` to `blender-reference-fidelity`'s `render_compare`.
