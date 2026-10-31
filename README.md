# usd-workflow

Maya → USD export for a shot pipeline. Assets export **one file per asset** so a
shot layer can reference them and each can be versioned on its own.

Export options are never hardcoded. They live in
`src/usd_pipeline/configs/export_config.yaml` and resolve per asset type and per
pipeline step. Adding an asset type or changing a flag is a YAML edit, not a code
change.

Exports go through `file -typ "USD Export"` rather than `cmds.mayaUSDExport` —
the two accept different option sets, and the file translator is the one the
Maya USD Export UI itself drives.

---

## Quick start

Run from the Maya script editor:

```python
import sys
sys.path.append(r"E:\MyProject\usd-workflow")
sys.path.append(r"E:\MyProject\usd-workflow\.venv\Lib\site-packages")

from src.usd_pipeline import export_maya_to_usd

# Everything referenced in the scene -> one .usd each, under D:\temp
export_maya_to_usd.export_assets(r"D:\temp", pipeline_step="animation")
```

Two characters, an environment and a prop in the scene produce four files:

```
D:\temp\Baron.usd
D:\temp\Kena.usd
D:\temp\street_01.usd
D:\temp\crate_01.usd
```

Each one carries the flags its own asset type resolves — the characters get
`exportSkels=auto` and a baked skeleton, the prop does not.

While iterating, `reload` the modules you touched:

```python
from importlib import reload
from src.usd_pipeline import export_maya_to_usd, config, node_selection, baking
for module in (config, node_selection, baking, export_maya_to_usd):
    reload(module)
```

---

## Entry points

| Function | Use it for |
|---|---|
| `export_assets(output_dir, ...)` | The normal case. One USD file per asset under `output_dir`. |
| `export_asset(namespace, target_path, ...)` | One asset, one explicit path. `namespace=None` for an asset with no namespace. |
| `export_combined(namespaces, target_path, ...)` | Many assets merged into a single file. A set-dressing bundle, a turntable. |
| `scene_reference_namespaces()` | Just the list of loaded reference namespaces, no export. |
| `scaffold_shot(shot_dir, shot_name, ...)` | Build the shot's layers and write one layout version. Runs outside Maya. |
| `set_layout_version(shot_dir, shot_name, v)` | Switch an existing shot to another layout version from code. |
| `add_animation(shot_dir, shot_name, ...)` | Add animation caches to a shot as `Anim_v###` variants. Runs outside Maya. |
| `animation_versions(shot_dir, shot_name)` | The `Anim_v###` variants each asset has. |
| `set_representation(shot_dir, shot_name, asset, variant)` | Pick an asset's arc: `Layout` or one of its `Anim_v###`. |

---

## Features

### 1. Batch export of every reference in the scene

```python
export_assets(
    output_dir,               # created if it does not exist
    namespaces=None,          # None -> every loaded reference in the scene
    pipeline_step="layout",
    config=None,              # USDExportConfig, a path to a YAML file, or None
    selection=None,           # list of group names; replaces the config's rules
    prefix="",                # "ep01_" -> ep01_Baron.usd
    extension=".usd",
    restore_scene=True,
)  # -> list of paths actually written
```

- **Discovery** — `scene_reference_namespaces()` walks `ls(references=True)`,
  drops Maya's bookkeeping nodes (`sharedReferenceNode`, `_UNKNOWN_REF_NODE_`)
  and any unloaded reference, and returns each namespace short name in scene
  order. Pass `namespaces=[...]` to skip discovery.
- **Filenames** — the namespace names the file. A nested namespace
  (`show:Baron`) flattens `:` to `_`. If two namespaces would land on the same
  filename, the second warns and is skipped rather than overwriting the first.
  The manifest takes the same prefix — `sh010_export_manifest.yaml` — so a
  layout batch and an animation batch can share an output directory without the
  second overwriting the first's asset types.
- **Isolation** — one asset failing warns and moves on; the return value tells
  you what actually landed, so a broken rig does not cost you the rest of the
  batch. A raised error, an empty selection and a translator that returned
  quietly without writing a file are treated alike: the asset is warned about,
  left out of the manifest, and the batch continues. A closing warning names
  every asset that did not make it.
- **The manifest is what landed** — the file on disk is the proof, not the
  `cmds.file` call returning, because `file -es` can refuse a selection and
  still return normally. A path in the manifest that was never written would
  become a shot payloading a file that does not exist, with the asset quietly
  missing from the layout.

```python
# A named subset, with a prefix
export_assets(r"D:\temp", namespaces=["Baron", "Kena"],
              pipeline_step="animation", prefix="sh010_")
```

### 2. Config-driven flags, three layers

Flags resolve weakest to strongest:

```
defaults  ->  asset_types[<type>].overrides  ->  pipeline_steps[<step>].overrides
```

Unknown section or flag names are **rejected when the YAML loads**, so a typo
surfaces immediately instead of being silently dropped into the options string.

Shipped pipeline steps: `layout`, `animation`, `lighting`. `animation` turns on
`animation=1` and `eulerFilter=1`; the static steps set `staticSingleSample=1`.

### 3. Asset type classification

An asset's type decides its flags, its selection rules and its bake rules.
`get_asset_type()` checks, in order:

1. the reference path against `match.path_contains` (across all types first)
2. the parent group names against `match.group_contains`
3. `fallback_asset_type` (shipped default: `Prop`)

Pass `asset_type="Character"` to `export_asset` to skip classification entirely.
With no namespace to probe, the output path stands in for the reference path —
publish paths mirror asset type in practice.

### 4. Selection rules — what actually gets exported

`ls(f"{ns}:*")` takes everything in a namespace, which is wrong for a character:
the rig controls and the helper joints that only exist to drive them have no
place in the USD file. Selection rules narrow the gather.

```yaml
selection:
  object_sets: [EXPORT_ANIMATION_SET]   # members, flattened
  include_groups: [geo_grp]             # the group and everything under it
  exclude_groups: [rig_grp]             # subtracted by full-path ancestry
  types: [mesh]                         # adds every node of these types in the namespace
```

- **Seeds** are `object_sets` + `include_groups`. Every seed is walked
  recursively (`listRelatives -allDescendents -fullPath`), so a group brings its
  contents and an already-flat set is unaffected.
- **Naming no seed** falls back to the whole namespace — that is why a Prop
  still exports as a whole.
- **Naming a seed that does not resolve** returns nothing and the export is
  skipped with a warning. Falling back to the namespace there would quietly
  export the whole rig, which is the exact thing the rules exist to prevent.
- **Exclusion** is an ancestry test on unambiguous full paths, so
  `exclude_groups: [rig_grp]` removes the group and its entire subtree.
- **A rule name is looked up inside the namespace first**, then at the scene
  root with a warning — some rigs keep the tag set outside the namespace.
- **`types` is additive, and namespace-wide.** It adds every matching node in
  the namespace regardless of the seeds, then exclusion still applies. With no
  namespace the query has no prefix to narrow it, so it reaches the whole
  scene — pair `types` with `exclude_groups` there, or leave it empty.

Override the config's rules for one call by passing group names:

```python
export_asset("Baron", r"D:\temp\Baron_rig.usd", selection=["rig_grp"])
```

This replaces the asset type's block **wholesale** rather than merging field by
field: a per-field merge makes "exclude nothing" impossible to say against a
config that excludes something.

### 5. Joint baking before export

`mayaUSDExport` resolves the skeleton through the skinning graph. Joints driven
by constraints or IK whose drivers sit outside the exported selection sample
incorrectly — which is why letting the translator do its own sampling does not
produce the expected animation.

So the exporter bakes first:

```yaml
bake:
  types: [joint]
  attributes: [translate, rotate, scale]
  sample_by: 1.0
```

`bakeResults` runs with `disableImplicitControl=True` (detaches the constraint
and IK drivers, leaving plain animCurves) and `sparseAnimCurveBake=False` (a
dense sample per frame — curve fitting is what made the translator's own
sampling lossy on fast motion).

- **There is no `enabled` flag on purpose.** Baking triggers off the resolved
  `animation` flag, so a second switch could only ever contradict it. Static
  steps never bake.
- **The frame range is scene state**, not config: `playbackOptions -min/-max`.
- **The scene is restored.** Baking is a destructive edit to the animator's
  rig, so the whole bake-and-export runs inside one undo chunk that is undone
  once the file is written. `restore_scene=True` is the default and it also
  holds when the export itself raises.
- `restore_scene=False` leaves the baked joints in place. Faster, and only
  appropriate in an unattended batch on a scene you are about to discard.
- If `restore_scene=True` and Maya's undo queue is off, the export raises
  **before** baking — discovering it afterwards would mean the rig is already
  gone with no way to put it back.

### 6. rootPrim from the namespace, and unnamespaced assets

`rootPrim` in the YAML is read as a **parent path**, not a full prim path. The
per-asset leaf is appended:

| `rootPrim` in YAML | namespace | resulting `rootPrim` |
|---|---|---|
| `""` | `Baron` | `Baron` |
| `Characters` | `Baron` | `Characters/Baron` |
| `Characters` | `show:Baron_01` | `Characters/show_Baron_01` |
| `Characters` | *none* | `Characters/<output filename stem>` |

The namespace is what makes each asset land somewhere different in the stage.
Characters that contain `:`, `.`, `-` or spaces, or that start with a digit, are
coerced into legal USD identifiers.

**Assets with no namespace** — a T-pose published from its own file — are
supported: pass `namespace=None`. Every selection rule is then looked up
unprefixed, and the output filename supplies the root prim leaf.

```python
export_asset(None, r"D:\temp\Kena_Tpose.usd",
             pipeline_step="layout", asset_type="Character")
```

`export_combined` leaves `rootPrim` exactly as configured — many namespaces
share one file, so no single namespace can be its root.

---

## Building the shot

`scaffold_shot` turns exported assets into a shot you can open. It never
imports Maya, so it runs on a farm or from a plain Python prompt.

```python
from src.usd_pipeline.scaffold_shot import scaffold_shot

scaffold_shot(r"D:\shots\shot_010", "shot_010", manifest=r"D:\temp")
# -> D:\shots\shot_010\shot_010.usda
```

### The layers

```
D:\shots\shot_010\
  shot_010.usda                    root: subLayers = [lighting, animation, layout]
  shot_010_lighting.usda
  shot_010_animation.usda          where per-asset animation versions land
  shot_010_layout.usda             a version SELECTOR, not the layout itself
  layout\
    shot_010_layout_v001.usda      one version's actual content
    shot_010_layout_v002.usda
```

Index 0 of `subLayers` is strongest, so a lighting note beats an animation note
beats layout. The lighting layer is created empty and is **never** rewritten by
a re-scaffold — it holds hand-authored work.

The root layer declares `defaultPrim = "Shot"`. That is layer metadata, not
composed state, so the root has to say it itself even though the layout
sublayer defines `/Shot` — an Omniverse import has nothing to anchor on
otherwise. A shot scaffolded before this landed is repaired by running
`scaffold_shot` on it again; the root layer is opened rather than cleared, so
sublayers and overrides you added by hand survive.

### Switching versions is a dropdown, not a file edit

Both version axes are variant sets, so an artist switches in the Omniverse
property panel, usdview, or Maya.

**Layout versions** live on `/Shot`:

```usda
def Xform "Shot" (
    variants = { string layoutVersion = "v002" }
    prepend variantSets = "layoutVersion"
) {
    variantSet "layoutVersion" = {
        "v001" ( prepend payload = @./layout/shot_010_layout_v001.usda@ ) { }
        "v002" ( prepend payload = @./layout/shot_010_layout_v002.usda@ ) { }
    }
}
```

Calling `scaffold_shot` again writes the next version, selects it, and leaves
the old one on disk and selectable. From code:

```python
from src.usd_pipeline.scaffold_shot import layout_versions, set_layout_version

layout_versions(r"D:\shots\shot_010", "shot_010")          # ['v001', 'v002']
set_layout_version(r"D:\shots\shot_010", "shot_010", "v001")
scaffold_shot(shot_dir, "shot_010", assets=..., version="v002")   # rewrite just v002
```

**Per-asset representation** lives on each asset prim. Layout authors the
`Layout` variant; the animation layer is stronger, so it adds `Anim_v001`,
`Anim_v002`, … to the *same* set and re-picks per character. Only ever one arc
composes, so switching to an animation cache does not double-load the layout
one — and because the payload sits on the asset prim itself rather than a
child, the prim path stays the same whichever variant is selected, which is
what lets the animation layer override it.

```usda
def Xform "Kena_001" (
    variants = { string Representation = "Layout" }
    prepend variantSets = "Representation"
) {
    variantSet "Representation" = {
        "Layout" ( prepend payload = @../../publish/Kena_001.usd@ ) { }
    }
}
```

Asset arcs are **payloads**, not references: a published character runs to
hundreds of megabytes and the artist should pay only for what they load.
Paths are relative where possible (so the shot stays movable) and absolute
when the asset sits on another drive, which has no relative form on Windows.

### The animation layer

`add_animation` writes those `Anim_v###` variants. Same two inputs as
`scaffold_shot` — an explicit list, or an export run's manifest:

```python
from src.usd_pipeline.scaffold_shot import add_animation, ShotAsset

# straight off an animation export
add_animation(r"D:\shots\shot_030", "shot_030", manifest=r"D:\temp\anim")

# or by hand
add_animation(r"D:\shots\shot_030", "shot_030", animations=[
    ShotAsset("Kena_001", r"D:\publish\anim\Kena_001_anim.usd", "Characters"),
])
```

The cache is not a second prim. It joins the `Representation` set already on
the asset prim, and the animation layer is stronger than layout, so selecting
`Anim_v001` there means the layout payload never composes — one arc, the same
prim path, no doubled geometry:

```usda
over "Kena_001" (
    variants = { string Representation = "Anim_v001" }
    prepend variantSets = "Representation"
) {
    variantSet "Representation" = {
        "Anim_v001" ( prepend payload = @../publish/anim/Kena_001_anim.usd@ ) { }
    }
}
```

**Versions are per asset, not per shot.** Re-running for one character takes it
to `Anim_v002` and leaves the rest where they are, since a shot is rarely
re-animated all at once. `version=` rewrites a specific one instead of adding.

```python
from src.usd_pipeline.scaffold_shot import animation_versions, set_representation

animation_versions(r"D:\shots\shot_030", "shot_030")
# {'Kena_001': ['Anim_v001', 'Anim_v002'], 'crate_01': ['Anim_v001']}

set_representation(shot_dir, "shot_030", "Kena_001", "Anim_v001")  # older take
set_representation(shot_dir, "shot_030", "Kena_001", "Layout")     # back to layout
```

Two things it does deliberately:

- **The asset name is checked against the layout.** An `over` on a path no
  layout prim occupies composes to nothing, so the cache would be silently
  missing from the shot; an unknown name raises instead, listing the names the
  shot does have.
- **A manifest's frame range goes to the root layer.** Stage time codes are
  read from the root layer alone, so writing the range into the animation
  sublayer would leave the timeline untouched. Only the time metadata is
  written — up axis and scale stay as the scaffold set them.

Like the lighting layer, the animation layer is never cleared: re-scaffolding
layout does not touch it, and adding `Anim_v002` leaves `Anim_v001` on disk and
selectable.

### The three ways to name the assets

`assets=` is the authoritative input — no export or manifest involved:

```python
from src.usd_pipeline.scaffold_shot import scaffold_shot, ShotAsset

scaffold_shot(r"D:\shots\shot_010", "shot_010", assets=[
    ShotAsset("Kena_001",  r"D:\publish\Kena_001.usd",  "Characters"),
    ShotAsset("crate_01",  r"D:\publish\crate_01.usd",  "Props"),
], frame_range=(0, 88), fps=30)
```

`manifest=` reads that same list out of an export run — `scaffold_shot` and
`add_animation` both take it. `export_assets` writes
`<prefix>export_manifest.yaml` beside the files, because the asset type — which
decides the scope an asset lands in — is carried by neither the filename nor
the USD file. It also carries the frame range and fps. Pass the file or its
directory; a directory finds a prefixed manifest too, so you never repeat the
prefix you already gave the export. Two manifests in one directory raise rather
than pick one.

```yaml
version: 1
pipeline_step: animation
frame_range: [0.0, 88.0]
fps: 30.0
assets:
  - namespace: Kena_001
    asset_type: Character
    path: D:/temp/Kena_001.usd
    root_prim: Kena_001
```

Writing that by hand is the third way — it is the same YAML the export config
uses, and short enough to type for assets that never came through
`export_assets`. Turn the automatic one off with `write_manifest=False`.

Asset types map to scopes via `CATEGORY_FOR_ASSET_TYPE`
(`Character → Characters`, `Prop → Props`, `Environment → Environments`); an
unlisted type is pluralised, so a new asset type in the export YAML reaches the
shot with no code change. Every shot also gets `Camera` and `Lighting` scopes
whether or not anything fills them.

---

## Config reference

`src/usd_pipeline/configs/export_config.yaml`. Only list what differs from the
schema defaults in `config.py`.

```yaml
fallback_asset_type: Prop

defaults:
  general:   { ... }     # rootPrim, defaultUSDFormat, worldspace, ...
  geometry:  { ... }     # exportUVs, exportSkels, filterTypes, ...
  materials: { ... }     # shadingMode, convertMaterialsTo, ...
  animation: { ... }     # animation, eulerFilter, frameStride, ...
  advanced:  { ... }     # stripNamespaces, mergeTransformAndShape, ...

asset_types:
  Character:
    match:
      path_contains: ["/characters/", "/chars/"]   # case-insensitive
      group_contains: [CHR]
    selection: { ... }   # see Feature 4 — not translator flags
    bake:      { ... }   # see Feature 5 — not translator flags
    overrides:
      geometry:
        exportSkels: auto
        exportSkin: auto

pipeline_steps:
  animation:
    overrides:
      animation:
        animation: 1
        eulerFilter: 1
```

`selection` and `bake` sit **beside** `overrides`, not inside it: everything
under `overrides` is validated as a real translator flag, and these two drive
`cmds` queries instead.

Point an export at a different file with `config="D:/path/to/other.yaml"`, or
load one yourself:

```python
from src.usd_pipeline.config import load_config, load_default_config
cfg = load_config("D:/path/to/other.yaml")
export_assets(r"D:\temp", config=cfg)
```

---

## Layout

```
src/usd_pipeline/
  export_maya_to_usd.py   entry points, classification, rootPrim, bake context
  node_selection.py       selection rules -> the node list to select
  baking.py               joint bake before the translator runs
  config.py               schema, validation, flag resolution, options string
  scaffold_shot.py        shot layers, layout + anim versions, switching (no Maya)
  configs/export_config.yaml
tests/                    pytest; Maya is not importable, `cmds` is a recording fake
```

Run the tests from the repo root:

```bash
uv run python -m pytest
```

Plain `pytest` fails to collect (`ModuleNotFoundError: No module named 'src'`) —
use `uv run python -m pytest`.

---

## Known gaps

- `tests/test_export_maya_to_usd.py` still calls `export_assets` with the old
  merge signature; those cases belong on `export_combined` now.
- The `stripNamespaces` comment in the YAML describes a batch name-collision
  refusal that is no longer in the code.
- There are no tests yet for `scene_reference_namespaces` or the per-file
  `export_assets`. `tests/test_scaffold_shot.py` does now compose real stages
  off real files to cover the root layer's `defaultPrim`, the layout arc, and
  the animation layer's variants and switching.
- 41 tests fail on `main` and still do: `test_export_maya_to_usd.py` (19),
  `test_export_selection_bake.py` (13), `test_baking.py` (5), `test_config*`
  (3), `test_node_selection.py` (1). They are the stale-fake and old-signature
  cases above, not regressions from the shot work.
- Nothing writes the lighting layer yet — it is scaffolded empty and filled by
  hand. A `add_lighting` mirroring `add_animation` is the obvious next step.
