# Sequence Assembly Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a sequence level above the shot: LO's layout is the weakest layer of every shot and of the sequence, shots run on a local 0-based timeline through a layer offset, and a generated Value Clips layer lets LO scrub every shot's animation on the sequence timeline.

**Architecture:** Three new pure-`pxr` modules beside `scaffold_shot.py`: `shot_table.py` (the shot timing table, YAML), `sequence_clips.py` (clip slot math and clip manifests with attribute coverage), `scaffold_sequence.py` (sequence layers, per-shot roots with offsets, camera layers, the `SequenceCamera` bake, the aggregator rebuild). `scaffold_shot.py` moves to `/World`, stops forcing `Xform` on asset prims, and its `add_animation` / `set_representation` / `set_layout_version` learn to find their sequence and trigger a rebuild. Maya side: a shot-table writer, an explicit `frame_range` on the exporters, and a per-step asset-type allowlist in the config.

**Tech Stack:** Python 3.10, `usd-core` 26.8 (`pxr`), PyYAML, pytest. Maya 2024+ `maya.cmds` only in `export_maya_to_usd.py` and the new `maya_shot_table.py`.

**Spec:** `docs/superpowers/specs/2026-10-31-sequence-assembly-design.md`

## Global Constraints

- Only `export_maya_to_usd.py`, `node_selection.py`, `baking.py` and the new `maya_shot_table.py` import `maya.cmds`. Everything else imports `pxr` only and runs from a plain prompt.
- Maya-touching code is verified by Tuan in a Maya session, not by pytest. For those tasks the verification step is `py_compile` plus a script-editor snippet. Pure-`pxr` and config code gets a targeted pytest run on the test file the task names. Do not run the full suite as a gate: 43 tests fail on this branch already (rotted `cmds` fakes, plus `test_read_manifest_refuses_a_directory_holding_several_manifests` from in-flight WIP). A task regresses only if a test that passed before it fails after it.
- The root prim is `/World` for sequences and shots. `/Shot` is gone.
- `subLayers` index 0 is strongest; the sequence layout selector is always the last (weakest) generated entry.
- A shot that spans `seq_start .. seq_end` inclusive runs locally over `0 .. seq_end - seq_start` inclusive; its frame count is `seq_end - seq_start + 1`.
- Clip `times` use the jump form: for a slot `s .. e` with file-local start `L`, author `(s, L)` and `(e + 1, L + e + 1 - s)`. Never author `(e, ...)` then `(e + 1, ...)`.
- `interpolateMissingClipValues` is never set.
- `Sdf.AssetPathArray`, not `Vt.AssetPathArray`, is what `SetClipAssetPaths` takes.
- Shot lighting and animation layers are created if absent and never cleared. The sequence aggregator and clip manifests are generated in full every rebuild and written through a temp file plus `os.replace`.
- Layer paths are written with `scaffold_shot._as_asset_path` (relative where possible, absolute across drives).
- Warnings go through `shot_table.warn()` which raises a `SequenceWarning` (a `UserWarning` subclass) via `warnings.warn`, so tests pin them with `pytest.warns(SequenceWarning, match=...)`. Errors are `ValueError` with the names and numbers the spec's mismatch table lists.
- The working tree carries uncommitted WIP on this branch. Each task's commit step `git add`s only the files that task names. Never `git add -A`.
- Commit messages end with `Co-Authored-By: Claude Fable 5.1 <noreply@anthropic.com>`.

## Review Focus

- A cache whose `startTimeCode` is not 0 (Anim exported 1..88): the mapping assumes local frame 0 at `seq_start`, so the whole shot is off by one. Expected: a warning naming the shot, the asset and the start frame. Test in Task 7.
- The shot table's `fps` differs from the layout export manifest's `fps`: the sequence silently plays at the wrong rate. Expected: a warning with both numbers; the table wins. Test in Task 5.
- An artist inserted their own sublayer into a shot root; LO re-publishes with a new shot length. Expected: the foreign sublayer survives and the sequence layout entry's offset is updated in place. Test in Task 6.
- Anim switches an asset back to `Layout` with `set_representation` after a cache was attached. Expected: the aggregator drops that shot's cache slot and the sequence shows blocking there. Test in Task 8.
- LO switches the sequence to an older layout version that lacks an asset a shot has animated. Expected: the aggregator is rebuilt on the switch and warns about the orphaned cache instead of pointing a clip at a prim that no longer exists. Test in Task 8.

---

### Task 1: `/World` root and typeless asset prims in `scaffold_shot.py`

**Files:**
- Modify: `src/usd_pipeline/scaffold_shot.py` (`SHOT_PATH`, `_write_layout_content`, docstrings)
- Modify: `tests/test_scaffold_shot.py` (every `/Shot` and `"Shot"`)

**Interfaces:**
- Produces: `ROOT_PATH = "/World"` (keep `SHOT_PATH = ROOT_PATH` as an alias for one release). `_write_layout_content` defines asset prims with `stage.DefinePrim(path)`.

- [ ] **Step 1: Update the existing tests to `/World`**

Replace every `/Shot/` with `/World/` and `defaultPrim == "Shot"` with `defaultPrim == "World"` in `tests/test_scaffold_shot.py`. Then add:

```python
def test_the_asset_prim_takes_its_type_from_the_payload():
    """A `def Xform` in the layout would beat the export's SkelRoot and leave
    a character unskinned, so the layout authors no type of its own."""
    with tempfile.TemporaryDirectory() as temp_dir:
        path = os.path.join(temp_dir, "publish", "Kena_001.usda")
        os.makedirs(os.path.dirname(path))
        stage = Usd.Stage.CreateNew(path)
        prim = stage.DefinePrim("/Asset", "SkelRoot")
        stage.SetDefaultPrim(prim)
        stage.GetRootLayer().Save()
        shot_dir = os.path.join(temp_dir, "shot_030")
        root = scaffold_shot(shot_dir, "shot_030",
                             assets=[ShotAsset("Kena_001", path, "Characters")])

        composed = Usd.Stage.Open(root).GetPrimAtPath("/World/Characters/Kena_001")
        assert composed.GetTypeName() == "SkelRoot"
        content = Sdf.Layer.FindOrOpen(
            os.path.join(shot_dir, "layout", "shot_030_layout_v001.usda"))
        assert content.GetPrimAtPath("/World/Characters/Kena_001").typeName == ""
```

- [ ] **Step 2: Run the file, confirm the new test and the `/World` assertions fail**

Run: `.venv/Scripts/python.exe -m pytest tests/test_scaffold_shot.py -q`
Expected: most tests FAIL on `/World` paths; the new test fails on `typeName`.

- [ ] **Step 3: Implement**

In `scaffold_shot.py`: `ROOT_PATH = "/World"`, `SHOT_PATH = ROOT_PATH`; in `_write_layout_content` replace `UsdGeom.Xform.Define(stage, path).GetPrim()` with `stage.DefinePrim(path)`. Update the module docstring's layer diagram to `/World`.

- [ ] **Step 4: Run the file**

Run: `.venv/Scripts/python.exe -m pytest tests/test_scaffold_shot.py -q`
Expected: all pass except `test_read_manifest_refuses_a_directory_holding_several_manifests` (pre-existing).

- [ ] **Step 5: Commit**

```bash
git add src/usd_pipeline/scaffold_shot.py tests/test_scaffold_shot.py
git commit -m "refactor(scaffold): root prim is /World; asset prims take their type from the payload"
```

---

### Task 2: The shot table (`shot_table.py`)

**Files:**
- Create: `src/usd_pipeline/shot_table.py`
- Test: `tests/test_shot_table.py`

**Interfaces:**
- Produces:
  ```python
  class SequenceWarning(UserWarning): ...
  def warn(message: str) -> None            # warnings.warn(message, SequenceWarning, stacklevel=2)

  @dataclass
  class ShotEntry:
      name: str; seq_start: int; seq_end: int; camera: str; camera_prim: str
      @property local_end -> int            # seq_end - seq_start
      @property frame_count -> int          # local_end + 1

  @dataclass
  class ShotTable:
      sequence: str; fps: float; shots: List[ShotEntry]
      @property start -> int                # shots[0].seq_start
      @property end -> int                  # shots[-1].seq_end
      def shot(self, name: str) -> ShotEntry   # ValueError listing known names

  SHOT_TABLE_SUFFIX = "_manifest.yaml"
  def shot_table_path(seq_dir: str, seq_name: str) -> str   # <seq_dir>/<seq_name>_manifest.yaml
  def validate(table: ShotTable) -> None
  def read_shot_table(path: str) -> ShotTable               # validates
  def write_shot_table(path: str, table: ShotTable) -> str  # validates, YAML `version: 1`
  ```

- [ ] **Step 1: Write the failing tests**

```python
import pytest, yaml
from src.usd_pipeline.shot_table import (ShotEntry, ShotTable, SequenceWarning,
                                         read_shot_table, validate, write_shot_table)

def _entry(name, start, end, camera="CamA"):
    return ShotEntry(name, start, end, camera, "ExportCam")

def test_round_trips_through_yaml(tmp_path):
    table = ShotTable("SEQ010", 30.0, [_entry("shot010", 1001, 1050), _entry("shot020", 1051, 1120)])
    path = write_shot_table(str(tmp_path / "SEQ010_manifest.yaml"), table)
    assert yaml.safe_load(open(path, encoding="utf-8"))["version"] == 1
    assert read_shot_table(path) == table

def test_shots_are_sorted_by_sequence_start(tmp_path):
    table = ShotTable("SEQ010", 30.0, [_entry("shot020", 1051, 1120), _entry("shot010", 1001, 1050)])
    assert [s.name for s in read_shot_table(write_shot_table(str(tmp_path / "t.yaml"), table)).shots] == ["shot010", "shot020"]

def test_overlapping_shots_are_an_error(tmp_path):
    with pytest.raises(ValueError, match="shot010.*shot020"):
        write_shot_table(str(tmp_path / "t.yaml"),
                         ShotTable("SEQ010", 30.0, [_entry("shot010", 1001, 1060), _entry("shot020", 1051, 1120)]))

def test_a_gap_between_shots_warns_but_loads(tmp_path):
    table = ShotTable("SEQ010", 30.0, [_entry("shot010", 1001, 1050), _entry("shot020", 1061, 1120)])
    with pytest.warns(SequenceWarning, match="1051.*1060"):
        write_shot_table(str(tmp_path / "t.yaml"), table)

def test_end_before_start_is_an_error():
    with pytest.raises(ValueError, match="shot010"):
        validate(ShotTable("SEQ010", 30.0, [_entry("shot010", 1050, 1001)]))

def test_missing_fps_or_camera_prim_is_an_error(tmp_path):
    path = tmp_path / "t.yaml"
    path.write_text(yaml.safe_dump({"version": 1, "sequence": "SEQ010", "shots": [
        {"name": "shot010", "seq_start": 1001, "seq_end": 1050, "camera": "CamA", "camera_prim": "ExportCam"}]}))
    with pytest.raises(ValueError, match="fps"):
        read_shot_table(str(path))

def test_local_timeline_and_frame_count():
    shot = _entry("shot020", 1051, 1120)
    assert (shot.local_end, shot.frame_count) == (69, 70)
    table = ShotTable("SEQ010", 30.0, [_entry("shot010", 1001, 1050), shot])
    assert (table.start, table.end) == (1001, 1120)
    with pytest.raises(ValueError, match="shot010, shot020"):
        table.shot("shot030")
```

- [ ] **Step 2: Run, confirm import failure**

Run: `.venv/Scripts/python.exe -m pytest tests/test_shot_table.py -q`
Expected: FAIL, `ModuleNotFoundError`.

- [ ] **Step 3: Implement `shot_table.py`**

`validate` order: non-empty shots; each `seq_end >= seq_start` (error names the shot); sort `shots` in place by `seq_start`; adjacent pairs: `next.seq_start <= prev.seq_end` is an error naming both; `next.seq_start > prev.seq_end + 1` warns `"frames {prev.seq_end + 1}..{next.seq_start - 1} belong to no shot"`; `fps` falsy is an error. `read_shot_table` maps a missing key to `ValueError` naming the key. Entries are coerced to `int`, fps to `float`.

- [ ] **Step 4: Run, confirm pass**

Run: `.venv/Scripts/python.exe -m pytest tests/test_shot_table.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/usd_pipeline/shot_table.py tests/test_shot_table.py
git commit -m "feat(sequence): shot table with timing validation"
```

---

### Task 3: Clip slot math (`sequence_clips.py`, pure part)

**Files:**
- Create: `src/usd_pipeline/sequence_clips.py`
- Test: `tests/test_sequence_clips.py`

**Interfaces:**
- Consumes: `ShotTable`, `ShotEntry` from Task 2.
- Produces:
  ```python
  @dataclass(frozen=True)
  class ClipSlot:
      start: int; end: int          # sequence frames, inclusive
      asset_path: str
      local_start: int              # the file's frame at `start`: 0 for a cache, `start` for a layout export
      source: str                   # "cache" | "layout"

  def build_slots(table: ShotTable, caches: Mapping[str, str], layout_path: str) -> List[ClipSlot]
  def clip_active(slots: Sequence[ClipSlot]) -> List[Tuple[float, float]]
  def clip_times(slots: Sequence[ClipSlot]) -> List[Tuple[float, float]]
  ```
  `caches` maps shot name to cache file. A shot absent from it, and every gap between shots, becomes a `layout` slot.

- [ ] **Step 1: Write the failing tests**

```python
from src.usd_pipeline.shot_table import ShotEntry, ShotTable
from src.usd_pipeline.sequence_clips import build_slots, clip_active, clip_times

TABLE = ShotTable("SEQ010", 30.0, [
    ShotEntry("shot010", 1001, 1050, "CamA", "ExportCam"),
    ShotEntry("shot020", 1051, 1120, "CamB", "ExportCam"),
])

def test_cached_shot_then_uncached_shot():
    slots = build_slots(TABLE, {"shot010": "D:/anim/s10.usd"}, "D:/lay/Baron.usd")
    assert [(s.start, s.end, s.source, s.local_start) for s in slots] == [
        (1001, 1050, "cache", 0), (1051, 1120, "layout", 1051)]
    assert clip_active(slots) == [(1001.0, 0.0), (1051.0, 1.0)]
    assert clip_times(slots) == [(1001.0, 0.0), (1051.0, 50.0), (1051.0, 1051.0), (1121.0, 1121.0)]

def test_a_gap_becomes_a_layout_slot():
    table = ShotTable("SEQ010", 30.0, [TABLE.shots[0], ShotEntry("shot020", 1061, 1120, "CamB", "ExportCam")])
    slots = build_slots(table, {"shot010": "a", "shot020": "b"}, "lay")
    assert [(s.start, s.end, s.source) for s in slots] == [
        (1001, 1050, "cache"), (1051, 1060, "layout"), (1061, 1120, "cache")]

def test_no_caches_gives_only_layout_slots():
    slots = build_slots(TABLE, {}, "lay")
    assert all(s.source == "layout" and s.asset_path == "lay" for s in slots)
```

- [ ] **Step 2: Run, confirm failure**

Run: `.venv/Scripts/python.exe -m pytest tests/test_sequence_clips.py -q`
Expected: FAIL, `ModuleNotFoundError`.

- [ ] **Step 3: Implement the three functions**

`clip_times` for slot `s..e` with local start `L`: `(s, L)`, `(e + 1, L + (e + 1 - s))`. Do not merge adjacent layout slots (the spec leaves it open; not merging keeps one slot per table row, which the tests above pin).

- [ ] **Step 4: Run, confirm pass**

Run: `.venv/Scripts/python.exe -m pytest tests/test_sequence_clips.py -q`

- [ ] **Step 5: Commit**

```bash
git add src/usd_pipeline/sequence_clips.py tests/test_sequence_clips.py
git commit -m "feat(sequence): clip slot, active and times math"
```

---

### Task 4: Clip manifest with attribute coverage (`sequence_clips.py`, pxr part)

**Files:**
- Modify: `src/usd_pipeline/sequence_clips.py`
- Test: `tests/test_sequence_clips.py`

**Interfaces:**
- Produces:
  ```python
  def write_clip_manifest(path: str, slots: Sequence[ClipSlot], prim_path: str, layout_path: str) -> List[str]
  ```
  Generates the manifest with `Usd.ClipsAPI.GenerateClipManifestFromLayers(unique slot layers, prim_path)`, applies coverage measure 2 (manifest default from the layout export's default when that attribute has a default and no time samples there), writes through `<path>.tmp` + `os.replace`, reloads any already-open layer at `path`, and returns measure-3 warnings: one string per (attribute, slot file) where the attribute still has neither samples in that file nor a manifest default. Format: `"{attr_path} has no samples in {basename(file)}"`.

- [ ] **Step 1: Write the failing tests**

```python
import os
from pxr import Sdf, Usd, UsdGeom
from src.usd_pipeline.sequence_clips import ClipSlot, write_clip_manifest

def _asset(path, frames, sampled=True, extra_default=None):
    stage = Usd.Stage.CreateNew(path)
    prim = UsdGeom.Xform.Define(stage, "/Baron").GetPrim()
    stage.SetDefaultPrim(prim)
    attr = prim.CreateAttribute("height", Sdf.ValueTypeNames.Float)
    if sampled:
        for f in frames: attr.Set(float(f), f)
    else:
        attr.Set(1.8)
    if extra_default is not None:
        prim.CreateAttribute("cacheOnly", Sdf.ValueTypeNames.Float).Set(extra_default)
    stage.GetRootLayer().Save()
    return path

def test_manifest_lists_sampled_attributes_and_defaults_the_static_ones(tmp_path):
    cache = _asset(str(tmp_path / "cache.usda"), range(0, 50))
    layout = str(tmp_path / "layout.usda")
    _asset(layout, range(1001, 1121), sampled=False)
    slots = [ClipSlot(1001, 1050, cache, 0, "cache"), ClipSlot(1051, 1120, layout, 1051, "layout")]
    warnings = write_clip_manifest(str(tmp_path / "Baron.manifest.usda"), slots, "/Baron", layout)
    manifest = Sdf.Layer.FindOrOpen(str(tmp_path / "Baron.manifest.usda"))
    assert manifest.GetAttributeAtPath("/Baron.height").default == pytest.approx(1.8)  # float32
    assert warnings == []

def test_an_attribute_uncovered_in_a_slot_is_reported(tmp_path):
    cache = str(tmp_path / "cache.usda")
    stage = Usd.Stage.CreateNew(cache); prim = UsdGeom.Xform.Define(stage, "/Baron").GetPrim()
    stage.SetDefaultPrim(prim)
    a = prim.CreateAttribute("wiggle", Sdf.ValueTypeNames.Float)
    for f in range(0, 50): a.Set(float(f), f)
    stage.GetRootLayer().Save()
    layout = _asset(str(tmp_path / "layout.usda"), range(1001, 1121))   # no `wiggle` at all
    slots = [ClipSlot(1001, 1050, cache, 0, "cache"), ClipSlot(1051, 1120, layout, 1051, "layout")]
    warnings = write_clip_manifest(str(tmp_path / "m.usda"), slots, "/Baron", layout)
    # The cache has no `height` either, and the layout samples it, so measure 3
    # reports that too (sorted attribute order, then slot-file order).
    assert warnings == ["/Baron.height has no samples in cache.usda",
                        "/Baron.wiggle has no samples in layout.usda"]
```

- [ ] **Step 2: Run, confirm failure**

Run: `.venv/Scripts/python.exe -m pytest tests/test_sequence_clips.py -q -k manifest or uncovered`
Expected: FAIL, `ImportError: write_clip_manifest`.

- [ ] **Step 3: Implement**

Collect manifest attribute paths with `manifest.Traverse(Sdf.Path(prim_path), fn)` keeping `path.IsPropertyPath()`. For measure 2 use `layout_layer.GetAttributeAtPath(path)`: apply when `spec is not None and spec.default is not None and not layout_layer.ListTimeSamplesForPath(path)`. For measure 3, per slot layer: uncovered when `not layer.ListTimeSamplesForPath(path)` and the manifest spec's `default is None`. Export with `manifest.Export(tmp)`, `os.replace(tmp, path)`, then `existing = Sdf.Layer.Find(path); existing and existing.Reload()`.

- [ ] **Step 4: Run, confirm pass**

Run: `.venv/Scripts/python.exe -m pytest tests/test_sequence_clips.py -q`

- [ ] **Step 5: Commit**

```bash
git add src/usd_pipeline/sequence_clips.py tests/test_sequence_clips.py
git commit -m "feat(sequence): clip manifests with attribute coverage"
```

---

### Task 5: Sequence layers and the `SequenceCamera` bake (`scaffold_sequence.py`, part 1)

**Files:**
- Create: `src/usd_pipeline/scaffold_sequence.py`
- Test: `tests/test_scaffold_sequence.py`

**Interfaces:**
- Consumes: from `scaffold_shot`: `ShotAsset, ShotSettings, read_manifest, next_layout_version, _content_path, _paths, _write_layout_content, _write_layout_selector, _write_contribution_layer, _write_root, _asset_prims, _as_asset_path, _layer, ROOT_PATH`. From Task 2: `ShotTable, read_shot_table, write_shot_table, shot_table_path, warn`.
- Produces:
  ```python
  SEQUENCE_CAMERA = "SequenceCamera"
  LENS_ATTRIBUTES = ("focalLength", "horizontalAperture", "verticalAperture",
                     "horizontalApertureOffset", "verticalApertureOffset", "clippingRange")

  def _sequence_paths(seq_dir, seq_name) -> Dict[str, str]
      # root, layout, animation, lighting, layout_dir (= scaffold_shot._paths) plus
      # clips_dir=<seq_dir>/clips, shots_dir=<seq_dir>/shots, table=shot_table_path(...)
  def shot_dir_for(seq_dir: str, shot_name: str) -> str          # <seq_dir>/shots/<shot_name>
  def camera_names(content_path: str) -> List[str]               # prim names under /World/Camera in a layout content file
  def bake_sequence_camera(content_path: str, table: ShotTable, assets: Sequence[ShotAsset]) -> None
  def scaffold_sequence(seq_dir: str, seq_name: str, shot_table: Union[str, ShotTable],
                        layout_manifest: str, version: Optional[str] = None) -> str   # root path
  ```
  In this task `scaffold_sequence` writes the sequence's own layers and table only; Task 6 adds the shots, Task 7 the rebuild call.

- [ ] **Step 1: Write the test helpers and the failing tests**

Helpers at the top of `tests/test_scaffold_sequence.py` (later tasks reuse them):

```python
def _write_animated(path, root, frames, value):
    """`/<root>` Xform, translate.x = value(f) for f in frames, defaultPrim set."""
def _write_camera_export(path, root, frames, focal):
    """`/<root>` Xform with child `def Camera "ExportCam"`; translate.x = f and focalLength = focal(f) per frame."""
def _table(shots=((\"shot010\", 1001, 1050, \"CamA\"), (\"shot020\", 1051, 1120, \"CamB\")), fps=30.0) -> ShotTable
def _layout_manifest(tmp, assets, fps=30.0, frame_range=(1001, 1120)) -> str
    """YAML export manifest; assets = [(namespace, asset_type, path)]."""
def _sequence(tmp, table=None, fps_in_manifest=30.0, extra_assets=()):
    """Writes Baron (1001..1120, x == f), CamA and CamB camera exports (focal 35 and 50),
    the layout manifest (plus `extra_assets`, same tuples as _layout_manifest), then
    scaffold_sequence(tmp/SEQ010, 'SEQ010', table, manifest).
    Returns (seq_dir, root_path, baron_layout_path)."""
def _attach_cache(seq_dir, shot, name, frames, value, root=None, category="Characters"):
    """Writes a cache at <seq_dir>/../anim/<shot>_<name>.usda with root prim `root or name`,
    then attaches it to the shot (Task 7: hand-authored Anim_v001; Task 8: via add_animation)."""
```

Tests:

```python
def test_sequence_root_sublayers_strongest_first_and_spans_the_table(tmp_path):
    seq_dir, root, _ = _sequence(tmp_path)
    layer = Sdf.Layer.FindOrOpen(root)
    assert [os.path.basename(p) for p in layer.subLayerPaths] == [
        "SEQ010_lighting.usda", "SEQ010_animation.usda", "SEQ010_layout.usda"]
    assert (layer.startTimeCode, layer.endTimeCode, layer.defaultPrim) == (1001, 1120, "World")

def test_the_table_is_copied_beside_the_sequence(tmp_path):
    seq_dir, _, _ = _sequence(tmp_path)
    assert read_shot_table(os.path.join(seq_dir, "SEQ010_manifest.yaml")).shots[1].name == "shot020"

def test_sequence_camera_cuts_between_shot_cameras(tmp_path):
    seq_dir, root, _ = _sequence(tmp_path)
    stage = Usd.Stage.Open(root)
    cam = UsdGeom.Camera(stage.GetPrimAtPath("/World/Camera/SequenceCamera"))
    assert cam.GetFocalLengthAttr().Get(1010) == 35.0
    assert cam.GetFocalLengthAttr().Get(1051) == 50.0
    xf = UsdGeom.Xformable(cam.GetPrim())
    assert xf.ComputeLocalToWorldTransform(Usd.TimeCode(1060)).ExtractTranslation()[0] == 1060.0

def test_a_shot_camera_missing_from_the_layout_is_an_error(tmp_path):
    table = _table(shots=(("shot010", 1001, 1050, "CamA"), ("shot020", 1051, 1120, "CamZ")))
    with pytest.raises(ValueError, match="shot020.*CamZ"):
        _sequence(tmp_path, table=table)

def test_camera_prim_that_is_not_a_camera_is_an_error(tmp_path):
    table = _table()
    table.shots[0].camera_prim = "NotHere"
    with pytest.raises(ValueError, match="shot010.*NotHere"):
        _sequence(tmp_path, table=table)

def test_fps_mismatch_with_the_layout_manifest_warns_and_the_table_wins(tmp_path):
    with pytest.warns(SequenceWarning, match="24.*30"):
        seq_dir, root, _ = _sequence(tmp_path, fps_in_manifest=24.0)
    assert Sdf.Layer.FindOrOpen(root).framesPerSecond == 30
```

- [ ] **Step 2: Run, confirm failure**

Run: `.venv/Scripts/python.exe -m pytest tests/test_scaffold_sequence.py -q`
Expected: FAIL, `ModuleNotFoundError`.

- [ ] **Step 3: Implement `scaffold_sequence` (sequence part) and `bake_sequence_camera`**

`scaffold_sequence` order: load table (path or object); `read_manifest(layout_manifest)`; warn on fps mismatch; `settings = ShotSettings(start=table.start, end=table.end, fps=table.fps)`; validate every shot's `camera` resolves to an asset name in the manifest (error `"{shot}: camera '{camera}' is not in the layout export"`) before writing anything; version via `next_layout_version`; `_write_layout_content`; `bake_sequence_camera`; `_write_layout_selector`; `_write_contribution_layer` for lighting and animation; `_write_root`; `write_shot_table(paths["table"], table)`; return root.

`bake_sequence_camera`: open the content layer as a stage; `UsdGeom.Camera.Define(stage, "/World/Camera/SequenceCamera")`; `op = cam.AddTransformOp()`. Per shot: find the asset by `Tf.MakeValidIdentifier(asset.name) == Tf.MakeValidIdentifier(shot.camera)`; `src_stage = Usd.Stage.Open(asset.path)`; `prim = src_stage.GetPrimAtPath(src_stage.GetDefaultPrim().GetPath().AppendPath(shot.camera_prim))`; `UsdGeom.Camera(prim)` falsy is the error `"{shot}: camera_prim '{camera_prim}' is not a UsdGeomCamera in {file}"`. For `f in range(seq_start, seq_end + 1)`: `op.Set(UsdGeom.Xformable(prim).ComputeLocalToWorldTransform(Usd.TimeCode(f)), f)`; for each name in `LENS_ATTRIBUTES` whose source attribute `HasAuthoredValue()`: `cam.GetPrim().GetAttribute(name).Set(src.Get(f), f)`. Save.

- [ ] **Step 4: Run, confirm pass**

Run: `.venv/Scripts/python.exe -m pytest tests/test_scaffold_sequence.py -q`

- [ ] **Step 5: Commit**

```bash
git add src/usd_pipeline/scaffold_sequence.py tests/test_scaffold_sequence.py
git commit -m "feat(sequence): sequence layers and the baked SequenceCamera"
```

---

### Task 6: Shots inside a sequence: offset roots, camera layers, discovery

**Files:**
- Modify: `src/usd_pipeline/scaffold_sequence.py`
- Modify: `src/usd_pipeline/scaffold_shot.py` (add `sequence_for_shot`)
- Test: `tests/test_scaffold_sequence.py`

**Interfaces:**
- Produces:
  ```python
  # scaffold_shot.py
  def sequence_for_shot(shot_dir: str, shot_name: str) -> Optional[Tuple[str, str]]
      # reads <shot>.usda's subLayerPaths; the entry whose basename ends with "_layout.usda"
      # and is not "<shot>_layout.usda" names the sequence: (dirname of its absolute path, basename minus suffix). None if absent.
  # scaffold_sequence.py
  def write_shot_camera_layer(path: str, names: Sequence[str], own_camera: str) -> None
      # cleared and rewritten: over /World/Camera/<name> active=false for every name != own_camera (SequenceCamera included)
  def write_shot_root(path: str, sublayers: Sequence[str], sequence_layout: str, shot: ShotEntry, fps: float) -> None
      # time 0..shot.local_end, fps, defaultPrim World, /World defined; `sublayers` inserted if missing at their
      # index like _write_root; `sequence_layout` appended if missing; its subLayerOffsets entry set to
      # Sdf.LayerOffset(offset=-shot.seq_start) every call. Foreign entries untouched.
  ```
  `scaffold_sequence` now also, for each table shot: `shot_dir_for`, `_write_contribution_layer` for `<shot>_lighting.usda` and `<shot>_animation.usda` with `ShotSettings(0, shot.local_end, fps)`, `write_shot_camera_layer(<shot>_layout.usda, camera_names(content), Tf.MakeValidIdentifier(shot.camera))`, `write_shot_root`. Then warns `"{dir} is on disk but not in the shot table"` for each `shots/*` directory not in the table.

- [ ] **Step 1: Write the failing tests**

```python
def test_shot_root_runs_locally_and_sublayers_the_sequence_layout_weakest_with_an_offset(tmp_path):
    seq_dir, _, _ = _sequence(tmp_path)
    root = os.path.join(seq_dir, "shots", "shot020", "shot020.usda")
    layer = Sdf.Layer.FindOrOpen(root)
    assert [os.path.basename(p) for p in layer.subLayerPaths] == [
        "shot020_lighting.usda", "shot020_animation.usda", "shot020_layout.usda", "SEQ010_layout.usda"]
    assert layer.subLayerOffsets[3].offset == -1051
    assert (layer.startTimeCode, layer.endTimeCode, layer.defaultPrim) == (0, 69, "World")
    stage = Usd.Stage.Open(root)
    attr = stage.GetAttributeAtPath("/World/Characters/Baron.xformOp:translate")
    assert attr.Get(0)[0] == 1051.0 and attr.Get(69)[0] == 1120.0

def test_a_shot_sees_only_its_own_camera(tmp_path):
    seq_dir, _, _ = _sequence(tmp_path)
    stage = Usd.Stage.Open(os.path.join(seq_dir, "shots", "shot010", "shot010.usda"))
    assert stage.GetPrimAtPath("/World/Camera/CamA").IsActive()
    assert not stage.GetPrimAtPath("/World/Camera/CamB").IsActive()
    assert not stage.GetPrimAtPath("/World/Camera/SequenceCamera").IsActive()

def test_rescaffold_with_a_new_length_updates_offsets_and_keeps_foreign_sublayers(tmp_path):
    seq_dir, _, _ = _sequence(tmp_path)
    root = os.path.join(seq_dir, "shots", "shot020", "shot020.usda")
    layer = Sdf.Layer.FindOrOpen(root)
    layer.subLayerPaths.insert(0, "./artist_notes.usda"); layer.Save()
    table = _table(shots=(("shot010", 1001, 1040, "CamA"), ("shot020", 1041, 1120, "CamB")))
    _sequence(tmp_path, table=table)          # same seq_dir; layout_v002
    layer = Sdf.Layer.FindOrOpen(root); layer.Reload()
    assert layer.subLayerPaths[0] == "./artist_notes.usda"
    i = [os.path.basename(p) for p in layer.subLayerPaths].index("SEQ010_layout.usda")
    assert layer.subLayerOffsets[i].offset == -1041
    assert layer.endTimeCode == 79

def test_shot_lighting_and_animation_layers_survive_a_rescaffold(tmp_path):
    seq_dir, _, _ = _sequence(tmp_path)
    anim = os.path.join(seq_dir, "shots", "shot010", "shot010_animation.usda")
    Sdf.Layer.FindOrOpen(anim).GetPrimAtPath("/World")  # exists
    stage = Usd.Stage.Open(anim); stage.OverridePrim("/World/Marker"); stage.Save()
    _sequence(tmp_path)
    assert Sdf.Layer.FindOrOpen(anim).GetPrimAtPath("/World/Marker") is not None

def test_a_shot_folder_not_in_the_table_warns(tmp_path):
    seq_dir, _, _ = _sequence(tmp_path)
    with pytest.warns(SequenceWarning, match="shot020"):
        _sequence(tmp_path, table=_table(shots=(("shot010", 1001, 1120, "CamA"),)))

def test_sequence_for_shot_finds_the_owner_and_is_none_for_a_standalone_shot(tmp_path):
    seq_dir, _, baron = _sequence(tmp_path)
    owner = sequence_for_shot(os.path.join(seq_dir, "shots", "shot010"), "shot010")
    assert (os.path.normcase(owner[0]), owner[1]) == (os.path.normcase(seq_dir), "SEQ010")
    standalone = os.path.join(str(tmp_path), "lone")
    scaffold_shot(standalone, "lone", assets=[ShotAsset("Baron", baron, "Characters")])
    assert sequence_for_shot(standalone, "lone") is None
```

- [ ] **Step 2: Run, confirm failure**

Run: `.venv/Scripts/python.exe -m pytest tests/test_scaffold_sequence.py -q`

- [ ] **Step 3: Implement**

`write_shot_root`: `layer = _layer(path)`; `stage = Usd.Stage.Open(layer)`; set the four time fields; `_shot_prim(stage)`; `layer.defaultPrim = "World"`; insert generated sublayers like `_write_root`; `seq = _as_asset_path(sequence_layout, dirname(path))`; append if missing; `layer.subLayerOffsets[layer.subLayerPaths.index(seq)] = Sdf.LayerOffset(offset=-shot.seq_start)`; save. Compare `sequence_for_shot` paths with `os.path.normcase(os.path.abspath(...))` on both sides in the test if Windows casing bites.

- [ ] **Step 4: Run, confirm pass**

Run: `.venv/Scripts/python.exe -m pytest tests/test_scaffold_sequence.py tests/test_scaffold_shot.py -q`

- [ ] **Step 5: Commit**

```bash
git add src/usd_pipeline/scaffold_sequence.py src/usd_pipeline/scaffold_shot.py tests/test_scaffold_sequence.py
git commit -m "feat(sequence): shot roots with layer offsets, per-shot camera layers, sequence discovery"
```

---

### Task 7: The aggregator (`rebuild_sequence_animation`) and the mismatch rules

**Files:**
- Modify: `src/usd_pipeline/scaffold_sequence.py`
- Test: `tests/test_scaffold_sequence.py`

**Interfaces:**
- Consumes: Task 3 `build_slots, clip_active, clip_times`; Task 4 `write_clip_manifest`; `scaffold_shot._selected_layout_version, _content_path`.
- Produces:
  ```python
  def rebuild_sequence_animation(seq_dir: str, seq_name: str) -> str   # the aggregator path
  ```
  `scaffold_sequence` calls it last and returns the root.

- [ ] **Step 1: Write the failing tests**

Implement the `_attach_cache` helper declared in Task 5: write the cache with `_write_animated`, then, for this task only, author the shot's animation layer by hand exactly as `add_animation` does (`over` on `/World/<category>/<name>`, variant `Anim_v001` with the payload, selected). Task 8 switches it to calling `add_animation`.

```python
def test_cached_shot_shows_the_cache_and_uncached_shot_shows_blocking(tmp_path):
    seq_dir, root, _ = _sequence(tmp_path)
    _attach_cache(seq_dir, "shot010", "Baron", range(0, 50), lambda f: -(f + 1))
    rebuild_sequence_animation(seq_dir, "SEQ010")
    attr = Usd.Stage.Open(root).GetAttributeAtPath("/World/Characters/Baron.xformOp:translate")
    assert attr.Get(1010)[0] == -10.0          # cache
    assert attr.Get(1050.99)[0] == -50.0       # still the cache just before the cut
    assert attr.Get(1051)[0] == 1051.0         # layout at the cut
    assert attr.Get(1060)[0] == 1060.0         # blocking in the uncached shot

def test_a_gap_shows_blocking(tmp_path):
    table = _table(shots=(("shot010", 1001, 1050, "CamA"), ("shot020", 1061, 1120, "CamB")))
    with pytest.warns(SequenceWarning):
        seq_dir, root, _ = _sequence(tmp_path, table=table)
    _attach_cache(seq_dir, "shot010", "Baron", range(0, 50), lambda f: -1.0)
    _attach_cache(seq_dir, "shot020", "Baron", range(0, 60), lambda f: -2.0)
    with pytest.warns(SequenceWarning):
        rebuild_sequence_animation(seq_dir, "SEQ010")
    assert Usd.Stage.Open(root).GetAttributeAtPath("/World/Characters/Baron.xformOp:translate").Get(1055)[0] == 1055.0

def test_aggregator_points_at_a_manifest_and_never_interpolates_missing_values(tmp_path):
    seq_dir, root, _ = _sequence(tmp_path)
    _attach_cache(seq_dir, "shot010", "Baron", range(0, 50), lambda f: 0.0)
    path = rebuild_sequence_animation(seq_dir, "SEQ010")
    spec = Sdf.Layer.FindOrOpen(path).GetPrimAtPath("/World/Characters/Baron")
    clips = spec.GetInfo("clips")["default"]
    assert clips["manifestAssetPath"].path.endswith("clips/Baron.manifest.usda")
    assert "interpolateMissingClipValues" not in clips
    assert os.path.isfile(os.path.join(seq_dir, "clips", "Baron.manifest.usda"))

def test_an_asset_without_any_cache_gets_no_clips(tmp_path):
    seq_dir, _, _ = _sequence(tmp_path)
    path = rebuild_sequence_animation(seq_dir, "SEQ010")
    assert Sdf.Layer.FindOrOpen(path).GetPrimAtPath("/World/Characters/Baron") is None

def test_cache_length_mismatch_warns_with_both_counts(tmp_path):
    seq_dir, _, _ = _sequence(tmp_path)
    _attach_cache(seq_dir, "shot010", "Baron", range(0, 70), lambda f: 0.0)
    with pytest.warns(SequenceWarning, match="shot010.*Baron.*70 frames.*50 frames"):
        rebuild_sequence_animation(seq_dir, "SEQ010")

def test_cache_not_starting_at_zero_warns(tmp_path):
    seq_dir, _, _ = _sequence(tmp_path)
    _attach_cache(seq_dir, "shot010", "Baron", range(1, 51), lambda f: 0.0)
    with pytest.warns(SequenceWarning, match="shot010.*Baron.*starts at 1"):
        rebuild_sequence_animation(seq_dir, "SEQ010")

def test_cache_with_a_different_default_prim_is_an_error(tmp_path):
    seq_dir, _, _ = _sequence(tmp_path)
    _attach_cache(seq_dir, "shot010", "Baron", range(0, 50), lambda f: 0.0, root="Baron_rig")
    with pytest.raises(ValueError, match="shot010.*Baron.*Baron_rig"):
        rebuild_sequence_animation(seq_dir, "SEQ010")

def test_a_cache_for_an_asset_the_layout_dropped_warns_and_is_skipped(tmp_path):
    seq_dir, _, _ = _sequence(tmp_path)
    _attach_cache(seq_dir, "shot010", "Crate", range(0, 50), lambda f: 0.0)   # no Crate in layout
    with pytest.warns(SequenceWarning, match="shot010.*Crate"):
        path = rebuild_sequence_animation(seq_dir, "SEQ010")
    assert Sdf.Layer.FindOrOpen(path).GetPrimAtPath("/World/Characters/Crate") is None

def test_rebuild_is_atomic_and_reloads_an_open_layer(tmp_path):
    seq_dir, root, _ = _sequence(tmp_path)
    stage = Usd.Stage.Open(root)                      # holds the aggregator open
    _attach_cache(seq_dir, "shot010", "Baron", range(0, 50), lambda f: -1.0)
    rebuild_sequence_animation(seq_dir, "SEQ010")
    assert stage.GetAttributeAtPath("/World/Characters/Baron.xformOp:translate").Get(1010)[0] == -1.0
    assert not [p for p in os.listdir(seq_dir) if p.endswith(".tmp.usda")]
```

- [ ] **Step 2: Run, confirm failure**

Run: `.venv/Scripts/python.exe -m pytest tests/test_scaffold_sequence.py -q -k "cache or gap or aggregator or clips or atomic"`

- [ ] **Step 3: Implement `rebuild_sequence_animation`**

```
table = read_shot_table(paths["table"])
version = _selected_layout_version(seq_dir, seq_name); content = _content_path(seq_dir, seq_name, version)
content_layer = Sdf.Layer.FindOrOpen(content)
layout_exports: {prim_path: abs layout export path} for every /World/<scope>/<asset> prim spec in content_layer
    except scope "Camera", via spec.variantSets["Representation"].variants["Layout"].primSpec.payloadList.prependedItems[0].assetPath,
    resolved with content_layer.ComputeAbsolutePath
caches: {prim_path: {shot_name: abs cache path}}
for shot in table.shots:
    anim = Sdf.Layer.FindOrOpen(<shots/shot/shot_animation.usda>); continue if None
    for every prim spec at depth /World/<scope>/<asset> in anim:
        if path not in layout_exports: warn(f"{shot.name}: animation layer has '{name}', which layout {version} does not") ; continue
        sel = spec.variantSelections.get("Representation"); continue unless sel startswith "Anim_"
        caches[path][shot.name] = anim.ComputeAbsolutePath(<that variant's primSpec payloadList.prependedItems[0].assetPath>)
warn for each shots/* dir not in the table
anon = Sdf.Layer.CreateAnonymous(".usda"); stage = Usd.Stage.Open(anon); time metadata = table range/fps; stage.OverridePrim("/World")
for prim_path, by_shot in caches.items():
    layout_path = layout_exports[prim_path]; prim_name = Sdf.Layer.FindOrOpen(layout_path).defaultPrim
    for shot_name, cache in by_shot.items():
        cl = Sdf.Layer.FindOrOpen(cache); shot = table.shot(shot_name)
        cl.defaultPrim != prim_name -> ValueError(f"{shot_name}: cache for '{name}' has defaultPrim '{cl.defaultPrim}', layout export has '{prim_name}'")
        cl.startTimeCode != 0 -> warn(f"{shot_name}: cache for '{name}' starts at {start}, expected 0")
        frames = int(cl.endTimeCode - cl.startTimeCode) + 1; frames != shot.frame_count -> warn(f"{shot_name}: {name} cache is {frames} frames, shot is {shot.frame_count} frames")
    slots = build_slots(table, by_shot, layout_path)
    manifest = <clips_dir>/<name>.manifest.usda   (prefix with the scope name only if two scopes share the asset name)
    for w in write_clip_manifest(manifest, slots, "/" + prim_name, layout_path): warn(f"{name}: {w}")
    clips = Usd.ClipsAPI(stage.OverridePrim(prim_path))
    SetClipAssetPaths(Sdf.AssetPathArray([Sdf.AssetPath(_as_asset_path(s.asset_path, seq_dir)) for s in slots]), "default")
    SetClipPrimPath("/" + prim_name, "default"); SetClipActive(Vt.Vec2dArray([Gf.Vec2d(*a) for a in clip_active(slots)]), "default")
    SetClipTimes(Vt.Vec2dArray([Gf.Vec2d(*t) for t in clip_times(slots)]), "default")
    SetClipManifestAssetPath(Sdf.AssetPath(_as_asset_path(manifest, seq_dir)), "default")
anon.Export(target + ".tmp.usda"); os.replace(tmp, target); existing = Sdf.Layer.Find(target); existing and existing.Reload()
return target
```

Add the call as the last line of `scaffold_sequence` before `return`.

- [ ] **Step 4: Run, confirm pass**

Run: `.venv/Scripts/python.exe -m pytest tests/test_scaffold_sequence.py -q`

- [ ] **Step 5: Commit**

```bash
git add src/usd_pipeline/scaffold_sequence.py tests/test_scaffold_sequence.py
git commit -m "feat(sequence): generate the Value Clips aggregator from the shots"
```

---

### Task 8: `add_animation`, `set_representation`, `set_layout_version` become sequence-aware

**Files:**
- Modify: `src/usd_pipeline/scaffold_shot.py:add_animation, set_representation, set_layout_version`
- Test: `tests/test_scaffold_sequence.py`, `tests/test_scaffold_shot.py`

**Interfaces:**
- Consumes: `sequence_for_shot` (Task 6), `rebuild_sequence_animation` and `shot_table_path` (lazy-imported inside the functions to avoid the import cycle).
- Produces: same signatures. Behaviour: `owner = sequence_for_shot(shot_dir, shot_name)`; the layout check uses `_layout_prims(*(owner or (shot_dir, shot_name)))`; after saving, a sequence shot rebuilds its sequence and does **not** write the manifest's frame range to its root (the shot table owns the range; the length warning comes from the rebuild). A standalone shot behaves exactly as today. `set_layout_version(dir, name, v)` rebuilds when `os.path.exists(shot_table_path(dir, name))`.

- [ ] **Step 1: Write the failing tests**

In `tests/test_scaffold_sequence.py`, replace `_attach_cache`'s hand-authoring with `add_animation(shot_dir_for(seq_dir, shot), shot, animations=[ShotAsset(name, cache, "Characters")])` and drop the explicit `rebuild_sequence_animation` calls from Task 7's tests where `add_animation` now triggers it. Add:

```python
def test_add_animation_on_a_sequence_shot_rebuilds_the_aggregator_and_leaves_the_shot_range_alone(tmp_path):
    seq_dir, root, _ = _sequence(tmp_path)
    cache = _write_animated(str(tmp_path / "anim" / "Baron.usda"), "Baron", range(0, 50), lambda f: -1.0)
    manifest = str(tmp_path / "anim" / "export_manifest.yaml")
    yaml.safe_dump({"pipeline_step": "animation", "frame_range": [0.0, 49.0], "fps": 30.0,
                    "assets": [{"namespace": "Baron", "asset_type": "Character", "path": cache}]},
                   open(manifest, "w", encoding="utf-8"))
    shot_dir = os.path.join(seq_dir, "shots", "shot010")
    add_animation(shot_dir, "shot010", manifest=manifest)
    assert Usd.Stage.Open(root).GetAttributeAtPath("/World/Characters/Baron.xformOp:translate").Get(1010)[0] == -1.0
    assert Sdf.Layer.FindOrOpen(os.path.join(shot_dir, "shot010.usda")).endTimeCode == 49

def test_add_animation_checks_names_against_the_sequence_layout(tmp_path):
    seq_dir, _, _ = _sequence(tmp_path)
    cache = _write_animated(str(tmp_path / "c.usda"), "Crate", range(0, 50), lambda f: 0.0)
    with pytest.raises(ValueError, match="Crate.*Baron"):
        add_animation(os.path.join(seq_dir, "shots", "shot010"), "shot010",
                      animations=[ShotAsset("Crate", cache, "Props")])

def test_switching_back_to_layout_drops_the_cache_slot(tmp_path):
    seq_dir, root, _ = _sequence(tmp_path)
    _attach_cache(seq_dir, "shot010", "Baron", range(0, 50), lambda f: -1.0)
    set_representation(os.path.join(seq_dir, "shots", "shot010"), "shot010", "Baron", "Layout")
    assert Usd.Stage.Open(root).GetAttributeAtPath("/World/Characters/Baron.xformOp:translate").Get(1010)[0] == 1010.0

def test_switching_layout_version_rebuilds_and_warns_about_an_orphaned_cache(tmp_path):
    seq_dir, root, _ = _sequence(tmp_path)                     # v001: Baron only
    crate = _write_animated(str(tmp_path / "Crate.usda"), "Crate", range(1001, 1121), lambda f: 0.0)
    _sequence(tmp_path, extra_assets=[("Crate", "Prop", crate)])   # v002: Baron + Crate, selected
    _attach_cache(seq_dir, "shot010", "Crate", range(0, 50), lambda f: -1.0, category="Props")
    with pytest.warns(SequenceWarning, match="shot010.*Crate"):
        set_layout_version(seq_dir, "SEQ010", "v001")
    assert Sdf.Layer.FindOrOpen(os.path.join(seq_dir, "SEQ010_animation.usda")).GetPrimAtPath("/World/Props/Crate") is None
```

In `tests/test_scaffold_shot.py`, keep `test_add_animation_takes_the_frame_range_from_a_manifest_to_the_root_layer` as is: it proves the standalone path still writes the range.

- [ ] **Step 2: Run, confirm failure**

Run: `.venv/Scripts/python.exe -m pytest tests/test_scaffold_sequence.py -q -k "add_animation or switching"`

- [ ] **Step 3: Implement**

In `add_animation`: after `animations` is non-empty, `owner = sequence_for_shot(shot_dir, shot_name)`; `layout = _layout_prims(*(owner or (shot_dir, shot_name)))`; after `stage.GetRootLayer().Save()`: `if owner: from .scaffold_sequence import rebuild_sequence_animation; rebuild_sequence_animation(*owner)` `elif settings and (settings.start or settings.end): _set_root_time(...)`. Same owner resolution in `set_representation`, plus the rebuild after save. In `set_layout_version`, after save: `if os.path.exists(shot_table_path(shot_dir, shot_name)): rebuild_sequence_animation(shot_dir, shot_name)`.

- [ ] **Step 4: Run both scaffold test files**

Run: `.venv/Scripts/python.exe -m pytest tests/test_scaffold_sequence.py tests/test_scaffold_shot.py -q`
Expected: all pass except the pre-existing manifest-directory test.

- [ ] **Step 5: Commit**

```bash
git add src/usd_pipeline/scaffold_shot.py tests/test_scaffold_sequence.py tests/test_scaffold_shot.py
git commit -m "feat(sequence): add_animation and the switches rebuild their sequence"
```

---

### Task 9: Config: per-step asset-type allowlist, layout step animates, per-type `staticSingleSample`

**Files:**
- Modify: `src/usd_pipeline/config.py:PipelineStepConfig, USDExportConfig, load_from_yaml, save_to_yaml`
- Modify: `src/usd_pipeline/configs/export_config.yaml`
- Test: `tests/test_config_sequence.py`

**Interfaces:**
- Produces:
  ```python
  @dataclass
  class PipelineStepConfig:
      overrides: Dict[str, Dict[str, Any]] = field(default_factory=dict)
      asset_types: Optional[List[str]] = None       # None = every type
  USDExportConfig.step_exports(self, pipeline_step: str, asset_type: str) -> bool
  ```
  YAML: `pipeline_steps.<step>` accepts keys `overrides` and `asset_types`; a listed type that is not under `asset_types:` is a `ConfigError`. Shipped config: `pipeline_steps.layout.overrides.animation.animation: 1`; `pipeline_steps.animation.asset_types: [Character, Prop]`; `asset_types.Character.overrides.animation.staticSingleSample: 0` and the same under `Prop`.

Note for the implementer: `flags_for` applies the pipeline step first and the asset type last, so the asset type is the strongest layer in code (the README's "weakest to strongest" line says the opposite; fix the README line in Task 12). The tests below pin the code's order.

- [ ] **Step 1: Write the failing tests**

```python
import pytest
from src.usd_pipeline.config import ConfigError, USDExportConfig, load_default_config

def test_layout_step_animates_and_characters_sample_every_frame():
    config = load_default_config()
    flags = config.flags_for("Character", "layout")
    assert (flags["animation"], flags["staticSingleSample"]) == (1, 0)
    assert config.flags_for("Prop", "layout")["staticSingleSample"] == 0
    camera = config.flags_for("Camera", "layout")
    assert (camera["animation"], camera["staticSingleSample"]) == (1, 1)

def test_animation_step_exports_only_characters_and_props():
    config = load_default_config()
    assert config.step_exports("animation", "Character")
    assert config.step_exports("animation", "Prop")
    assert not config.step_exports("animation", "Camera")
    assert not config.step_exports("animation", "Environment")
    assert config.step_exports("layout", "Camera")

def test_an_unknown_type_in_a_step_allowlist_is_rejected_on_load(tmp_path):
    path = tmp_path / "c.yaml"
    path.write_text("asset_types:\n  Prop:\n    overrides: {}\npipeline_steps:\n  animation:\n    asset_types: [Vehicle]\n")
    with pytest.raises(ConfigError, match="Vehicle"):
        USDExportConfig.load_from_yaml(str(path))

def test_allowlist_round_trips_through_save(tmp_path):
    config = load_default_config()
    config.save_to_yaml(str(tmp_path / "out.yaml"))
    assert USDExportConfig.load_from_yaml(str(tmp_path / "out.yaml")).pipeline_steps["animation"].asset_types == ["Character", "Prop"]
```

- [ ] **Step 2: Run, confirm failure**

Run: `.venv/Scripts/python.exe -m pytest tests/test_config_sequence.py -q`

- [ ] **Step 3: Implement**

Read `config.py:359-414` (`load_from_yaml`) first; extend the pipeline-step key validation to `("overrides", "asset_types")`, build `PipelineStepConfig(overrides=..., asset_types=list or None)`, and after all asset types are loaded check each allowlisted name exists. `step_exports`: `types = self._pipeline_step(pipeline_step).asset_types; return types is None or asset_type in types`. `save_to_yaml` writes `asset_types` only when not `None`. Then edit the YAML as the Interfaces block lists, with a comment on `asset_types` saying why Camera and Environment are excluded from the animation step.

- [ ] **Step 4: Run, confirm pass, and confirm the config tests that passed before still pass**

Run: `.venv/Scripts/python.exe -m pytest tests/test_config_sequence.py tests/test_config.py tests/test_config_selection.py -q`
Expected: new file passes; `test_config.py` keeps the same 3 pre-existing failures and `test_config_selection.py` its 1.

- [ ] **Step 5: Commit**

```bash
git add src/usd_pipeline/config.py src/usd_pipeline/configs/export_config.yaml tests/test_config_sequence.py
git commit -m "feat(config): per-step asset type allowlist; layout step exports animation"
```

---

### Task 10: Exporter: explicit `frame_range`, allowlist skip (Maya, verified in Maya)

**Files:**
- Modify: `src/usd_pipeline/export_maya_to_usd.py:_apply_playback_range, export_asset, _write_manifest, export_assets, export_combined`

**Interfaces:**
- Consumes: `USDExportConfig.step_exports` (Task 9).
- Produces:
  ```python
  def _apply_playback_range(flags: dict, frame_range: Optional[Tuple[float, float]] = None) -> None
      # when flags["animation"]: frame_range if given, else playbackOptions as today
  def export_asset(..., restore_scene: bool = True, frame_range: Optional[Tuple[float, float]] = None)
  def export_assets(..., write_manifest: bool = True, frame_range: Optional[Tuple[float, float]] = None) -> List[str]
  def export_combined(..., restore_scene: bool = True, frame_range: Optional[Tuple[float, float]] = None)
  def _write_manifest(directory, exported, pipeline_step, config, prefix="", frame_range=None) -> str
      # records frame_range when given (as a two-item list of floats), else today's behaviour
  ```
  In the `export_assets` loop, right after `_classify`: `if not config.step_exports(pipeline_step, asset_type): print(f"Skipping {asset_type} '{namespace}': the '{pipeline_step}' step exports only {', '.join(types)}"); continue`. Skipped assets are in neither `failed` nor the manifest. `export_asset` called directly does not consult the allowlist.

- [ ] **Step 1: Implement the signature changes and the skip**

- [ ] **Step 2: Syntax check**

Run: `.venv/Scripts/python.exe -m py_compile src/usd_pipeline/export_maya_to_usd.py`
Expected: no output.

- [ ] **Step 3: Hand Tuan the Maya check (not run here)**

Script editor, on a scene with a character and a camera reference:

```python
from importlib import reload
from src.usd_pipeline import config, export_maya_to_usd as ex
reload(config); reload(ex)
ex.export_assets(r"D:\temp\seq_lay", pipeline_step="layout", frame_range=(1001, 1120))
# expect: character and camera files, manifest frame_range [1001.0, 1120.0]; character joints baked then restored
ex.export_assets(r"D:\temp\seq_anim", pipeline_step="animation")
# expect: "Skipping Camera '<ns>': the 'animation' step exports only Character, Prop"; camera absent from manifest
```

Report this step as unverified in the task summary until Tuan confirms.

- [ ] **Step 4: Commit**

```bash
git add src/usd_pipeline/export_maya_to_usd.py
git commit -m "feat(export): explicit frame_range; the animation step skips types outside its allowlist"
```

---

### Task 11: Maya shot-table writer (Maya, verified in Maya)

**Files:**
- Create: `src/usd_pipeline/maya_shot_table.py`

**Interfaces:**
- Consumes: `ShotEntry, ShotTable, write_shot_table` (Task 2); `export_maya_to_usd._scene_fps`.
- Produces:
  ```python
  def camera_prim_for(camera_transform: str) -> str
      # full DAG path of the camera's transform -> namespace tokens stripped, "|" -> "/", leading "/" removed.
      # "|Misc_CameraPilot_Rig_MASTER:ExportCam" -> "ExportCam"
  def write_shot_table(path: str, sequence: str, camera_prims: Optional[Mapping[str, str]] = None) -> ShotTable
  ```
  For each `cmds.ls(type="shot")` node: `name = getAttr shotName or node name`; `seq_start/seq_end = int(getAttr sequenceStartFrame/sequenceEndFrame)`; assert `getAttr startFrame == seq_start`, `getAttr endFrame == seq_end`, `getAttr scale == 1.0`, else `ValueError(f"{name}: scene time {start}..{end} (scale {scale}) does not match sequencer time {seq_start}..{seq_end}")`; `cam = cmds.shot(node, q=True, currentCamera=True)`; resolve to the shape with `listRelatives(shapes=True, fullPath=True)` when needed, then its transform with `listRelatives(parent=True, fullPath=True)`; `camera = cmds.referenceQuery(transform, namespace=True).lstrip(":")`; `camera_prim = camera_prims.get(name) if given else camera_prim_for(transform)`. `fps = _scene_fps()`, error if `None`. Build `ShotTable(sequence, fps, entries)`, `write_shot_table(path, table)`, return the table so the caller has `table.start, table.end` for the export's `frame_range`.

- [ ] **Step 1: Implement**

- [ ] **Step 2: Syntax check**

Run: `.venv/Scripts/python.exe -m py_compile src/usd_pipeline/maya_shot_table.py`

- [ ] **Step 3: Hand Tuan the Maya check**

```python
from src.usd_pipeline import maya_shot_table
table = maya_shot_table.write_shot_table(r"D:\temp\SEQ010_manifest.yaml", "SEQ010")
print(table.start, table.end, [(s.name, s.camera, s.camera_prim) for s in table.shots])
# then open a layout camera export in usdview and confirm <defaultPrim>/<camera_prim> is the Camera prim.
# If the prim sits deeper (e.g. the rig's top group is exported), adjust camera_prim_for or pass camera_prims={...}.
```

- [ ] **Step 4: Commit**

```bash
git add src/usd_pipeline/maya_shot_table.py
git commit -m "feat(maya): write the sequence shot table from shot nodes"
```

---

### Task 12: README

**Files:**
- Modify: `README.md`

- [ ] **Step 1: Write the "Building the sequence" section**

After "Building the shot", add a section that: shows the directory tree from the spec (with `/World`); lists the three calls in order for an LO publish (`maya_shot_table.write_shot_table`, `export_assets(..., pipeline_step="layout", frame_range=(table.start, table.end))`, `scaffold_sequence(seq_dir, seq_name, table_path, manifest_dir)`); shows the Anim side (`export_assets(..., pipeline_step="animation")` then `add_animation(shot_dir_for(seq_dir, "shot010"), "shot010", manifest=...)`); explains in one paragraph each why clips rather than offset sublayers, why an uncached shot points at LO's export, and that Camera and Environment never export from the animation step; reproduces the mismatch table from the spec. Update the "Building the shot" section: `/Shot` becomes `/World`, note the asset prim carries no type so a `SkelRoot` survives, and fix the flag-order line under "Config-driven flags" to match the code (`defaults -> pipeline_steps -> asset_types`, asset type strongest).

- [ ] **Step 2: Check every code path the README names exists**

Run: `.venv/Scripts/python.exe -c "from src.usd_pipeline.scaffold_sequence import scaffold_sequence, rebuild_sequence_animation, shot_dir_for; from src.usd_pipeline.shot_table import read_shot_table; from src.usd_pipeline.scaffold_shot import add_animation, sequence_for_shot"`
Expected: no output.

- [ ] **Step 3: Commit**

```bash
git add README.md
git commit -m "docs: building a sequence; shot roots now use /World"
```
