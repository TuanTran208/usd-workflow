import os
import pytest
from pxr import Sdf, Usd, UsdGeom
from src.usd_pipeline.shot_table import ShotEntry, ShotTable
from src.usd_pipeline.sequence_clips import ClipSlot, build_slots, clip_active, clip_times, write_clip_manifest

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
    assert manifest.GetAttributeAtPath("/Baron.height").default == pytest.approx(1.8)   # float32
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
    # the cache has no `height` either, so the layout's sampled `height` is uncovered there too
    assert warnings == ["/Baron.height has no samples in cache.usda",
                        "/Baron.wiggle has no samples in layout.usda"]
