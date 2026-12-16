"""Selection and bake rules in the export config.

These live beside `overrides` rather than inside it: `_validate_overrides`
guarantees every key under `overrides` is a real USD Export translator flag,
and selection/bake settings are not translator flags.
"""

import pytest
import yaml

from src.usd_pipeline.config import (
    BakeRules,
    ConfigError,
    SelectionRules,
    USDExportConfig,
    load_default_config,
)


def write_config(tmp_path, data):
    path = tmp_path / "cfg.yaml"
    path.write_text(yaml.dump(data), encoding="utf-8")
    return str(path)


def test_asset_type_defaults_to_empty_selection_rules():
    """A type with no `selection:` block keeps today's whole-namespace behavior."""
    rules = load_default_config().asset_types["Prop"].selection

    assert rules.object_sets == []
    assert rules.include_groups == []
    assert rules.exclude_groups == []
    assert rules.has_seed is False


def test_selection_rules_load_from_yaml(tmp_path):
    path = write_config(tmp_path, {
        "asset_types": {
            "Character": {
                "selection": {
                    "object_sets": ["EXPORT_ANIMATION_SET"],
                    "include_groups": ["geo_grp"],
                    "exclude_groups": ["rig_grp", "ctrl_grp"],
                },
            },
        },
    })

    rules = USDExportConfig.load_from_yaml(path).asset_types["Character"].selection

    assert rules.object_sets == ["EXPORT_ANIMATION_SET"]
    assert rules.include_groups == ["geo_grp"]
    assert rules.exclude_groups == ["rig_grp", "ctrl_grp"]
    assert rules.has_seed is True


def test_has_seed_is_true_for_include_groups_alone(tmp_path):
    path = write_config(tmp_path, {
        "asset_types": {"Character": {"selection": {"include_groups": ["geo_grp"]}}},
    })

    assert USDExportConfig.load_from_yaml(path).asset_types["Character"].selection.has_seed


def test_unknown_selection_key_is_rejected(tmp_path):
    path = write_config(tmp_path, {
        "asset_types": {"Character": {"selection": {"objectsets": ["X"]}}},
    })

    with pytest.raises(ConfigError) as excinfo:
        USDExportConfig.load_from_yaml(path)

    assert "objectsets" in str(excinfo.value)
    assert "object_sets" in str(excinfo.value)


def test_bake_rules_default_to_joints_and_transforms():
    rules = load_default_config().asset_types["Prop"].bake

    assert rules.types == ["joint"]
    assert rules.attributes == ["translate", "rotate", "scale"]
    assert rules.sample_by == 1.0


def test_bake_rules_load_from_yaml(tmp_path):
    path = write_config(tmp_path, {
        "asset_types": {
            "Character": {"bake": {"types": ["joint", "transform"], "sample_by": 0.5}},
        },
    })

    rules = USDExportConfig.load_from_yaml(path).asset_types["Character"].bake

    assert rules.types == ["joint", "transform"]
    assert rules.sample_by == 0.5
    assert rules.attributes == ["translate", "rotate", "scale"]


def test_unknown_bake_key_is_rejected(tmp_path):
    path = write_config(tmp_path, {
        "asset_types": {"Character": {"bake": {"enabled": True}}},
    })

    with pytest.raises(ConfigError) as excinfo:
        USDExportConfig.load_from_yaml(path)

    assert "enabled" in str(excinfo.value)


def test_selection_is_not_accepted_inside_overrides(tmp_path):
    """`overrides` holds translator flags only; a `selection` section there is a typo."""
    path = write_config(tmp_path, {
        "asset_types": {"Character": {"overrides": {"selection": {"object_sets": []}}}},
    })

    with pytest.raises(ConfigError) as excinfo:
        USDExportConfig.load_from_yaml(path)

    assert "unknown section 'selection'" in str(excinfo.value)


def test_round_trip_preserves_selection_and_bake(tmp_path):
    source = write_config(tmp_path, {
        "asset_types": {
            "Character": {
                "selection": {"object_sets": ["EXPORT_ANIMATION_SET"],
                              "exclude_groups": ["rig_grp"]},
                "bake": {"sample_by": 0.25},
            },
        },
    })
    config = USDExportConfig.load_from_yaml(source)
    out = str(tmp_path / "out.yaml")

    config.save_to_yaml(out)
    reloaded = USDExportConfig.load_from_yaml(out)

    assert reloaded.asset_types["Character"].selection.object_sets == ["EXPORT_ANIMATION_SET"]
    assert reloaded.asset_types["Character"].selection.exclude_groups == ["rig_grp"]
    assert reloaded.asset_types["Character"].bake.sample_by == 0.25


def test_shipped_config_gives_character_the_animation_set():
    rules = load_default_config().asset_types["Character"].selection

    assert "EXPORT_ANIMATION_SET" in rules.object_sets
    assert "rig_grp" in rules.exclude_groups


def test_shipped_config_root_prim_is_a_parent_path_only():
    """rootPrim is now a prefix; the namespace supplies the leaf."""
    flags = load_default_config().flags_for("Character", "animation")

    assert flags["rootPrim"] == "Characters"
