"""Shot scaffold tests: layer structure, the default prim, and the animation layer.

USD is importable here (Maya is not), so these compose real stages off real
files in a temp directory rather than faking anything. Asset payloads are
one-prim .usda files carrying a marker child, which is how a test can tell
which representation actually composed.
"""

import os
import tempfile

import pytest
import yaml
from pxr import Sdf, Usd, UsdGeom

from src.usd_pipeline.scaffold_shot import (
    ShotAsset,
    add_animation,
    animation_versions,
    read_manifest,
    scaffold_shot,
    set_representation,
)


def _write_asset(path: str, marker: str) -> str:
    """A minimal publishable asset: `/Asset` with one identifying child.

    The default prim matters — the shot payloads the file without naming a
    prim, so a file without one composes to nothing.
    """
    os.makedirs(os.path.dirname(path), exist_ok=True)
    stage = Usd.Stage.CreateNew(path)
    prim = UsdGeom.Xform.Define(stage, "/Asset").GetPrim()
    UsdGeom.Xform.Define(stage, f"/Asset/{marker}")
    stage.SetDefaultPrim(prim)
    stage.GetRootLayer().Save()
    return path


def _shot(temp_dir: str, extra_assets=()):
    """A scaffolded one-character shot, plus the paths a test needs."""
    layout_asset = _write_asset(os.path.join(temp_dir, "publish", "Kena_001.usda"),
                                "LayoutMarker")
    assets = [ShotAsset("Kena_001", layout_asset, "Characters")]
    assets.extend(extra_assets)
    shot_dir = os.path.join(temp_dir, "shot_030")
    root = scaffold_shot(shot_dir, "shot_030", assets=assets, frame_range=(0, 88), fps=30)
    return shot_dir, root


# --- the root layer -------------------------------------------------------

def test_root_layer_declares_shot_as_its_default_prim():
    """Omniverse anchors an import on the root layer's own defaultPrim.

    It is layer metadata, so it does not compose up out of the layout
    sublayer that defines /World — the root has to say it itself.
    """
    with tempfile.TemporaryDirectory() as temp_dir:
        _, root = _shot(temp_dir)

        assert Sdf.Layer.FindOrOpen(root).defaultPrim == "World"


def test_root_layer_sublayers_lighting_animation_layout_strongest_first():
    with tempfile.TemporaryDirectory() as temp_dir:
        _, root = _shot(temp_dir)

        layer = Sdf.Layer.FindOrOpen(root)  # the list proxy expires with the layer
        sublayers = list(layer.subLayerPaths)

        assert len(sublayers) == 3
        assert "shot_030_lighting.usda" in sublayers[0]
        assert "shot_030_animation.usda" in sublayers[1]
        assert "shot_030_layout.usda" in sublayers[2]


def test_the_layout_payload_composes_onto_the_asset_prim():
    with tempfile.TemporaryDirectory() as temp_dir:
        _, root = _shot(temp_dir)

        stage = Usd.Stage.Open(root)
        prim = stage.GetPrimAtPath("/World/Characters/Kena_001")

        assert prim.IsValid()
        assert prim.GetVariantSet("Representation").GetVariantSelection() == "Layout"
        assert stage.GetPrimAtPath("/World/Characters/Kena_001/LayoutMarker")


# --- the animation layer --------------------------------------------------

def test_add_animation_writes_an_anim_variant_into_the_animation_layer():
    with tempfile.TemporaryDirectory() as temp_dir:
        shot_dir, _ = _shot(temp_dir)
        cache = _write_asset(os.path.join(temp_dir, "anim", "Kena_001.usda"),
                             "AnimMarker")

        add_animation(shot_dir, "shot_030",
                      animations=[ShotAsset("Kena_001", cache, "Characters")])

        layer = Sdf.Layer.FindOrOpen(
            os.path.join(shot_dir, "shot_030_animation.usda"))
        spec = layer.GetPrimAtPath("/World/Characters/Kena_001")
        assert "Anim_v001" in spec.variantSets["Representation"].variants
        assert spec.variantSelections["Representation"] == "Anim_v001"


def test_the_anim_variant_replaces_the_layout_arc_on_the_composed_stage():
    """The whole point: one arc composes, and the animation layer picks it.

    The prim path is unchanged, the layout payload is gone rather than loaded
    alongside, and the cache is what fills the prim.
    """
    with tempfile.TemporaryDirectory() as temp_dir:
        shot_dir, root = _shot(temp_dir)
        cache = _write_asset(os.path.join(temp_dir, "anim", "Kena_001.usda"),
                             "AnimMarker")

        add_animation(shot_dir, "shot_030",
                      animations=[ShotAsset("Kena_001", cache, "Characters")])

        stage = Usd.Stage.Open(root)
        prim = stage.GetPrimAtPath("/World/Characters/Kena_001")
        assert prim.GetVariantSet("Representation").GetVariantSelection() == "Anim_v001"
        assert stage.GetPrimAtPath("/World/Characters/Kena_001/AnimMarker")
        assert not stage.GetPrimAtPath("/World/Characters/Kena_001/LayoutMarker")


def test_a_second_pass_versions_that_asset_and_leaves_the_others_alone():
    with tempfile.TemporaryDirectory() as temp_dir:
        crate = _write_asset(os.path.join(temp_dir, "publish", "crate_01.usda"),
                             "LayoutMarker")
        shot_dir, _ = _shot(temp_dir, [ShotAsset("crate_01", crate, "Props")])
        kena_cache = _write_asset(os.path.join(temp_dir, "anim", "Kena_001.usda"),
                                  "AnimMarker")
        crate_cache = _write_asset(os.path.join(temp_dir, "anim", "crate_01.usda"),
                                   "AnimMarker")

        add_animation(shot_dir, "shot_030", animations=[
            ShotAsset("Kena_001", kena_cache, "Characters"),
            ShotAsset("crate_01", crate_cache, "Props"),
        ])
        add_animation(shot_dir, "shot_030",
                      animations=[ShotAsset("Kena_001", kena_cache, "Characters")])

        assert animation_versions(shot_dir, "shot_030") == {
            "Kena_001": ["Anim_v001", "Anim_v002"],
            "crate_01": ["Anim_v001"],
        }


def test_the_older_anim_version_stays_selectable():
    with tempfile.TemporaryDirectory() as temp_dir:
        shot_dir, root = _shot(temp_dir)
        first = _write_asset(os.path.join(temp_dir, "anim", "v001.usda"), "First")
        second = _write_asset(os.path.join(temp_dir, "anim", "v002.usda"), "Second")

        add_animation(shot_dir, "shot_030",
                      animations=[ShotAsset("Kena_001", first, "Characters")])
        add_animation(shot_dir, "shot_030",
                      animations=[ShotAsset("Kena_001", second, "Characters")])
        set_representation(shot_dir, "shot_030", "Kena_001", "Anim_v001")

        stage = Usd.Stage.Open(root)
        assert stage.GetPrimAtPath("/World/Characters/Kena_001/First")
        assert not stage.GetPrimAtPath("/World/Characters/Kena_001/Second")


def test_set_representation_switches_back_to_the_layout_arc():
    with tempfile.TemporaryDirectory() as temp_dir:
        shot_dir, root = _shot(temp_dir)
        cache = _write_asset(os.path.join(temp_dir, "anim", "Kena_001.usda"),
                             "AnimMarker")
        add_animation(shot_dir, "shot_030",
                      animations=[ShotAsset("Kena_001", cache, "Characters")])

        set_representation(shot_dir, "shot_030", "Kena_001", "Layout")

        stage = Usd.Stage.Open(root)
        assert stage.GetPrimAtPath("/World/Characters/Kena_001/LayoutMarker")
        assert not stage.GetPrimAtPath("/World/Characters/Kena_001/AnimMarker")


def test_set_representation_refuses_an_unknown_variant():
    with tempfile.TemporaryDirectory() as temp_dir:
        shot_dir, _ = _shot(temp_dir)
        cache = _write_asset(os.path.join(temp_dir, "anim", "Kena_001.usda"),
                             "AnimMarker")
        add_animation(shot_dir, "shot_030",
                      animations=[ShotAsset("Kena_001", cache, "Characters")])

        with pytest.raises(ValueError) as error:
            set_representation(shot_dir, "shot_030", "Kena_001", "Anim_v009")

        assert "Anim_v001" in str(error.value)


def test_add_animation_refuses_an_asset_the_layout_does_not_have():
    """An over on a path no layout prim occupies composes to nothing.

    Silence there is the expensive failure — the animator's cache is simply
    absent from the shot — so the name is checked against the layout instead.
    """
    with tempfile.TemporaryDirectory() as temp_dir:
        shot_dir, _ = _shot(temp_dir)
        cache = _write_asset(os.path.join(temp_dir, "anim", "typo.usda"), "AnimMarker")

        with pytest.raises(ValueError) as error:
            add_animation(shot_dir, "shot_030",
                          animations=[ShotAsset("Kena_002", cache, "Characters")])

        assert "Kena_002" in str(error.value)
        assert "Kena_001" in str(error.value)


def test_add_animation_leaves_the_lighting_layer_and_layout_untouched():
    with tempfile.TemporaryDirectory() as temp_dir:
        shot_dir, _ = _shot(temp_dir)
        lighting = os.path.join(shot_dir, "shot_030_lighting.usda")
        before = open(lighting, encoding="utf-8").read()
        cache = _write_asset(os.path.join(temp_dir, "anim", "Kena_001.usda"),
                             "AnimMarker")

        add_animation(shot_dir, "shot_030",
                      animations=[ShotAsset("Kena_001", cache, "Characters")])

        assert open(lighting, encoding="utf-8").read() == before


def test_add_animation_takes_the_frame_range_from_a_manifest_to_the_root_layer():
    """Only the root layer's time codes reach the composed stage.

    Animation is what gives a shot its real range, so a manifest that carries
    one updates the root — writing it into the animation sublayer would
    compose to nothing.
    """
    with tempfile.TemporaryDirectory() as temp_dir:
        shot_dir, root = _shot(temp_dir)
        cache = _write_asset(os.path.join(temp_dir, "anim", "Kena_001.usda"),
                             "AnimMarker")
        manifest = os.path.join(temp_dir, "anim", "export_manifest.yaml")
        open(manifest, "w", encoding="utf-8").write(yaml.safe_dump({
            "pipeline_step": "animation",
            "frame_range": [1001.0, 1150.0],
            "fps": 24.0,
            "assets": [{"namespace": "Kena_001", "asset_type": "Character",
                        "path": cache.replace("\\", "/")}],
        }))

        add_animation(shot_dir, "shot_030", manifest=manifest)

        stage = Usd.Stage.Open(root)
        assert stage.GetStartTimeCode() == 1001.0
        assert stage.GetEndTimeCode() == 1150.0
        assert animation_versions(shot_dir, "shot_030") == {"Kena_001": ["Anim_v001"]}


# --- manifest resolution --------------------------------------------------

def test_read_manifest_finds_a_prefixed_manifest_in_a_directory():
    """`export_assets(prefix="sh010_")` prefixes its manifest too.

    Chaining off a directory has to keep working without the caller repeating
    the prefix it already gave the export.
    """
    with tempfile.TemporaryDirectory() as temp_dir:
        path = os.path.join(temp_dir, "sh010_export_manifest.yaml")
        open(path, "w", encoding="utf-8").write(yaml.safe_dump({
            "frame_range": [0, 88], "fps": 30,
            "assets": [{"namespace": "Kena_001", "asset_type": "Character",
                        "path": "D:/publish/Kena_001.usd"}],
        }))

        assets, settings = read_manifest(temp_dir)

        assert [asset.name for asset in assets] == ["Kena_001"]
        assert assets[0].category == "Characters"
        assert (settings.start, settings.end, settings.fps) == (0.0, 88.0, 30.0)


def test_read_manifest_refuses_a_directory_holding_several_manifests():
    with tempfile.TemporaryDirectory() as temp_dir:
        for name in ("sh010_export_manifest.yaml", "sh020_export_manifest.yaml"):
            open(os.path.join(temp_dir, name), "w", encoding="utf-8").write("assets: []")

        with pytest.raises(ValueError) as error:
            read_manifest(temp_dir)

        assert "sh010_export_manifest.yaml" in str(error.value)
        assert "sh020_export_manifest.yaml" in str(error.value)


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

        composed_stage = Usd.Stage.Open(root)
        composed = composed_stage.GetPrimAtPath("/World/Characters/Kena_001")
        assert composed.GetTypeName() == "SkelRoot"
        content = Sdf.Layer.FindOrOpen(
            os.path.join(shot_dir, "layout", "shot_030_layout_v001.usda"))
        assert content.GetPrimAtPath("/World/Characters/Kena_001").typeName == ""
