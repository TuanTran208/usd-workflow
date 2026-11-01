# Sequence Assembly: Layout Owns the Sequence, Anim Owns the Shot

## Purpose

Layout (LO) works on one Maya master scene that holds a whole sequence: every
shot's blocking and one camera per shot, laid along a continuous sequence
timeline driven by shot nodes. Publishing splits that master into one `.ma`
per shot. Animation (Anim) opens a shot `.ma`, whose timeline always starts at
frame 0, and animates characters and props there. Anim does not touch cameras,
sets or audio.

USD is not where either team works. It is the export that lets the result be
reviewed and assembled. The assembly we need:

- LO opens `SEQ010.usda` and scrubs the whole sequence. Any shot Anim has
  exported shows Anim's cache; any shot they have not shows LO's blocking.
  The camera cuts from shot to shot.
- Anim's shot `.usda` shows LO's set, blocking and camera for that shot on the
  shot's local timeline, with Anim's cache on top.

The current code scaffolds standalone shots (`scaffold_shot.py`). It has no
notion of a sequence, so when LO re-publishes nothing propagates. This design
adds the sequence level so that three events need nothing more than a
re-publish from LO and a rebuild:

1. **LO changes a shot's length.** Every shot's time offset and the sequence's
   clip mapping are recomputed. Existing Anim caches stay attached, and a cache
   whose length no longer matches its shot is reported, not silently stretched
   or clipped.
2. **LO adds or removes assets.** New assets appear as blocking everywhere
   until Anim exports them. Caches for assets LO removed are reported and
   dropped from the sequence view.
3. **LO changes a camera.** Cameras are owned by the layout layer only. Anim
   never exports them, so a camera change reaches every shot and the sequence
   on the next layout publish with nothing to merge.

## Goals

- One `sequence_layout` file, published by LO, is the weakest layer of every
  shot and of the sequence. There is exactly one copy of LO's truth.
- The sequence view is rebuilt from the shots mechanically. No one edits the
  aggregator by hand.
- Shots stay on a local 0-based timeline. Anim's export workflow and its
  `Anim_v###` versioning are unchanged.
- Every mismatch that would otherwise show up as "the character is frozen" or
  "the cache is missing" is reported with names and frame numbers at build time.

## Non-Goals

- Pushing LO's changes back into Anim's working `shot010.ma` (frame range,
  added assets). That is the Maya handoff and is a later project. This work
  only has to make the USD side correct and informative.
- The Layout publish script itself (QC, splitting the master into per-shot
  `.ma`, exporting `camera.ma`). It belongs to the Layout team and this repo
  cannot see it. We provide functions for it to call.
- Hand-authored per-shot layout overrides. An artist can still insert their
  own sublayer into a shot root; the root preserves foreign sublayers as
  today.
- Pinning a shot to an older layout version than the sequence selects.
- Lighting workflow, audio, the FBX and Omniverse converters.
- A single camera prim driven by Value Clips. Camera rigs have different prim
  names per shot, which clips cannot bridge; the sequence camera is baked
  instead (below).
- Supporting shots that overlap on the sequence timeline. That is a QC error
  in LO's master and the manifest reader rejects it.

## Anti-Goals (would make this a failure even if it works)

- Anim's export silently overriding LO's camera or set in the sequence view.
- A shot whose length changed showing Anim's old cache stretched, frozen on its
  last frame, or offset by a few frames without any message.
- A sequence view that is wrong but loads quietly. Every fallback here must
  warn.

## Constraints

- Everything outside the two Maya entry points runs with `pxr` only, on a farm
  or a plain Python prompt, as `scaffold_shot.py` does today. Maya code is
  verified in Maya; `pxr` code is verified with pytest.
- Paths inside layers are relative where possible, absolute across drives, as
  `_as_asset_path` does today.
- LO and Anim export the same assets from the same rig with the same
  namespaces, so both sides produce the same `rootPrim` (the namespace) and the
  same prim hierarchy underneath. The user confirmed this holds in theory; the
  build must verify it and fail loudly when it does not, because every clip
  depends on it.
- Anim's shot timeline is `0 .. (seq_end - seq_start)`, inclusive, for a shot
  that spans `seq_start .. seq_end` inclusive on the sequence timeline.

## The structure

```
SEQ010/
  SEQ010.usda                       LO opens this.  subLayers, strongest first:
                                      ./SEQ010_lighting.usda
                                      ./SEQ010_animation.usda
                                      ./SEQ010_layout.usda
                                    defaultPrim World, time = whole sequence
  SEQ010_manifest.yaml              the shot table. Source of truth for timing.
  SEQ010_layout.usda                layoutVersion selector (as today)
  layout/SEQ010_layout_v001.usda    one layout version: assets, cameras,
                                    the baked SequenceCamera
  SEQ010_animation.usda             GENERATED aggregator: Value Clips per asset
  clips/<asset>.manifest.usda       GENERATED clip manifests
  SEQ010_lighting.usda              empty, never cleared

  shots/shot010/
    shot010.usda                    Anim opens this.  subLayers, strongest first:
                                      ./shot010_lighting.usda
                                      ./shot010_animation.usda
                                      ./shot010_layout.usda
                                      ../../SEQ010_layout.usda (offset = -seq_start)
                                    defaultPrim World, time 0 .. seq_end-seq_start
    shot010_animation.usda          Anim_v### variants, as add_animation writes today
    shot010_layout.usda             GENERATED: deactivates other shots' cameras
    shot010_lighting.usda           empty, never cleared
```

Index 0 of `subLayers` is strongest; the last entry is weakest. The sequence
layout sits last in both stacks on purpose.

### Root prim

The root prim is `/World` for the sequence and for every shot, replacing
`/Shot`. A shot sublayers the sequence layout directly, so both must agree on
every prim path. Scopes under it stay as today: `Characters`, `Props`,
`Environments`, `Camera`, `Lighting`, plus any pluralised asset type.

Existing standalone shots scaffolded under `/Shot` are demo data and are
re-scaffolded. Existing tests that assert `/Shot` are updated to `/World`.

### The shot table (`SEQ010_manifest.yaml`)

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

- Written from Maya by a small function that walks the master scene's shot
  nodes (`sequenceStartFrame`, `sequenceEndFrame`, `currentCamera`, the shot
  name). The Layout team owns the publish script that QCs the master, splits
  it into per-shot `.ma` files and exports `camera.ma`; this repo has no access
  to it. This repo therefore ships the two Maya-side pieces as plain functions
  the Layout team's script calls at the end of its publish: write the table,
  then run the layout export. They do not depend on that script having set
  anything up. The `camera` value is the camera's namespace spelled exactly as the
  layout export manifest records that asset's `namespace`, so it resolves to
  the prim `/World/Camera/<camera>`.
- `camera_prim` is the path, relative to the camera export's root prim, of the
  `UsdGeomCamera` the shot looks through. A camera rig export carries more
  than one camera prim (the real `CameraPilot` export has a control shape and
  an `ExportCam`), so "first found" would bake the wrong lens. The table writer
  derives it from the shot node's `currentCamera`: the camera shape's DAG path
  with the namespace stripped and `|` turned into `/`. A `camera_prim` that
  does not resolve to a `UsdGeomCamera` is an error naming the shot and the
  path. (My call, after the reviewer found two camera prims in one export.)
- Small enough to write by hand, like the export manifest.
- Validation on read: shots sorted by `seq_start`; `seq_end >= seq_start`;
  no two shots overlap (error). The user states that LO's shots are always
  contiguous and that Maya scene time in the master equals sequencer time
  (the scene runs over the total length of the shots). So a gap between two
  shots is a warning, not an error: it is filled with a layout slot in the
  aggregator so the sequence still scrubs, and LO is told which frames nobody
  owns. The table writer also asserts, per shot node, that `startFrame ==
  sequenceStartFrame` and `scale == 1`, and refuses to write a table when
  that does not hold, because every offset below assumes it.
- `fps` is required and is the sequence's frame rate.

### Layout export changes (Maya side)

- The `layout` pipeline step exports with `animation=1` over the sequence
  range so that blocking and camera motion travel into USD. For `Character`
  and `Prop` it also turns `staticSingleSample` off (see "Attribute coverage"
  under the aggregator); Camera and Environment keep it on.
  Side effect to accept: baking triggers off the resolved `animation` flag, so
  LO's publish now bakes every character's joints over the whole sequence,
  inside the usual undo chunk. It is correct (the cache and the blocking then
  sample the same joints) but slower, and it raises if Maya's undo queue is
  off. The range is the
  sequence range from the shot table (first `seq_start` to last `seq_end`),
  not Maya's playback range: the Layout team's publish script cannot be relied
  on to set the playback range, so the layout export takes the range
  explicitly (the table writer returns it, or the export reads the table; the
  builder's call). The layout export manifest records that range as
  `frame_range`.
- The `animation` pipeline step gains an allowlist of asset types it exports:
  `Character` and `Prop`. Camera and Environment are skipped with a notice.
  This is the mechanism that keeps Anim from ever overriding LO's camera or
  set. Config shape is the builder's call; the behaviour is not.

### One layout version (`layout/SEQ010_layout_v###.usda`)

As `_write_layout_content` does today, with the sequence's time range: every
asset from the layout export manifest becomes `/World/<Category>/<asset>` with
a `Representation` variant set holding `Layout`, which payloads LO's export.
Shot cameras land under `/World/Camera/<camera>` the same way.

One change to today's code: the asset prim is defined **without a type**
(`stage.DefinePrim(path)`, not `UsdGeom.Xform.Define`). The layout content is
stronger than the payload, so `Xform` authored there wins over the export's
`def SkelRoot`, and UsdSkel only skins beneath a `SkelRoot`: today's characters
compose in bind pose. A typeless `def` lets the payload supply the type. The
reviewer found this; it is a fix to existing behaviour and is in scope.

Plus one generated prim, `/World/Camera/SequenceCamera`, a `UsdGeomCamera`
with baked time samples over the whole sequence. For each shot in the table, the
builder opens that shot's camera export, takes the `UsdGeomCamera` at
`camera_prim` under the export's root prim, and for each frame in `seq_start .. seq_end` writes the camera's world transform
(as a single `xformOp:transform`) and its lens attributes (`focalLength`,
`horizontalAperture`, `verticalAperture`, `clippingRange`, and the aperture
offsets if present) onto `SequenceCamera`. At a shot boundary the samples jump;
there is no interpolation across the cut because each frame is authored.
Looking through `SequenceCamera` while scrubbing the sequence shows the cuts.

Why baked rather than referenced or clipped: this is my call. Each shot's camera
export has a different root prim name, and Value Clips need one `primPath`
shared by all clip files. Baking is a few hundred samples per sequence and is
regenerated with every layout version, so it cannot go stale.

A shot in the table whose `camera` names an asset not in the layout export is
an error naming both.

### The shot's generated layout layer (`shot010_layout.usda`)

Rewritten on every sequence scaffold. It carries only what the shot table
implies: an `over` on every camera prim in the layout that is not this shot's
camera, including `SequenceCamera`, with `active = false`. Anim opens a shot
and sees exactly one camera, which mirrors what the `.ma` publish does by
deleting the other cameras.

### The shot root (`shot010.usda`)

`defaultPrim = World`, `startTimeCode = 0`, `endTimeCode = seq_end - seq_start`,
fps from the table. Sublayers as drawn above. The last sublayer is the
sequence's layout selector with a layer offset of `-seq_start`, so LO's
blocking and camera for frame 1051 appear at the shot's frame 0. The layer
offset propagates through the selector's variant payload into the layout
content and its asset payloads, so nothing inside has to know about it.

Re-scaffolding rewrites the time range and the sequence sublayer's offset in
place. Foreign sublayers an artist inserted are preserved, as `_write_root`
preserves them today; the generated entries are found by path and updated
rather than re-inserted.

### The shot's animation layer (`shot010_animation.usda`)

Unchanged in form: `add_animation` writes an `over` on the asset prim, adds
`Anim_v###` to the `Representation` set, selects it, and payloads the cache
inside the variant. The cache is on the shot's local timeline and so is the
shot, so there is no offset. `set_representation`, `animation_versions` and
version rules are unchanged.

Two adjustments:

- The asset-name check resolves against the sequence's selected layout version
  rather than a per-shot selector, because the shot has none. The shot finds
  its sequence through the `../../SEQ010_layout.usda` sublayer in its root.
- The animation export manifest's `frame_range` no longer overwrites the root's
  time range. The shot's range is the shot table's. Instead it is compared to
  `seq_end - seq_start` and a mismatch warns with both numbers (see "Mismatch
  rules").

After writing, `add_animation` rebuilds the sequence aggregator for the shot's
sequence, so LO's view is current the moment Anim publishes.

### The aggregator (`SEQ010_animation.usda`)

Generated from the shot table and the shots' animation layers. Never edited by
hand; rebuilt in full every time. For each asset prim in the selected layout
version that has an `Anim_v###` selected in at least one shot's animation
layer, author an `over` with a Value Clip set named `default`:

- **One clip slot per shot, in table order,** and one slot per gap between
  shots. A slot's asset path is:
  - the cache payloaded by the `Anim_v###` the shot's animation layer currently
    selects for that asset, if any;
  - otherwise LO's layout export for that asset (the `Layout` variant's payload
    in the layout content). Gaps always use this.
- **`primPath`** is the asset's root prim inside the files, read from the
  layout export's `defaultPrim`. Every cache in the slots must have the same
  `defaultPrim`; a different one is an error naming the shot, the asset and
  both prim names, because the clip would otherwise compose to nothing.
- **`active`**: `(slot_start, slot_index)` for each slot.
- **`times`**: two entries per slot, with jump discontinuities at slot
  boundaries. For a cache slot spanning `s .. e` inclusive on the sequence:
  `(s, 0)` and `(e + 1, e + 1 - s)`. For a layout slot: `(s, s)` and
  `(e + 1, e + 1)`. Consecutive slots both author an entry at the same stage
  time, which is how USD represents a jump. This makes fractional frames inside
  a shot map linearly and the cut land exactly on the next shot's first frame.
  Do not author `(e, local_e)` followed by `(e + 1, 0)`: that interpolates the
  time mapping across the cut and samples the wrong frame on sub-frame times.
- **`manifestAssetPath`**: `clips/<asset>.manifest.usda`, generated with
  `Usd.ClipsAPI.GenerateClipManifestFromLayers` over all the slot files. Without
  it USD opens every clip file on load to discover animated attributes, which is
  what makes scrubbing stutter.
- **Attribute coverage.** An attribute listed in the manifest composes from the
  active clip only. If that clip file has no samples for it, the composed value
  is *none*: the payload's default is not consulted (verified by the reviewer,
  see "Already verified"). So every attribute any slot samples must be sampled,
  or defaulted in the manifest, for every slot. Three measures, in order:
  1. The layout export for `Character` and `Prop` uses `staticSingleSample=0`,
     like the animation export. Both files then sample the same set of
     attributes, so a cache slot and a layout slot cover each other. (My call;
     it trades layout file size for correctness, and only on the asset types
     that carry clips.)
  2. For every manifest attribute, the builder authors the manifest default
     from the layout export's default when the layout export has one and no
     samples. This covers an attribute a cache samples but LO's export holds
     static.
  3. After both, any attribute still sampled in some slot files and absent
     from others is a warning naming the asset, the attribute and the slots
     without it. It is not an error: the sequence still loads and the gap is
     visible, which is the anti-goal's bar.
  `interpolateMissingClipValues` is never set: it holds the neighbouring
  clip's last value across the gap, which is exactly the frozen character the
  anti-goals forbid.
- An asset with no `Anim_v###` selected in any shot gets no clips at all, so
  the payload's blocking shows as-is.

Why clips and not sublayers with offsets: the user's shots all start at 0 and
the sequence does not, and a sublayered cache holds its last value forever,
overriding every later shot. Clips are the USD feature for exactly this. Why a
layout slot instead of leaving an interval empty: a clip set has no inactive
interval. The first clip is active back to negative infinity and the last to
positive infinity, so an interval with no cache would still be served by the
neighbouring cache's held frame. Pointing it at LO's own export with an
identity time mapping reproduces the payload's blocking exactly.

Clip values behave as time samples authored at the aggregator's position in
the layer stack: weaker than an opinion in the lighting layer above it,
stronger than the layout selector below it and than the payload.
That is what lets the cache beat the blocking without any variant switch at
the sequence level. The payload still has to load because clips supply only
attribute values; the prim hierarchy comes from LO's export, which matches the
cache's by the constraint above.

Example for one asset across two shots, shot010 at 1001..1050 with a cache and
shot020 at 1051..1120 without:

```usda
over "Baron_Baron_Rig_MASTER" (
    clips = {
        dictionary default = {
            asset[] assetPaths = [
                @./shots/shot010/publish/anim/Baron_Baron_Rig_MASTER.usd@,
                @./publish/layout/Baron_Baron_Rig_MASTER.usd@
            ]
            string primPath = "/Baron_Baron_Rig_MASTER"
            asset manifestAssetPath = @./clips/Baron_Baron_Rig_MASTER.manifest.usda@
            double2[] active = [(1001, 0), (1051, 1)]
            double2[] times  = [(1001, 0), (1051, 50), (1051, 1051), (1121, 1121)]
        }
    }
) { }
```

### Mismatch rules

All reported at rebuild time with the shot, the asset and the numbers. None
stop the build unless marked error.

| Situation | Action |
|---|---|
| Cache `endTimeCode` differs from `seq_end - seq_start` | warn: "cache is N frames, shot is M frames". Clip still attached from `seq_start`; a shorter cache holds its last frame, a longer one is cut. |
| Shot animation layer has an asset the selected layout no longer has | warn and skip it in the aggregator. |
| Shot table names a shot with no `shots/<shot>/` on disk | scaffold it (first publish does this for every shot). |
| `shots/<shot>/` exists but the shot is no longer in the table | warn; leave the files, exclude from the aggregator. |
| Cache `defaultPrim` differs from the layout export's | error, naming both. |
| Shot `camera` not in the layout export | error. |
| Two shots overlap on the sequence timeline | error at manifest read. |
| `camera_prim` does not resolve to a `UsdGeomCamera` in the camera export | error. |

### Walking the three events

**LO shortens shot020 from 70 to 50 frames.** LO re-publishes: new layout
export over the new sequence range, new shot table (shot030 now starts 20
frames earlier). `scaffold_sequence` writes `layout_v002`, rewrites every shot
root's `endTimeCode` and offset, regenerates each shot's camera layer,
re-bakes `SequenceCamera`, rebuilds the aggregator. Shot020's existing
`Anim_v001` cache is 70 frames long; the rebuild warns "shot020:
Baron_Baron_Rig_MASTER cache is 70 frames, shot is 50 frames" and attaches it
cut at 50. Nothing in `shot020_animation.usda` changes. When Anim re-exports,
`Anim_v002` replaces the warning.

**LO adds a prop and removes a crate.** `layout_v002` has the prop and not the
crate. Every shot sees the prop as blocking through the sequence sublayer. The
rebuild warns that shot010's animation layer has a cache for the crate the
layout no longer has, and leaves it out. Anim exports the prop when ready and
`add_animation` attaches it.

**LO re-frames shot010's camera.** LO re-publishes; the camera export is new,
`SequenceCamera` is re-baked. Anim's shot never carried a camera opinion, so
the shot and the sequence both show the new camera. No merge, no warning.

### Public API

Names are the builder's; the operations are not.

| Operation | Runs in | Does |
|---|---|---|
| write the shot table from the master scene | Maya | walks shot nodes, checks scene time equals sequencer time, writes `SEQ010_manifest.yaml`, returns the sequence range |
| layout export over an explicit range | Maya | `export_assets(..., pipeline_step="layout", frame_range=...)`, so the Layout team's script does not have to set the playback range |
| `scaffold_sequence(seq_dir, seq_name, shot_table, layout_manifest, version=None)` | pxr | writes one layout version (assets, cameras, `SequenceCamera`), the selector, empty lighting, the root; scaffolds or refreshes every shot in the table; rebuilds the aggregator |
| `add_animation(shot_dir, shot_name, manifest=...)` | pxr | as today, then rebuilds the owning sequence's aggregator |
| `rebuild_sequence_animation(seq_dir, seq_name)` | pxr | regenerates the aggregator and clip manifests from the table and the shots; the only writer of `SEQ010_animation.usda` |

The rebuild reads every shot's animation layer from disk and writes the
aggregator and each clip manifest to a temporary file beside the target,
then replaces the target in one `os.replace`. Two animators publishing at
once therefore cannot leave a half-written file, and whichever rebuild runs
last sees both caches because it reads them from disk. A lock is not added.
(My call; the reviewer raised the race.)
| `set_representation`, `animation_versions`, `set_layout_version`, `layout_versions` | pxr | unchanged in meaning; `set_representation` also triggers a rebuild |

The existing standalone `scaffold_shot` keeps working for a shot with no
sequence and is not extended.

## Left to the builder

- Module split (a new `scaffold_sequence.py` beside `scaffold_shot.py` is the
  obvious shape, sharing the path, layer and asset-prim helpers).
- How the shot discovers its sequence: reading the `../../<seq>_layout.usda`
  sublayer out of its root is sufficient; a sidecar is also acceptable.
- The config shape for the animation step's asset-type allowlist.
- Whether gap slots and adjacent identical layout slots are merged into one
  slot. Either composes the same.
- Exact warning and error wording, beyond carrying the names and numbers above.
- Where exported files live. The scaffold payloads whatever paths the export
  manifests record, as today.

## Already verified (throwaway spike, pxr 0.26.8 in the project venv)

A two-slot clip set over a payloaded asset, built exactly as the aggregator
section describes, behaved as the document claims:

- Inside the cached shot the composed attribute returned the cache's value,
  not the payload's blocking. Clips beat the payload with no variant switch.
- `times` with two entries at the cut (`(1051, 50)` then `(1051, 1051)`)
  gave the cache's last frame at 1050.99 and the layout's frame 1051 at
  1051.0, with no interpolation across the cut.
- An attribute that exists only in the layout export, with no entry in the clip
  manifest, still composed from the payload.
- A shot root sublayering the sequence layout with `offset = -1051` showed the
  sequence's frame 1051 at the shot's frame 0, through the selector's variant
  payload and the asset payload.
- `Usd.ClipsAPI.GenerateClipManifestFromLayers` produced the manifest from the
  slot layers directly.

The reviewer's own spike on the same structure added:

- A manifest attribute with no samples in the active clip composes to *none*,
  not to the payload's default. A manifest default fixes it with one value for
  every uncovered slot. `interpolateMissingClipValues=true` holds the
  neighbouring clip's last frame instead.
- `GenerateClipManifestFromLayers` lists only attributes that have samples in
  at least one slot file; attributes sampled nowhere stay out of the manifest
  and do fall through to the payload.
- An opinion in a sublayer stronger than the aggregator beats the clips; one
  in a weaker sublayer loses to them.
- Writing value blocks for missing clip values (the instance-method form of
  manifest generation) does not help: the result is still none.

The spikes are not kept; the pytest in the next section re-proves the same
points on the real code. Note `Sdf.AssetPathArray`, not `Vt.AssetPathArray`,
is the type `SetClipAssetPaths` takes.

## Verification the builder owes

- pytest, with `pxr`: a two-shot sequence built from hand-written manifests
  and tiny hand-written asset files with time samples. Assert the composed
  sequence stage returns the cache's value inside the cached shot, the
  blocking value in the uncached shot and in a gap, and the cut at exactly
  `seq_start` of the second shot including a sub-frame time just before it.
  Assert the shot stage shows the sequence's frame `seq_start` at frame 0 and
  only its own camera active.
- The mismatch table, one test per row.
- In usdview, on real exports: a character that is static in LO's blocking but
  animated in the cache must show blocking in the uncached shot and the cache
  in the cached one, skinned (so the `SkelRoot` type survives). This exercises
  the three coverage measures above on real translator output.
- pytest: an attribute sampled in the cache and static in the layout export
  composes to the layout's value in the uncached shot (measure 2), and an
  attribute still uncovered after both measures produces the warning
  (measure 3).
- Maya: the shot table writer against the master scene, and an animation export
  that skips Camera and Environment with a notice.
