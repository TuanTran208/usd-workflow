import pytest
import yaml

from src.usd_pipeline.config import (
    ConfigError,
    USDExportConfig,
    load_default_config,
    to_options_string,
)


def write_config(tmp_path, data):
    path = tmp_path / "export_config.yaml"
    path.write_text(yaml.dump(data), encoding="utf-8")
    return str(path)


# Every option key accepted by the `file -typ "USD Export"` translator, taken
# from a working command. mayaUSDExport accepts a *different* set (selection,
# append, filterTypes, exportRoots, usdModelRootOverridePath), so the schema
# must not drift back toward those.
TRANSLATOR_OPTIONS = {
    "exportUVs", "exportSkels", "exportSkin", "exportBlendShapes",
    "exportDisplayColor", "exportColorSets", "exportComponentTags",
    "defaultMeshScheme", "animation", "eulerFilter", "staticSingleSample",
    "startTime", "endTime", "frameStride", "frameSample", "defaultUSDFormat",
    "rootPrim", "rootPrimType", "defaultPrim", "exportMaterials", "shadingMode",
    "convertMaterialsTo", "exportAssignedMaterials", "exportRelativeTextures",
    "exportInstances", "exportVisibility", "mergeTransformAndShape",
    "includeEmptyTransforms", "stripNamespaces", "worldspace",
    "exportStagesAsRefs", "excludeExportTypes", "legacyMaterialScope",
}


def test_schema_declares_only_translator_options():
    declared = set(load_default_config().flags_for())

    assert declared <= TRANSLATOR_OPTIONS, (
        f"not valid for the USD Export translator: "
        f"{sorted(declared - TRANSLATOR_OPTIONS)}"
    )


# --- flag merging ---------------------------------------------------------

def test_defaults_are_flattened_into_export_options(tmp_path):
    path = write_config(tmp_path, {
        "defaults": {"geometry": {"exportUVs": 1, "exportSkels": "none"}},
    })
    config = USDExportConfig.load_from_yaml(path)

    flags = config.flags_for(asset_type=None, pipeline_step=None)

    assert flags["exportUVs"] == 1
    assert flags["exportSkels"] == "none"


def test_unlisted_flags_keep_their_dataclass_defaults(tmp_path):
    path = write_config(tmp_path, {"defaults": {"geometry": {"exportUVs": 0}}})
    config = USDExportConfig.load_from_yaml(path)

    flags = config.flags_for(asset_type=None, pipeline_step=None)

    assert flags["exportUVs"] == 0
    assert "exportColorSets" in flags, "unannotated fields must be real dataclass fields"


def test_asset_type_override_beats_defaults(tmp_path):
    path = write_config(tmp_path, {
        "defaults": {"geometry": {"exportSkels": "none"}},
        "asset_types": {
            "Character": {"overrides": {"geometry": {"exportSkels": "auto"}}},
        },
    })
    config = USDExportConfig.load_from_yaml(path)

    assert config.flags_for("Character", None)["exportSkels"] == "auto"
    assert config.flags_for(None, None)["exportSkels"] == "none"


def test_pipeline_step_override_beats_asset_type(tmp_path):
    path = write_config(tmp_path, {
        "defaults": {"animation": {"animation": 0}},
        "asset_types": {
            "Character": {"overrides": {"animation": {"animation": 0}}},
        },
        "pipeline_steps": {
            "animation": {"overrides": {"animation": {"animation": 1}}},
        },
    })
    config = USDExportConfig.load_from_yaml(path)

    assert config.flags_for("Character", "animation")["animation"] == 1
    assert config.flags_for("Character", None)["animation"] == 0


def test_unknown_asset_type_raises(tmp_path):
    path = write_config(tmp_path, {"asset_types": {"Prop": {}}})
    config = USDExportConfig.load_from_yaml(path)

    with pytest.raises(ConfigError, match="Vehicle"):
        config.flags_for("Vehicle", None)


def test_unknown_pipeline_step_raises(tmp_path):
    path = write_config(tmp_path, {"pipeline_steps": {"layout": {}}})
    config = USDExportConfig.load_from_yaml(path)

    with pytest.raises(ConfigError, match="fx"):
        config.flags_for(None, "fx")


# --- validation -----------------------------------------------------------

def test_unknown_flag_in_defaults_raises(tmp_path):
    path = write_config(tmp_path, {"defaults": {"geometry": {"exportUVz": 1}}})

    with pytest.raises(ConfigError, match="exportUVz"):
        USDExportConfig.load_from_yaml(path)


def test_mayausdexport_only_flag_is_rejected(tmp_path):
    """`selection` is a mayaUSDExport flag; the file translator has no such option."""
    path = write_config(tmp_path, {"defaults": {"general": {"selection": 1}}})

    with pytest.raises(ConfigError, match="selection"):
        USDExportConfig.load_from_yaml(path)


def test_unknown_flag_in_asset_type_override_raises(tmp_path):
    path = write_config(tmp_path, {
        "asset_types": {
            "Character": {"overrides": {"geometry": {"exportSkelz": "auto"}}},
        },
    })

    with pytest.raises(ConfigError, match="exportSkelz"):
        USDExportConfig.load_from_yaml(path)


def test_unknown_section_raises(tmp_path):
    path = write_config(tmp_path, {"defaults": {"geomtry": {"exportUVs": 1}}})

    with pytest.raises(ConfigError, match="geomtry"):
        USDExportConfig.load_from_yaml(path)


# --- options string -------------------------------------------------------

def test_options_string_starts_with_a_separator():
    assert to_options_string({"exportUVs": 1}) == ";exportUVs=1"


def test_options_string_joins_pairs_with_semicolons():
    assert to_options_string({"exportUVs": 1, "eulerFilter": 0}) == ";exportUVs=1;eulerFilter=0"


def test_options_string_brackets_lists():
    result = to_options_string({"convertMaterialsTo": ["UsdPreviewSurface"]})

    assert result == ";convertMaterialsTo=[UsdPreviewSurface]"


def test_options_string_renders_an_empty_list_as_empty_brackets():
    assert to_options_string({"excludeExportTypes": []}) == ";excludeExportTypes=[]"


def test_options_string_renders_an_empty_string_flag():
    assert to_options_string({"rootPrim": ""}) == ";rootPrim="


def test_options_string_for_the_default_character_animation_export():
    options = to_options_string(load_default_config().flags_for("Character", "animation"))

    assert ";exportSkels=auto" in options
    assert ";exportBlendShapes=1" in options
    assert ";animation=1" in options
    assert ";convertMaterialsTo=[UsdPreviewSurface]" in options


# --- classification -------------------------------------------------------

def classify_config(tmp_path):
    return USDExportConfig.load_from_yaml(write_config(tmp_path, {
        "fallback_asset_type": "Prop",
        "asset_types": {
            "Character": {
                "match": {
                    "path_contains": ["/characters/"],
                    "group_contains": ["CHR"],
                },
            },
            "Environment": {
                "match": {
                    "path_contains": ["/environments/", "/env/"],
                    "group_contains": ["ENV"],
                },
            },
            "Prop": {"match": {"group_contains": ["PRP"]}},
        },
    }))


def test_classify_matches_reference_path(tmp_path):
    config = classify_config(tmp_path)

    result = config.classify("D:/show/assets/characters/hero.ma", [])

    assert result == "Character"


def test_classify_is_case_insensitive(tmp_path):
    config = classify_config(tmp_path)

    assert config.classify("D:/show/Assets/ENVIRONMENTS/street.ma", []) == "Environment"
    assert config.classify(None, ["chr_hero_grp"]) == "Character"


def test_classify_falls_back_to_group_names_when_path_does_not_match(tmp_path):
    config = classify_config(tmp_path)

    result = config.classify("D:/show/assets/misc/thing.ma", ["ENV_street_GRP"])

    assert result == "Environment"


def test_classify_prefers_path_over_group_name(tmp_path):
    config = classify_config(tmp_path)

    result = config.classify("D:/show/assets/characters/hero.ma", ["ENV_street_GRP"])

    assert result == "Character"


def test_classify_returns_fallback_when_nothing_matches(tmp_path):
    config = classify_config(tmp_path)

    assert config.classify(None, []) == "Prop"


# --- shipped default config ----------------------------------------------

def test_default_config_loads_and_defines_the_core_asset_types():
    config = load_default_config()

    assert set(config.asset_types) >= {"Character", "Prop", "Environment"}
    assert set(config.pipeline_steps) >= {"layout", "animation"}


def test_default_config_enables_skeletons_for_characters_only():
    config = load_default_config()

    assert config.flags_for("Character", "animation")["exportSkels"] == "auto"
    assert config.flags_for("Environment", "layout")["exportSkels"] == "none"


def test_save_and_reload_round_trips(tmp_path):
    config = load_default_config()
    out = str(tmp_path / "roundtrip.yaml")

    config.save_to_yaml(out)
    reloaded = USDExportConfig.load_from_yaml(out)

    assert reloaded.flags_for("Character", "animation") == config.flags_for("Character", "animation")
    assert reloaded.classify(None, ["CHR_hero_GRP"]) == "Character"
