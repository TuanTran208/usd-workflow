"""rootPrim derivation and asset-type classification fallbacks."""

import pytest

from src.usd_pipeline import export_maya_to_usd as exporter
from src.usd_pipeline.config import load_default_config


def test_root_prim_joins_the_configured_prefix_and_the_namespace():
    assert exporter._root_prim("Kena_01", "D:/out/x.usd", "Characters") == \
        "Characters/Kena_01"


def test_root_prim_tolerates_a_trailing_colon():
    assert exporter._root_prim("Kena_01:", "D:/out/x.usd", "Characters") == \
        "Characters/Kena_01"


def test_root_prim_falls_back_to_the_filename_stem_without_a_namespace():
    assert exporter._root_prim(None, "D:/out/Kena_Tpose.usd", "Characters") == \
        "Characters/Kena_Tpose"


def test_root_prim_without_a_prefix_is_just_the_leaf():
    assert exporter._root_prim("Kena_01", "D:/out/x.usd", "") == "Kena_01"


def test_root_prim_strips_stray_slashes_from_the_prefix():
    assert exporter._root_prim("Kena_01", "D:/out/x.usd", "/Characters/") == \
        "Characters/Kena_01"


def test_nested_namespace_colons_are_sanitized():
    """`:` is illegal in a USD identifier."""
    assert exporter._root_prim("shot:Kena_01", "D:/out/x.usd", "Characters") == \
        "Characters/shot_Kena_01"


def test_filename_punctuation_is_sanitized():
    assert exporter._root_prim(None, "D:/out/Kena-Tpose v2.usd", "Characters") == \
        "Characters/Kena_Tpose_v2"


def test_leading_digit_gets_an_underscore():
    """A USD identifier cannot start with a digit."""
    assert exporter._sanitize_prim_name("01_kena") == "_01_kena"


def test_sanitize_never_returns_an_empty_name():
    assert exporter._sanitize_prim_name("!!!") == "___"


def test_classify_prefers_the_explicit_asset_type():
    result = exporter._classify(None, "D:/out/x.usd", load_default_config(),
                                "Character")

    assert result == "Character"


def test_classify_guesses_from_the_target_path_without_a_namespace(fake_maya):
    fake_maya([exporter], scene=[])

    result = exporter._classify(None, "D:/show/assets/characters/Kena_Tpose.usd",
                                load_default_config(), None)

    assert result == "Character"


def test_classify_normalizes_windows_separators_in_the_target_path(fake_maya):
    """`path_contains` uses forward slashes; Maya and os.path hand back both."""
    fake_maya([exporter], scene=[])

    result = exporter._classify(None, r"D:\show\assets\characters\Kena.usd",
                                load_default_config(), None)

    assert result == "Character"


def test_classify_falls_back_to_the_configured_default(fake_maya):
    fake_maya([exporter], scene=[])
    config = load_default_config()

    result = exporter._classify(None, "D:/out/mystery.usd", config, None)

    assert result == config.fallback_asset_type
