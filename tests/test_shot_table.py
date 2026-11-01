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

def test_a_repeated_shot_name_is_an_error(tmp_path):
    with pytest.raises(ValueError, match="shot name 'shot010' appears more than once"):
        write_shot_table(str(tmp_path / "t.yaml"),
                         ShotTable("SEQ010", 30.0, [_entry("shot010", 1001, 1050), _entry("shot010", 1051, 1120)]))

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
