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
export_maya_to_usd.export_assets(r"D:\temp", pipeline_step="layout")
```

Two characters, an environment and a prop in the scene produce four files:

```
D:\temp\Baron.usd
D:\temp\Kena.usd
D:\temp\street_01.usd
D:\temp\crate_01.usd
```

Each one carries the flags its own asset type resolves — the characters get
`exportSkels=auto` and a baked skeleton, the environment exports static, and the
prop gets neither skeleton flags nor baking. Passing `pipeline_step="animation"`
exports only `Character` and `Prop` assets (`Environment` and `Camera` are skipped).

A whole sequence, from Layout's master scene to a file Layout can scrub and
Anim can open per shot, is three calls on the Layout side and two on the Anim
side. They are spelled out under "Building the sequence"; the short form:

```python
from src.usd_pipeline import maya_shot_table
from src.usd_pipeline.export_maya_to_usd import export_assets
from src.usd_pipeline.scaffold_sequence import scaffold_sequence, shot_dir_for
from src.usd_pipeline.scaffold_shot import add_animation

# Layout, in the master scene
table = maya_shot_table.write_shot_table(r"D:\publish\SEQ010_manifest.yaml", "SEQ010")
export_assets(r"D:\publish\layout", pipeline_step="layout",
              frame_range=(table.start, table.end))
scaffold_sequence(r"D:\seq\SEQ010", "SEQ010",
                  r"D:\publish\SEQ010_manifest.yaml", r"D:\publish\layout")

# Anim, in shot010.ma
export_assets(r"D:\publish\anim\shot010", pipeline_step="animation")
add_animation(shot_dir_for(r"D:\seq\SEQ010", "shot010"), "shot010",
              manifest=r"D:\publish\anim\shot010")
```

While iterating, `reload` the modules you touched:

```python
from importlib import reload
from src.usd_pipeline import (export_maya_to_usd, config, node_selection, baking,
                              shot_table, sequence_clips, scaffold_shot,
                              scaffold_sequence, maya_shot_table)
for module in (config, node_selection, baking, export_maya_to_usd, shot_table,
               sequence_clips, scaffold_shot, scaffold_sequence, maya_shot_table):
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
| `layout_versions(shot_dir, shot_name)` | Layout version names (`v001`, `v002`, ...) already on disk, oldest first. |
| `set_layout_version(shot_dir, shot_name, v)` | Switch an existing shot to another layout version from code. |
| `add_animation(shot_dir, shot_name, ...)` | Add animation caches to a shot as `Anim_v###` variants. Runs outside Maya. |
| `animation_versions(shot_dir, shot_name)` | The `Anim_v###` variants each asset has. |
| `set_representation(shot_dir, shot_name, asset, variant)` | Pick an asset's arc: `Layout` or one of its `Anim_v###`. |
| `sequence_for_shot(shot_dir, shot_name)` | Return `(seq_dir, seq_name)` if the shot belongs to a sequence, else `None`. |
| `maya_shot_table.write_shot_table(path, sequence, camera_prims=None)` | Write the sequence's shot table from the Maya master scene's shot nodes. Returns the table. |
| `scaffold_sequence(seq_dir, seq_name, shot_table, layout_manifest)` | Build or extend a sequence from LO's layout export and the shot table. Runs outside Maya. |
| `shot_dir_for(seq_dir, shot_name)` | Return `<seq_dir>/shots/<shot_name>` for a shot inside a sequence. |
| `rebuild_sequence_animation(seq_dir, seq_name)` | Regenerate the sequence's animation aggregator from the shots' caches. Called for you, runnable alone. |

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
    write_manifest=True,      # writes <prefix>export_manifest.yaml beside exports
    frame_range=None,         # (start, end) override; None -> Maya playback range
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
defaults  ->  pipeline_steps[<step>].overrides  ->  asset_types[<type>].overrides
```

The asset type is the strongest layer: it is the one that knows what the thing
being exported actually is, so it has the last word over a step's blanket
setting.

Unknown section or flag names are **rejected when the YAML loads**, so a typo
surfaces immediately instead of being silently dropped into the options string.

Shipped pipeline steps: `layout`, `animation`, `lighting`. `layout` and
`animation` both turn on `animation=1`, because LO's blocking and camera motion
have to reach USD as well as Anim's cache; `animation` adds `eulerFilter=1`.
`layout` and `lighting` set `staticSingleSample=1`, which `animation` turns off.
`Character` and `Prop` then set `staticSingleSample=0` themselves, and being the
strongest layer that holds for every step: their layout export and their
animation cache sample the same attributes, which is what lets the two stand in
for each other as clips (see "Building the sequence"). `Camera` keeps what the
step gives it, and `Environment` pins `animation=0` itself, so a set exports
static whatever the step says.

A pipeline step can also carry an **allowlist** of the asset types it exports:

```yaml
pipeline_steps:
  animation:
    asset_types: [Character, Prop]   # omit the key and the step exports every type
    overrides: { ... }
```

`export_assets` skips any other asset with a printed note, and a skipped asset
is neither a failure nor in the manifest. That is how Anim is kept from ever
exporting a camera or a set, so it cannot override LO's. An empty list means
"no types"; leaving the key out means "all". `export_asset` does not consult the
list: naming one asset is an explicit request.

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
- **Naming a seed that does not resolve** does not fall back to the whole
  namespace (which would quietly export the whole rig). If `types` also matches
  nothing, the selection is empty and the export is skipped with a warning.
- **Exclusion** is an ancestry test on unambiguous full paths, so
  `exclude_groups: [rig_grp]` removes the group and its entire subtree from the
  seed/fallback selection.
- **A rule name is looked up inside the namespace first**, then at the scene
  root with a warning — some rigs keep the tag set outside the namespace.
- **`types` is additive, and namespace-wide.** It adds every matching node in
  the namespace regardless of the seeds. Unlike nodes reached through seeds,
  types nodes are **not** filtered by `exclude_groups` — asking for all meshes
  means you get them, wherever they sit in the DAG. With no namespace the query
  has no prefix to narrow it, so it reaches the whole scene — leave `types`
  empty for unnamespaced exports.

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
- **The frame range is scene state**, not config: `playbackOptions -min/-max`,
  unless the caller passes an explicit `frame_range=(start, end)`.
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

The root layer declares `defaultPrim = "World"`. That is layer metadata, not
composed state, so the root has to say it itself even though the layout
sublayer defines `/World` — an Omniverse import has nothing to anchor on
otherwise. The root prim is `/World` for a shot and for a sequence alike, because
a shot inside a sequence sublayers the sequence's layout directly and both have
to agree on every prim path. Running `scaffold_shot` on an existing shot
rewrites the root's `defaultPrim`; the root layer is opened rather than
cleared, so sublayers and overrides you added by hand survive.

A shot scaffolded before the root became `/World` (it used `/Shot`) is not
migrated by running `scaffold_shot` over it: the old root would compose both
`/Shot` and `/World`. Delete its root `.usda` and `<shot>_layout.usda` (or
re-create the folder) before re-scaffolding.

### Switching versions is a dropdown, not a file edit

Both version axes are variant sets, so an artist switches in the Omniverse
property panel, usdview, or Maya.

**Layout versions** live on `/World`:

```usda
def Xform "World" (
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

The asset prim is defined **without a type**. The layout is stronger than the
payload, so an `Xform` authored here would beat the export's `SkelRoot`, and
UsdSkel only skins beneath a `SkelRoot`: the character would compose in bind
pose. A typeless `def` lets the payload supply the type.

```usda
def "Kena_001" (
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
  written — up axis and scale stay as the scaffold set them. (A shot inside a
  sequence is the exception, below.)

Like the lighting layer, the animation layer is never cleared: re-scaffolding
layout does not touch it, and adding `Anim_v002` leaves `Anim_v001` on disk and
selectable.

**A shot inside a sequence** is told apart by `sequence_for_shot(shot_dir,
shot_name)`, which returns `(seq_dir, seq_name)` or `None`. The root layer's
sublayer list is the record: a sequence shot sublayers the sequence's
`<seq>_layout.usda`, a standalone one only its own. For such a shot
`add_animation` and `set_representation` check the asset name against the
sequence's selected layout version, then rebuild the sequence's animation
aggregator, so the cache reaches the sequence timeline the moment it is added.
`add_animation` also does **not** write the manifest's frame range to the shot
root: the shot table owns the range, and a cache of the wrong length is reported
by the rebuild instead.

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
prefix you already gave the export. If the directory holds several manifests,
the newest is used and the others are ignored — point at the file itself when
you need one of them in particular.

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
(`Character → Characters`, `Prop → Props`, `Environment → Environments`,
`Camera → Camera`); an
unlisted type is pluralised, so a new asset type in the export YAML reaches the
shot with no code change. Every shot also gets `Camera` and `Lighting` scopes
whether or not anything fills them.

---

## Building the sequence

A sequence is many shots on one timeline. Layout (LO) works in a single master
scene that holds every shot's blocking and one camera per shot, and publishes
once for the whole sequence; Animation (Anim) works on one shot at a time, on a
timeline that starts at frame 0. USD is where the two meet:

- Open `SEQ010.usda` and scrub the whole sequence. A shot Anim has exported
  shows Anim's cache, a shot they have not shows LO's blocking, and the camera
  cuts from shot to shot.
- Open `shots/shot010/shot010.usda` and see LO's set, blocking and camera on the
  shot's own 0-based timeline, with Anim's cache on top.

LO's layout is published once and is the **weakest layer of every shot and of
the sequence**, so there is exactly one copy of it and a re-publish reaches all
of them. `scaffold_sequence` never imports Maya, so it runs on a farm or from a
plain Python prompt.

### The layers

```
SEQ010\
  SEQ010.usda                       root: subLayers = [lighting, animation, layout]
                                    defaultPrim = World, time = the whole sequence
  SEQ010_manifest.yaml              the shot table: the source of truth for timing
  SEQ010_lighting.usda              empty, never cleared
  SEQ010_animation.usda             GENERATED: Value Clips per asset, never hand-edited
  SEQ010_layout.usda                layoutVersion selector, as in a shot
  layout\
    SEQ010_layout_v001.usda         one version: /World assets, cameras, SequenceCamera
  clips\
    <asset>.manifest.usda           GENERATED clip manifests
  shots\
    shot010\
      shot010.usda                  root: subLayers = [lighting, animation, layout,
                                    ..\..\SEQ010_layout.usda (offset = -seq_start)]
                                    defaultPrim = World, time = 0 .. seq_end - seq_start
      shot010_lighting.usda         empty, never cleared
      shot010_animation.usda        Anim_v### variants, written by add_animation
      shot010_layout.usda           GENERATED: deactivates the other shots' cameras
    shot020\
      ...
```

Index 0 of `subLayers` is strongest, so the sequence's layout sits last in both
stacks. The offset of `-seq_start` on that last sublayer puts the sequence's
frame 1051 at shot020's frame 0; it rides through the selector's variant payload
into the layout content and the asset payloads, so nothing inside needs to know
about it. Re-scaffolding rewrites the time range and the offset in place and
leaves any sublayer an artist inserted by hand.

For a visual diagram of the files, composition arcs, and composed layer stacks,
open `docs/sequence-layer-map.html` in a browser.

### The shot table

`SEQ010_manifest.yaml` says where each shot sits on the sequence timeline and
which camera frames it. It is small enough to write by hand, like the export
manifest:

```yaml
version: 1
sequence: SEQ010
fps: 30
shots:
  - name: shot010
    seq_start: 1001
    seq_end: 1050
    camera: Misc_CameraPilot_Rig_MASTER
    camera_prim: ExportCam
  - name: shot020
    seq_start: 1051
    seq_end: 1120
    camera: Misc_CameraPilot_Rig_MASTER_002
    camera_prim: ExportCam
```

- `camera` is the camera rig's namespace, spelled as the layout export manifest
  records that asset's `namespace`; it resolves to `/World/Camera/<camera>`.
- `camera_prim` is the path, relative to that export's root prim, of the
  `UsdGeomCamera` the shot looks through. A rig export can carry several camera
  prims (a control shape and an `ExportCam`), so the table names one instead of
  taking the first it finds.
- Shots are sorted by `seq_start` on read. A shot that ends before it starts, or
  two shots that overlap, raise. A gap between shots only warns, and the gap is
  still filled so the sequence scrubs.
- `fps` is required.
- `scaffold_sequence` writes a copy of the table it was given to
  `SEQ010_manifest.yaml` in the sequence directory, and that copy is what
  `rebuild_sequence_animation` reads, so a rebuild always sees the table the
  current layout was built from.

### The Layout publish

Three calls, in this order, at the end of LO's publish. The Layout team's own
script (QC, splitting the master into per-shot `.ma`) calls them; they do not
depend on it having set anything up.

```python
from src.usd_pipeline import maya_shot_table
from src.usd_pipeline.export_maya_to_usd import export_assets
from src.usd_pipeline.scaffold_sequence import scaffold_sequence

# 1. Maya: the table, from the master scene's shot nodes
table = maya_shot_table.write_shot_table(r"D:\publish\SEQ010_manifest.yaml", "SEQ010")

# 2. Maya: the layout export, over the sequence range rather than Maya's playback range
export_assets(r"D:\publish\layout", pipeline_step="layout",
              frame_range=(table.start, table.end))

# 3. pxr only: build the sequence from the two
scaffold_sequence(r"D:\seq\SEQ010", "SEQ010",
                  r"D:\publish\SEQ010_manifest.yaml", r"D:\publish\layout")
```

`write_shot_table` reads each `shot` node's `shotName`, `sequenceStartFrame`,
`sequenceEndFrame` and `currentCamera`. It refuses to write when a node's scene
time differs from its sequencer time (`startFrame`/`endFrame` against the
sequence frames, or `scale` not 1), because every offset downstream assumes the
two are the same, and when a shot's camera is not a referenced asset (the table
needs its namespace). The camera prim is derived from the camera transform's DAG
path, namespace stripped and the rig's top node dropped; the camera shape under
the transform is appended so the result names a `UsdGeomCamera`, not its parent
Xform. Pass `camera_prims={"shot010": "CameraRig/ExportCam"}` for a rig where
this guess is wrong — a nested rig where the camera sits inside a scope the
function drops, for example.

`frame_range` is explicit because the publish script cannot be relied on to have
set the playback range. The layout export bakes every character's joints over the
whole sequence (baking follows the resolved `animation` flag), inside the usual
undo chunk: slower than a static export, and it raises when `restore_scene=True`
(the default) if Maya's undo queue is off.

`scaffold_sequence(seq_dir, seq_name, shot_table, layout_manifest, version=None)`
takes a table path or a `ShotTable`, and the layout export's manifest file or its
directory. It resolves every shot's camera before it writes anything, so a typo
in the table leaves the sequence as it was. Then it writes one layout version
(`/World` assets and cameras, plus `SequenceCamera`), the selector, the root,
every shot's layers, and last rebuilds the aggregator. Run it again for the next
version, as with `scaffold_shot`. If the layout export and the table disagree on
fps, the table wins with a warning.

The sequence layers' `upAxis` and `metersPerUnit` are read from the first layout
export file rather than hardcoded to Z. A Maya scene that exports Y-up produces
a Y-up sequence and per-shot layers that agree with the content.

### The Anim side

Anim opens a shot `.ma`, whose timeline starts at 0, and exports the same way
as ever:

```python
export_assets(r"D:\publish\anim\shot010", pipeline_step="animation")

from src.usd_pipeline.scaffold_sequence import shot_dir_for
from src.usd_pipeline.scaffold_shot import add_animation

add_animation(shot_dir_for(r"D:\seq\SEQ010", "shot010"), "shot010",
              manifest=r"D:\publish\anim\shot010")
```

`shot_dir_for(seq_dir, shot_name)` is `<seq_dir>/shots/<shot_name>`. The cache is
on the shot's local timeline and so is the shot, so there is no offset.
`Anim_v###` versioning, `set_representation` and `animation_versions` work as
described under "Building the shot". `add_animation` finishes by rebuilding the
sequence aggregator, so LO's view is current as soon as Anim publishes.

`rebuild_sequence_animation(seq_dir, seq_name)` is the one writer of
`SEQ010_animation.usda`. It is called for you, but you can run it alone after
editing the table or switching layout version from code.

### What the sequence view does with the caches

For every asset that has an `Anim_v###` selected in at least one shot, the
aggregator authors a Value Clip set on the asset's prim: one slot per shot in
table order, and one per gap. The slot of a shot with a cache plays Anim's cache;
every other slot plays LO's own layout export at the same sequence frames. An
asset with no cache in any shot gets no clips, and LO's blocking shows as it is.

```usda
over "World" {
    over "Characters" {
        over "Baron" (
            clips = {
                dictionary default = {
                    asset[] assetPaths = [
                        @./publish/anim/shot010/Baron.usd@,
                        @./publish/layout/Baron.usd@
                    ]
                    string primPath = "/Baron"
                    asset manifestAssetPath = @./clips/Baron.manifest.usda@
                    double2[] active = [(1001, 0), (1051, 1)]
                    double2[] times  = [(1001, 0), (1051, 50), (1051, 1051), (1121, 1121)]
                }
            }
        ) { }
    }
}
```

Here shot010 (1001 to 1050) has a cache and shot020 (1051 to 1120) does not.
Each slot authors two `times` entries, and consecutive slots both author one at
the same stage time, which is how USD says "jump". That lands the cut exactly on
the next shot's first frame, with no interpolation across it even at sub-frame
times.

**Why Value Clips and not offset sublayers.** Every shot's animation starts at 0
and the sequence does not, and a sublayered cache holds its last value forever,
so shot010's cache would override every later shot. A sublayer offset can move a
cache but cannot end it. Clips are the USD feature for exactly this: a per-asset
arc that maps stage time to clip time and switches at a boundary.

**Why an uncached shot points at LO's layout export.** A clip set has no inactive
interval. The first clip is active back to negative infinity, each runs until the
next begins and the last runs on forever, so a shot left out of the set would be
served by the neighbouring cache's held last frame. Pointing the slot at LO's own
export with an identity time mapping reproduces the payload's blocking exactly.
It is also why the layout export samples every frame for `Character` and `Prop`:
an attribute in the clip manifest composes from the active clip alone, and the
payload's value is not consulted when that clip has no samples for it. Where the
layout holds an attribute only as a default, the builder copies it into the
manifest as the default; anything still sampled in some slot files and missing
from others is a warning. `interpolateMissingClipValues` is never set, because
holding the neighbour's last value across the gap is exactly the frozen character
this exists to prevent.

**Why Camera and Environment never export from the animation step.** They are
owned by the layout layer, so the step's `asset_types` allowlist is
`[Character, Prop]` and the others are skipped with a notice. A camera change then
reaches every shot and the sequence on the next layout publish with nothing to
merge, and Anim can never override LO's set. The camera cannot be a clip, since
rigs have different prim names per shot and a clip set needs one `primPath`, so
the sequence view uses a camera baked into the layout content instead:
`/World/Camera/SequenceCamera`. For every frame of every shot it writes the
shot camera's world transform and lens attributes (`focalLength`, the apertures,
`clippingRange`), so looking through it while scrubbing shows the cuts. It is
rebaked with every layout version, so it cannot go stale. Each shot's own
`shotNNN_layout.usda` deactivates the other shots' cameras and `SequenceCamera`,
so Anim sees one camera.

### Mismatches are reported, not smoothed over

Every fallback warns with the shot, the asset and the numbers. Errors stop the
build: a bad camera before anything is written, a bad cache before the
aggregator and clip manifests are replaced, so the previous ones stay in place.

| Situation | Action |
|---|---|
| Cache length differs from the shot's | warn `"<shot>: <asset> cache is N frames, shot is M frames"`. The clip still attaches from `seq_start`, so a shorter cache holds its last frame and a longer one is cut at the shot's end. |
| Cache does not start at frame 0 | warn, naming the shot, the asset and the start frame. |
| Cache fps differs from the sequence's | warn `"<shot>: <asset> cache is X fps, sequence is Y fps"`. |
| Shot animation layer has an asset the selected layout no longer has | warn and skip it in the aggregator. |
| Shot animation layer selects an `Anim_v###` with no payload | warn and use the layout for that shot. |
| Shot is in the table but has no `shots/<shot>/` | scaffolded: `scaffold_sequence` writes every table shot's layers. |
| `shots/<shot>/` exists but the shot is not in the table | warn `"<shot> is on disk but not in the shot table"`; the files stay, and it is left out of the aggregator. |
| Frames between two shots belong to none | warn with the frame range; the gap still plays LO's layout. |
| Layout export fps differs from the table's | warn; the table wins. |
| An attribute sampled in some clip files but not others | warn naming the attribute and the file without samples. |
| Cache `defaultPrim` differs from the layout export's | error, naming both. |
| Cache file is missing | error. |
| Shot `camera` is not in the layout export | error. |
| `camera_prim` is not a `UsdGeomCamera` in the camera export | error, naming the shot and the path. |
| A shot name appears more than once in the table | error when the table is read. |
| Two shots overlap | error when the table is read. |

The warnings are `SequenceWarning`, a `UserWarning` subclass in `shot_table.py`,
so a tool can filter or promote them without touching every other warning in the
process:

```python
import warnings
from src.usd_pipeline.shot_table import SequenceWarning

with warnings.catch_warnings(record=True) as caught:
    warnings.simplefilter("always", SequenceWarning)
    scaffold_sequence(seq_dir, "SEQ010", table_path, manifest_dir)
for item in caught:
    if issubclass(item.category, SequenceWarning):
        print(item.message)
```

### Day to day

The three calls above are the whole Layout publish and the two the whole Anim
publish. What follows is what to run when something changes, and what to expect.

**Layout changes a shot's length.** Re-run the Layout publish exactly as the
first time. The new table carries the new `seq_start`/`seq_end`; the layout
export covers the new range; `scaffold_sequence` writes `layout_v002`, rewrites
every shot root's `endTimeCode` and offset in place, regenerates each shot's
camera layer, rebakes `SequenceCamera` and rebuilds the aggregator. Anim's
existing caches stay attached at the new frames. A cache whose length no longer
matches its shot is reported:

```
SequenceWarning: shot020: Baron cache is 70 frames, shot is 50 frames
```

The clip still plays from the shot's first frame (a shorter cache holds its
last pose, a longer one is cut), so the sequence scrubs; the warning is the
cue for Anim to re-export that shot. Nothing in `shot020_animation.usda`
changes, and when Anim re-publishes, `Anim_v002` replaces the warning.

**Layout adds or removes an asset.** Same re-publish. A new asset shows LO's
blocking in every shot and in the sequence until Anim exports it, and
`add_animation` attaches it like any other. An asset LO removed drops out of
the sequence view; a shot that still carries a cache for it warns:

```
SequenceWarning: shot010: animation layer has 'crate_01', which layout v002 does not
```

The shot's own view still composes that cache (the shot's animation layer
carries the payload); switch it to `Layout` with `set_representation` or leave
it until Anim re-exports.

**Layout changes a camera.** Same re-publish, nothing on the Anim side. Anim
never writes a camera opinion (the `animation` step's `asset_types` allowlist
is `[Character, Prop]`, and `add_animation` on a sequence shot skips `Camera`
and `Environments` with a notice), so the shot and the sequence both show the
new camera as soon as the layout version lands. If a shot's camera changes to
a different rig, only the table's `camera`/`camera_prim` row changes, and
`write_shot_table` derives that from the shot node for you.

**Anim re-publishes one shot.** The two Anim calls again. `add_animation`
takes each asset to its next `Anim_v###`, validates each cache against the
sequence's layout export before it saves anything (a cache whose root prim
does not match the layout's raises and leaves the shot untouched), then
rebuilds the aggregator so LO's view is current. One shot at a time, one
animator at a time, is the designed flow; two publishes of different shots
seconds apart are safe because the rebuild reads every shot's layer from disk
and replaces the aggregator atomically.

**Choosing what the sequence plays.** Per asset, per shot:

```python
from src.usd_pipeline.scaffold_shot import set_representation, animation_versions
from src.usd_pipeline.scaffold_sequence import shot_dir_for, rebuild_sequence_animation

shot = shot_dir_for(r"D:\seq\SEQ010", "shot010")
animation_versions(shot, "shot010")              # {'Baron': ['Anim_v001', 'Anim_v002']}
set_representation(shot, "shot010", "Baron", "Anim_v001")   # the older take
set_representation(shot, "shot010", "Baron", "Layout")      # LO's blocking again
```

Each switch rebuilds the aggregator. The same dropdown is on the asset prim in
usdview and Maya; after switching there by hand, run
`rebuild_sequence_animation(seq_dir, "SEQ010")` once so the sequence follows.

**Choosing the layout version.** `set_layout_version(seq_dir, "SEQ010", "v001")`
switches the sequence and every shot together (the shots sublayer the same
selector) and rebuilds the aggregator. See "Known limitations" before
switching back across a cut change.

**Reviewing.** Open `SEQ010.usda` in usdview or as a Maya USD proxy and look
through `/World/Camera/SequenceCamera`: it cuts from shot to shot and holds
each shot's lens and pose right up to the cut, including at sub-frame times.
To see LO's blocking alone, mute `SEQ010_animation.usda` in the layer stack
(usdview: Layer Stack panel, right-click the layer; Maya: the USD Layer Editor);
unmute to see every shot Anim has published. Per shot, open
`shots/shot010/shot010.usda`: the timeline runs from 0, one camera is active,
and the asset prims show whichever `Representation` the shot selects. Both
files are plain `usda`, so a diff after a re-publish shows exactly what moved.

**Inspecting without opening a stage.**

```python
from src.usd_pipeline.shot_table import read_shot_table
from src.usd_pipeline.scaffold_shot import layout_versions, sequence_for_shot

table = read_shot_table(r"D:\seq\SEQ010\SEQ010_manifest.yaml")
[(s.name, s.seq_start, s.seq_end, s.camera) for s in table.shots]
layout_versions(r"D:\seq\SEQ010", "SEQ010")           # ['v001', 'v002']
sequence_for_shot(shot, "shot010")                     # ('D:\\seq\\SEQ010', 'SEQ010')
```

`sequence_for_shot` is how `add_animation` tells a sequence shot from a
standalone one: it returns `None` for a shot built with `scaffold_shot` alone,
and that shot keeps the standalone behaviour (its own layout selector, the
manifest's frame range written to its root).

### Known limitations

The shot table is not stored per layout version, so `set_layout_version` back to
a version that was published under a different cut composes that version's baked
`SequenceCamera` with the current table's offsets. After a cut change,
re-publish rather than switching back. Each rebuild also re-reads every selected
cache, so `add_animation` on a large sequence takes seconds per cache.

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
      path_contains: ["/characters/", "/character/", "/chars/"]   # case-insensitive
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
  scaffold_sequence.py    sequence layers, shots on one timeline, SequenceCamera, aggregator (no Maya)
  sequence_clips.py       clip slots, times/active arrays, clip manifests (no Maya)
  shot_table.py           the shot table: model, YAML read/write, SequenceWarning (no Maya)
  maya_shot_table.py      write the shot table from the master scene's shot nodes (Maya)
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
- 45 tests fail and are expected to: `test_export_maya_to_usd.py` (19),
  `test_export_selection_bake.py` (15), `test_baking.py` (5), `test_config*`
  (4), `test_node_selection.py` (1), and
  `test_scaffold_shot.py::test_read_manifest_refuses_a_directory_holding_several_manifests`.
  The first 43 are the stale-fake and old-signature cases above, not regressions
  from the shot or sequence work. Two of the `test_export_selection_bake.py`
  cases (`test_prop_export_still_takes_the_whole_namespace`,
  `test_static_steps_do_not_bake`) started failing when the `layout` step began
  exporting animation: both call `export_asset(pipeline_step="layout")`, which
  now reaches the bake path the fake cannot run. The second should be retargeted
  to the `lighting` step, which is still static. The remaining two reflect
  deliberate behaviour changes whose tests were not updated: `types` is additive
  rather than a post-filter (`test_node_selection.py`), and `_manifest_path`
  picks the newest manifest when a directory holds several (`test_scaffold_shot.py`,
  which also leaves an unreachable error path / `IndexError` on an empty directory).
- The exporter and `maya_shot_table.py` are verified in a Maya session, not by
  pytest. The sequence modules (`shot_table`, `sequence_clips`,
  `scaffold_sequence`, `scaffold_shot`) compose real stages in
  `tests/test_scaffold_sequence.py`; run them alone with
  `uv run python -m pytest tests/test_scaffold_sequence.py tests/test_shot_table.py tests/test_sequence_clips.py tests/test_config_sequence.py tests/test_scaffold_shot.py`.
- Nothing writes the lighting layer yet — it is scaffolded empty and filled by
  hand. A `add_lighting` mirroring `add_animation` is the obvious next step.
