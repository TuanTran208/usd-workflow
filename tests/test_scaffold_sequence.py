"""Sequence scaffold tests: the sequence's own layers and the baked SequenceCamera.

Like the shot tests, these compose real stages off real files in a temp
directory. The layout export is one animated character (`Baron`, translate.x
equal to the frame, so any offset mistake shows up as a wrong number) and two
camera exports with different focal lengths, so a test can tell which shot's
camera the sequence camera is showing at a given frame.

The helpers are shared with the shot and aggregator tests further down.
"""

import os

import pytest
import yaml
from pxr import Sdf, Usd, UsdGeom

from src.usd_pipeline.scaffold_sequence import (
    rebuild_sequence_animation,
    scaffold_sequence,
    shot_dir_for,
)
from src.usd_pipeline.scaffold_shot import (
    ShotAsset,
    add_animation,
    scaffold_shot,
    sequence_for_shot,
    set_layout_version,
    set_representation,
)
from src.usd_pipeline.shot_table import (
    SequenceWarning,
    ShotEntry,
    ShotTable,
    read_shot_table,
)


# --- helpers --------------------------------------------------------------

def _fresh_stage(path, fps):
    """An empty stage at `path`, rewritten if a previous call left one there.

    `CreateNew` refuses a layer the registry already holds, and the
    re-scaffold tests write the same exports twice.

    The fps is authored because an unauthored one reads as 24, and a 24 fps
    payload in a 30 fps sequence composes time-scaled by 30/24: every frame
    the tests check would read some other frame.
    """
    os.makedirs(os.path.dirname(path), exist_ok=True)
    layer = Sdf.Layer.FindOrOpen(path) or Sdf.Layer.CreateNew(path)
    layer.Clear()
    stage = Usd.Stage.Open(layer)
    stage.SetTimeCodesPerSecond(fps)
    stage.SetFramesPerSecond(fps)
    return stage


def _write_animated(path, root, frames, value, fps=30.0):
    """`/<root>` Xform, translate.x = value(f) for f in frames, defaultPrim set."""
    stage = _fresh_stage(path, fps)
    xform = UsdGeom.Xform.Define(stage, f"/{root}")
    op = xform.AddTranslateOp()
    for f in frames:
        op.Set((float(value(f)), 0.0, 0.0), f)
    stage.SetDefaultPrim(xform.GetPrim())
    stage.GetRootLayer().Save()
    return path


def _write_camera_export(path, root, frames, focal, fps=30.0):
    """`/<root>` Xform with child `def Camera "ExportCam"`; translate.x = f and focalLength = focal(f) per frame.

    `focal=None` leaves focalLength unauthored, as an export that never keyed the lens would.
    """
    stage = _fresh_stage(path, fps)
    xform = UsdGeom.Xform.Define(stage, f"/{root}")
    op = xform.AddTranslateOp()
    cam = UsdGeom.Camera.Define(stage, f"/{root}/ExportCam")
    for f in frames:
        op.Set((float(f), 0.0, 0.0), f)
        if focal is not None:
            cam.GetFocalLengthAttr().Set(float(focal(f)), f)
    stage.SetDefaultPrim(xform.GetPrim())
    stage.GetRootLayer().Save()
    return path


def _table(shots=(("shot010", 1001, 1050, "CamA"), ("shot020", 1051, 1120, "CamB")), fps=30.0):
    return ShotTable("SEQ010", fps, [
        ShotEntry(name, start, end, camera, "ExportCam") for name, start, end, camera in shots
    ])


def _layout_manifest(tmp, assets, fps=30.0, frame_range=(1001, 1120)):
    """YAML export manifest; assets = [(namespace, asset_type, path)]."""
    path = os.path.join(str(tmp), "layout_export", "export_manifest.yaml")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    data = {
        "pipeline_step": "layout",
        "frame_range": list(frame_range),
        "fps": fps,
        "assets": [{"namespace": namespace, "asset_type": asset_type, "path": asset_path}
                   for namespace, asset_type, asset_path in assets],
    }
    with open(path, "w", encoding="utf-8") as handle:
        yaml.safe_dump(data, handle, sort_keys=False)
    return path


def _sequence(tmp, table=None, fps_in_manifest=30.0, extra_assets=()):
    """Writes Baron (1001..1120, x == f), CamA and CamB camera exports (focal 35 and 50),
    the layout manifest (plus `extra_assets`, same tuples as _layout_manifest), then
    scaffold_sequence(tmp/SEQ010, 'SEQ010', table, manifest).
    Returns (seq_dir, root_path, baron_layout_path)."""
    tmp = str(tmp)
    frames = range(1001, 1121)
    export_dir = os.path.join(tmp, "layout_export")
    baron = _write_animated(os.path.join(export_dir, "Baron.usda"), "Baron", frames, lambda f: f)
    cam_a = _write_camera_export(os.path.join(export_dir, "CamA.usda"), "CamA", frames, lambda f: 35.0)
    cam_b = _write_camera_export(os.path.join(export_dir, "CamB.usda"), "CamB", frames, lambda f: 50.0)
    assets = [("Baron", "Character", baron), ("CamA", "Camera", cam_a), ("CamB", "Camera", cam_b)]
    assets.extend(extra_assets)
    manifest = _layout_manifest(tmp, assets, fps=fps_in_manifest)

    seq_dir = os.path.join(tmp, "SEQ010")
    root = scaffold_sequence(seq_dir, "SEQ010", table if table is not None else _table(), manifest)
    return seq_dir, root, baron


def _attach_cache(seq_dir, shot, name, frames, value, root=None, category="Characters", fps=30.0):
    """Writes a cache at <seq_dir>/../anim/<shot>_<name>.usda with root prim `root or name`,
    then attaches it to the shot with `add_animation`, which rebuilds the aggregator.

    The cache's start/end time codes are authored from `frames`, as an exporter
    would: the aggregator reads a cache's length from that metadata.

    Because `add_animation` rebuilds, a test expecting the rebuild's warning or
    error wraps this call rather than a separate rebuild.
    Returns the cache path."""
    frames = list(frames)
    cache = os.path.join(os.path.dirname(seq_dir), "anim", f"{shot}_{name}.usda")
    _write_animated(cache, root or name, frames, value, fps=fps)
    cache_layer = Sdf.Layer.FindOrOpen(cache)
    cache_layer.startTimeCode, cache_layer.endTimeCode = min(frames), max(frames)
    cache_layer.Save()
    add_animation(shot_dir_for(seq_dir, shot), shot, animations=[ShotAsset(name, cache, category)])
    return cache


# --- the sequence's own layers --------------------------------------------

def test_sequence_root_sublayers_strongest_first_and_spans_the_table(tmp_path):
    seq_dir, root, _ = _sequence(tmp_path)
    layer = Sdf.Layer.FindOrOpen(root)
    assert [os.path.basename(p) for p in layer.subLayerPaths] == [
        "SEQ010_lighting.usda", "SEQ010_animation.usda", "SEQ010_layout.usda"]
    assert (layer.startTimeCode, layer.endTimeCode, layer.defaultPrim) == (1001, 1120, "World")


def test_the_layout_composes_untimescaled_on_the_sequence_timeline(tmp_path):
    """The exports and the sequence agree on fps, so frame 1060 reads frame 1060.

    An export left at the 24 fps default would compose scaled by 30/24 and
    land the character somewhere else entirely.
    """
    seq_dir, root, _ = _sequence(tmp_path)
    stage = Usd.Stage.Open(root)  # an attribute expires with the stage that opened it
    attr = stage.GetAttributeAtPath("/World/Characters/Baron.xformOp:translate")
    assert attr.Get(1060)[0] == 1060.0


def test_the_table_is_copied_beside_the_sequence(tmp_path):
    seq_dir, _, _ = _sequence(tmp_path)
    assert read_shot_table(os.path.join(seq_dir, "SEQ010_manifest.yaml")).shots[1].name == "shot020"


# --- the sequence camera --------------------------------------------------

def test_sequence_camera_cuts_between_shot_cameras(tmp_path):
    seq_dir, root, _ = _sequence(tmp_path)
    stage = Usd.Stage.Open(root)
    cam = UsdGeom.Camera(stage.GetPrimAtPath("/World/Camera/SequenceCamera"))
    assert cam.GetFocalLengthAttr().Get(1010) == 35.0
    assert cam.GetFocalLengthAttr().Get(1051) == 50.0
    # Between the last frame of shot010 and the first of shot020 it is still CamA.
    assert cam.GetFocalLengthAttr().Get(1050.5) == 35.0
    xf = UsdGeom.Xformable(cam.GetPrim())
    assert xf.ComputeLocalToWorldTransform(Usd.TimeCode(1060)).ExtractTranslation()[0] == 1060.0
    assert 1050.0 <= xf.ComputeLocalToWorldTransform(Usd.TimeCode(1050.5)).ExtractTranslation()[0] <= 1051.0


def test_a_lens_value_one_camera_leaves_unauthored_does_not_carry_over_from_the_last_shot(tmp_path):
    """CamB never authors focalLength, so shot020 shows the schema fallback (50), not CamA's 35."""
    tmp = str(tmp_path)
    frames = range(1001, 1121)
    export_dir = os.path.join(tmp, "layout_export")
    baron = _write_animated(os.path.join(export_dir, "Baron.usda"), "Baron", frames, lambda f: f)
    cam_a = _write_camera_export(os.path.join(export_dir, "CamA.usda"), "CamA", frames, lambda f: 35.0)
    cam_b = _write_camera_export(os.path.join(export_dir, "CamB.usda"), "CamB", frames, None)
    manifest = _layout_manifest(tmp, [("Baron", "Character", baron),
                                      ("CamA", "Camera", cam_a), ("CamB", "Camera", cam_b)])
    root = scaffold_sequence(os.path.join(tmp, "SEQ010"), "SEQ010", _table(), manifest)
    stage = Usd.Stage.Open(root)
    cam = UsdGeom.Camera(stage.GetPrimAtPath("/World/Camera/SequenceCamera"))
    assert cam.GetFocalLengthAttr().Get(1010) == 35.0
    assert cam.GetFocalLengthAttr().Get(1060) == 50.0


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


# --- shots inside a sequence ----------------------------------------------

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


# --- the aggregator -------------------------------------------------------

def test_cached_shot_shows_the_cache_and_uncached_shot_shows_blocking(tmp_path):
    seq_dir, root, _ = _sequence(tmp_path)
    _attach_cache(seq_dir, "shot010", "Baron", range(0, 50), lambda f: -(f + 1))
    stage = Usd.Stage.Open(root)  # an attribute expires with the stage that opened it
    attr = stage.GetAttributeAtPath("/World/Characters/Baron.xformOp:translate")
    assert attr.Get(1010)[0] == -10.0          # cache
    assert attr.Get(1050.99)[0] == -50.0       # still the cache just before the cut
    assert attr.Get(1051)[0] == 1051.0         # layout at the cut
    assert attr.Get(1060)[0] == 1060.0         # blocking in the uncached shot


def test_a_gap_shows_blocking(tmp_path):
    table = _table(shots=(("shot010", 1001, 1050, "CamA"), ("shot020", 1061, 1120, "CamB")))
    with pytest.warns(SequenceWarning):
        seq_dir, root, _ = _sequence(tmp_path, table=table)
    with pytest.warns(SequenceWarning):                  # each rebuild re-reports the gap
        _attach_cache(seq_dir, "shot010", "Baron", range(0, 50), lambda f: -1.0)
        _attach_cache(seq_dir, "shot020", "Baron", range(0, 60), lambda f: -2.0)
    stage = Usd.Stage.Open(root)
    assert stage.GetAttributeAtPath("/World/Characters/Baron.xformOp:translate").Get(1055)[0] == 1055.0


def test_aggregator_points_at_a_manifest_and_never_interpolates_missing_values(tmp_path):
    seq_dir, root, _ = _sequence(tmp_path)
    _attach_cache(seq_dir, "shot010", "Baron", range(0, 50), lambda f: 0.0)
    # a spec expires with the layer that holds it
    layer = Sdf.Layer.FindOrOpen(os.path.join(seq_dir, "SEQ010_animation.usda"))
    clips = layer.GetPrimAtPath("/World/Characters/Baron").GetInfo("clips")["default"]
    assert clips["manifestAssetPath"].path.endswith("clips/Baron.manifest.usda")
    assert "interpolateMissingClipValues" not in clips
    assert os.path.isfile(os.path.join(seq_dir, "clips", "Baron.manifest.usda"))


def test_an_asset_without_any_cache_gets_no_clips(tmp_path):
    seq_dir, _, _ = _sequence(tmp_path)
    path = rebuild_sequence_animation(seq_dir, "SEQ010")
    assert Sdf.Layer.FindOrOpen(path).GetPrimAtPath("/World/Characters/Baron") is None


def test_cache_length_mismatch_warns_with_both_counts(tmp_path):
    seq_dir, _, _ = _sequence(tmp_path)
    with pytest.warns(SequenceWarning, match="shot010.*Baron.*70 frames.*50 frames"):
        _attach_cache(seq_dir, "shot010", "Baron", range(0, 70), lambda f: 0.0)


def test_cache_not_starting_at_zero_warns(tmp_path):
    seq_dir, _, _ = _sequence(tmp_path)
    with pytest.warns(SequenceWarning, match="shot010.*Baron.*starts at 1"):
        _attach_cache(seq_dir, "shot010", "Baron", range(1, 51), lambda f: 0.0)


def test_cache_with_a_different_default_prim_is_an_error(tmp_path):
    seq_dir, _, _ = _sequence(tmp_path)
    with pytest.raises(ValueError, match="shot010.*Baron.*Baron_rig"):
        _attach_cache(seq_dir, "shot010", "Baron", range(0, 50), lambda f: 0.0, root="Baron_rig")


def test_a_cache_for_an_asset_the_layout_dropped_warns_and_is_skipped(tmp_path):
    """add_animation refuses a name the layout lacks, so the cache goes on while
    v001 has Crate, and v002 is then published without it."""
    crate = _write_animated(str(tmp_path / "Crate.usda"), "Crate", range(1001, 1121), lambda f: 0.0)
    seq_dir, _, _ = _sequence(tmp_path, extra_assets=[("Crate", "Character", crate)])
    _attach_cache(seq_dir, "shot010", "Crate", range(0, 50), lambda f: 0.0)
    with pytest.warns(SequenceWarning, match="shot010.*Crate"):
        _sequence(tmp_path)                                   # v002: no Crate in layout
    path = os.path.join(seq_dir, "SEQ010_animation.usda")
    assert Sdf.Layer.FindOrOpen(path).GetPrimAtPath("/World/Characters/Crate") is None


def test_rebuild_is_atomic_and_reloads_an_open_layer(tmp_path):
    seq_dir, root, _ = _sequence(tmp_path)
    stage = Usd.Stage.Open(root)                      # holds the aggregator open
    _attach_cache(seq_dir, "shot010", "Baron", range(0, 50), lambda f: -1.0)
    assert stage.GetAttributeAtPath("/World/Characters/Baron.xformOp:translate").Get(1010)[0] == -1.0
    assert not [p for p in os.listdir(seq_dir) if p.endswith(".tmp.usda")]


# --- shot edits rebuild their sequence ------------------------------------

def test_add_animation_on_a_sequence_shot_rebuilds_the_aggregator_and_leaves_the_shot_range_alone(tmp_path):
    seq_dir, root, _ = _sequence(tmp_path)
    cache = _write_animated(str(tmp_path / "anim" / "Baron.usda"), "Baron", range(0, 50), lambda f: -1.0)
    cache_layer = Sdf.Layer.FindOrOpen(cache)          # the range an exporter would author
    cache_layer.startTimeCode, cache_layer.endTimeCode = 0, 49
    cache_layer.Save()
    manifest = str(tmp_path / "anim" / "export_manifest.yaml")
    with open(manifest, "w", encoding="utf-8") as handle:
        # A range unlike the shot's local 0..49, so a root rewritten from it would show.
        yaml.safe_dump({"pipeline_step": "animation", "frame_range": [1001.0, 1050.0], "fps": 30.0,
                        "assets": [{"namespace": "Baron", "asset_type": "Character", "path": cache}]},
                       handle)
    shot_dir = os.path.join(seq_dir, "shots", "shot010")
    add_animation(shot_dir, "shot010", manifest=manifest)
    stage = Usd.Stage.Open(root)  # an attribute expires with the stage that opened it
    assert stage.GetAttributeAtPath("/World/Characters/Baron.xformOp:translate").Get(1010)[0] == -1.0
    shot_root = Sdf.Layer.FindOrOpen(os.path.join(shot_dir, "shot010.usda"))
    assert (shot_root.startTimeCode, shot_root.endTimeCode) == (0, 49)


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
    stage = Usd.Stage.Open(root)  # an attribute expires with the stage that opened it
    assert stage.GetAttributeAtPath("/World/Characters/Baron.xformOp:translate").Get(1010)[0] == 1010.0


def test_switching_layout_version_rebuilds_and_warns_about_an_orphaned_cache(tmp_path):
    seq_dir, root, _ = _sequence(tmp_path)                     # v001: Baron only
    crate = _write_animated(str(tmp_path / "Crate.usda"), "Crate", range(1001, 1121), lambda f: 0.0)
    _sequence(tmp_path, extra_assets=[("Crate", "Prop", crate)])   # v002: Baron + Crate, selected
    _attach_cache(seq_dir, "shot010", "Crate", range(0, 50), lambda f: -1.0, category="Props")
    with pytest.warns(SequenceWarning, match="shot010.*Crate"):
        set_layout_version(seq_dir, "SEQ010", "v001")
    assert Sdf.Layer.FindOrOpen(os.path.join(seq_dir, "SEQ010_animation.usda")).GetPrimAtPath("/World/Props/Crate") is None


# --- files the pipeline does not own --------------------------------------

def _replace_on_disk(tmp_path, path, root, frames, value):
    """Swaps `path` for a new file without touching any layer the process holds.

    Written elsewhere and moved over, because `_write_animated` opens the
    path through the layer registry and would update the held layer too,
    which is exactly the sharing this test needs to be absent.
    """
    scratch = _write_animated(str(tmp_path / "scratch" / "new.usda"), root, frames, value)
    layer = Sdf.Layer.OpenAsAnonymous(scratch)
    layer.startTimeCode, layer.endTimeCode = min(frames), max(frames)
    layer.Export(scratch)
    os.replace(scratch, path)


def test_a_rebuild_reads_a_cache_replaced_on_disk_while_a_stage_holds_the_old_one(tmp_path):
    """Inside Maya a stage keeps the previous cache open; the rebuild must see the new file."""
    seq_dir, _, _ = _sequence(tmp_path)
    cache = _attach_cache(seq_dir, "shot010", "Baron", range(0, 50), lambda f: 0.0)
    held = Usd.Stage.Open(cache)                      # the old content stays in memory
    _replace_on_disk(tmp_path, cache, "Baron_rig", range(0, 50), lambda f: 0.0)
    with pytest.raises(ValueError, match="shot010.*Baron.*Baron_rig"):
        rebuild_sequence_animation(seq_dir, "SEQ010")
    assert held.GetDefaultPrim().GetName() == "Baron"


def test_a_rebuild_sees_the_new_length_of_a_cache_replaced_on_disk(tmp_path):
    seq_dir, _, _ = _sequence(tmp_path)
    cache = _attach_cache(seq_dir, "shot010", "Baron", range(0, 50), lambda f: 0.0)
    held = Usd.Stage.Open(cache)
    _replace_on_disk(tmp_path, cache, "Baron", range(0, 70), lambda f: 0.0)
    with pytest.warns(SequenceWarning, match="shot010.*Baron.*70 frames.*50 frames"):
        rebuild_sequence_animation(seq_dir, "SEQ010")
    assert held is not None


def test_republishing_bakes_a_camera_export_replaced_on_disk(tmp_path):
    seq_dir, root, _ = _sequence(tmp_path)
    cam_a = os.path.join(str(tmp_path), "layout_export", "CamA.usda")
    held = Usd.Stage.Open(cam_a)                      # a stage still holds the 35mm camera
    scratch = _write_camera_export(str(tmp_path / "scratch" / "CamA.usda"), "CamA",
                                   range(1001, 1121), lambda f: 85.0)
    Sdf.Layer.OpenAsAnonymous(scratch).Export(scratch + ".new.usda")
    os.replace(scratch + ".new.usda", cam_a)
    # The manifest directly: `_sequence` would rewrite the exports it just replaced.
    scaffold_sequence(seq_dir, "SEQ010", _table(),
                      os.path.join(str(tmp_path), "layout_export", "export_manifest.yaml"))
    stage = Usd.Stage.Open(root)
    cam = UsdGeom.Camera(stage.GetPrimAtPath("/World/Camera/SequenceCamera"))
    assert cam.GetFocalLengthAttr().Get(1010) == 85.0
    assert held is not None


def test_a_cache_at_another_fps_warns(tmp_path):
    """Composed in the shot view a 24 fps cache is time-scaled; in the clip view it is not."""
    seq_dir, _, _ = _sequence(tmp_path)
    with pytest.warns(SequenceWarning, match="shot010.*Baron cache is 24 fps, sequence is 30 fps"):
        _attach_cache(seq_dir, "shot010", "Baron", range(0, 50), lambda f: 0.0, fps=24.0)


# --- a bad cache is refused before anything is saved -----------------------

def test_a_cache_with_the_wrong_default_prim_is_refused_before_it_is_saved(tmp_path):
    seq_dir, root, _ = _sequence(tmp_path)
    anim = os.path.join(seq_dir, "shots", "shot010", "shot010_animation.usda")
    aggregator = os.path.join(seq_dir, "SEQ010_animation.usda")
    before = open(aggregator, "rb").read()
    with pytest.raises(ValueError, match="shot010.*Baron.*Baron_rig"):
        _attach_cache(seq_dir, "shot010", "Baron", range(0, 50), lambda f: 0.0, root="Baron_rig")
    layer = Sdf.Layer.OpenAsAnonymous(anim)
    spec = layer.GetPrimAtPath("/World/Characters/Baron")
    assert spec is None or "Anim_v001" not in (
        spec.variantSets.get("Representation").variants.keys() if spec.variantSets.get("Representation") else [])
    assert open(aggregator, "rb").read() == before
    # and the sequence is still usable: the next good cache attaches and rebuilds
    _attach_cache(seq_dir, "shot010", "Baron", range(0, 50), lambda f: -1.0)


def test_a_missing_cache_is_refused_before_it_is_saved(tmp_path):
    seq_dir, _, _ = _sequence(tmp_path)
    with pytest.raises(ValueError, match="shot010.*Baron.*missing"):
        add_animation(os.path.join(seq_dir, "shots", "shot010"), "shot010",
                      animations=[ShotAsset("Baron", str(tmp_path / "nope.usda"), "Characters")])


# --- camera and environment stay with layout ---------------------------------

def test_add_animation_on_a_sequence_shot_skips_the_camera(tmp_path, capsys):
    seq_dir, root, _ = _sequence(tmp_path)
    baron = _write_animated(str(tmp_path / "anim" / "Baron.usda"), "Baron", range(0, 50), lambda f: -1.0)
    cam = _write_animated(str(tmp_path / "anim" / "CamA.usda"), "CamA", range(0, 50), lambda f: 0.0)
    for path in (baron, cam):
        layer = Sdf.Layer.FindOrOpen(path)
        layer.startTimeCode, layer.endTimeCode = 0, 49
        layer.Save()
    shot_dir = os.path.join(seq_dir, "shots", "shot010")
    add_animation(shot_dir, "shot010", animations=[ShotAsset("Baron", baron, "Characters"),
                                                   ShotAsset("CamA", cam, "Camera")])
    assert "Skipping 'CamA': Camera is owned by the layout layer in a sequence" in capsys.readouterr().out
    layer = Sdf.Layer.OpenAsAnonymous(os.path.join(shot_dir, "shot010_animation.usda"))
    assert layer.GetPrimAtPath("/World/Characters/Baron") is not None
    assert layer.GetPrimAtPath("/World/Camera/CamA") is None


def test_add_animation_with_only_layout_owned_assets_is_an_error(tmp_path):
    seq_dir, _, _ = _sequence(tmp_path)
    cam = _write_animated(str(tmp_path / "anim" / "CamA.usda"), "CamA", range(0, 50), lambda f: 0.0)
    with pytest.raises(ValueError, match="No animation to add"):
        add_animation(os.path.join(seq_dir, "shots", "shot010"), "shot010",
                      animations=[ShotAsset("CamA", cam, "Camera")])


def test_sequence_for_shot_ignores_a_foreign_layout_sublayer(tmp_path):
    """An artist's `fx_layout.usda` ends in `_layout.usda` too; only a real sequence counts."""
    seq_dir, _, baron = _sequence(tmp_path)
    standalone = os.path.join(str(tmp_path), "lone")
    root = scaffold_shot(standalone, "lone", assets=[ShotAsset("Baron", baron, "Characters")])
    layer = Sdf.Layer.FindOrOpen(root)
    layer.subLayerPaths.insert(0, "./fx_layout.usda"); layer.Save()
    assert sequence_for_shot(standalone, "lone") is None

    shot_dir = os.path.join(seq_dir, "shots", "shot010")
    shot_root = Sdf.Layer.FindOrOpen(os.path.join(shot_dir, "shot010.usda"))
    shot_root.subLayerPaths.insert(0, "./fx_layout.usda"); shot_root.Save()
    owner = sequence_for_shot(shot_dir, "shot010")
    assert (os.path.normcase(owner[0]), owner[1]) == (os.path.normcase(seq_dir), "SEQ010")
