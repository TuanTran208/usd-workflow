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
