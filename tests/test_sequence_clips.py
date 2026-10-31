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
