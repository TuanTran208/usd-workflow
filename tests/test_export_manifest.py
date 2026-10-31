"""Manifest naming and contents.

The manifest is the only thing that carries an asset's type forward to the
shot, so a batch that overwrites another batch's manifest loses the scopes for
one of them. `cmds` here only has to answer the two scene queries the manifest
asks about: the playback range and the time unit.
"""

from pathlib import Path

import pytest
import yaml

from src.usd_pipeline import export_maya_to_usd as exporter
from src.usd_pipeline.config import load_default_config


class FakeCmds:
    def __init__(self, playback=(1001.0, 1150.0), unit="film"):
        self._playback = playback
        self._unit = unit
        self.warnings = []

    def warning(self, message):
        self.warnings.append(message)

    def currentUnit(self, **kwargs):
        return self._unit

    def playbackOptions(self, **kwargs):
        if kwargs.get("minTime"):
            return self._playback[0]
        if kwargs.get("maxTime"):
            return self._playback[1]
        raise AssertionError(f"unexpected playbackOptions kwargs: {kwargs}")


@pytest.fixture
def fake_cmds(monkeypatch):
    fake = FakeCmds()
    monkeypatch.setattr(exporter, "cmds", fake)
    return fake


EXPORTED = [{
    "namespace": "Kena_001",
    "asset_type": "Character",
    "path": "D:\\temp\\sh010_Kena_001.usd",
    "root_prim": "Kena_001",
}]


def test_manifest_carries_the_same_prefix_as_the_files_it_describes(fake_cmds, tmp_path):
    """Two batches into one directory would otherwise share one manifest name."""
    exporter._write_manifest(Path(tmp_path), EXPORTED, "animation",
                             load_default_config(), prefix="sh010_")

    assert (tmp_path / "sh010_export_manifest.yaml").exists()
    assert not (tmp_path / "export_manifest.yaml").exists()


def test_manifest_without_a_prefix_keeps_the_plain_name(fake_cmds, tmp_path):
    exporter._write_manifest(Path(tmp_path), EXPORTED, "animation",
                             load_default_config())

    assert (tmp_path / "export_manifest.yaml").exists()


def test_an_animation_manifest_records_the_playback_range_and_fps(fake_cmds, tmp_path):
    path = exporter._write_manifest(Path(tmp_path), EXPORTED, "animation",
                                    load_default_config(), prefix="sh010_")

    manifest = yaml.safe_load(Path(path).read_text(encoding="utf-8"))

    assert manifest["frame_range"] == [1001.0, 1150.0]
    assert manifest["fps"] == 24.0
    assert manifest["assets"][0]["path"] == "D:/temp/sh010_Kena_001.usd"
