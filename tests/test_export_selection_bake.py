"""End-to-end wiring: selection, baking, undo restore, and rootPrim.

The scene mirrors a rigged character. `undo_calls` on the fake records bake,
export, chunk and undo in order, which is how the bake-before-export and
undo-after-export orderings are asserted.
"""

import pytest
import yaml

from src.usd_pipeline import baking, export_maya_to_usd as exporter, node_selection
from src.usd_pipeline.config import SelectionRules


MODULES = (exporter, node_selection, baking)

SCENE = {
    "scene": [
        "|Kena_01:root", "|Kena_01:root|Kena_01:geo_grp",
        "|Kena_01:root|Kena_01:geo_grp|Kena_01:body_geo",
        "|Kena_01:root|Kena_01:rig_grp",
        "|Kena_01:root|Kena_01:rig_grp|Kena_01:ik_ctrl",
        "|Kena_01:root|Kena_01:skel_grp",
        "|Kena_01:root|Kena_01:skel_grp|Kena_01:hip_jnt",
    ],
    "children": {
        "|Kena_01:root": ["|Kena_01:root|Kena_01:geo_grp",
                          "|Kena_01:root|Kena_01:rig_grp",
                          "|Kena_01:root|Kena_01:skel_grp"],
        "|Kena_01:root|Kena_01:geo_grp":
            ["|Kena_01:root|Kena_01:geo_grp|Kena_01:body_geo"],
        "|Kena_01:root|Kena_01:rig_grp":
            ["|Kena_01:root|Kena_01:rig_grp|Kena_01:ik_ctrl"],
        "|Kena_01:root|Kena_01:skel_grp":
            ["|Kena_01:root|Kena_01:skel_grp|Kena_01:hip_jnt"],
    },
    "sets": {"Kena_01:EXPORT_ANIMATION_SET":
             ["|Kena_01:root|Kena_01:skel_grp|Kena_01:hip_jnt"]},
    "types": {"|Kena_01:root|Kena_01:skel_grp|Kena_01:hip_jnt": "joint",
              "|Kena_01:root|Kena_01:geo_grp|Kena_01:body_geo": "mesh",
              "|Kena_01:root|Kena_01:rig_grp|Kena_01:ik_ctrl": "transform"},
}


def parse_options(options: str) -> dict:
    parsed = {}
    for pair in options.split(";"):
        if not pair:
            continue
        key, _, value = pair.partition("=")
        parsed[key] = value
    return parsed


@pytest.fixture
def maya(fake_maya):
    def _install(**overrides):
        data = dict(SCENE)
        data.update(overrides)
        return fake_maya(MODULES, **data)
    return _install


# --- selection ------------------------------------------------------------

def test_character_export_selects_only_the_tagged_and_included_nodes(maya):
    fake = maya()

    exporter.export_asset("Kena_01", "D:/out/Kena_01.usd",
                          pipeline_step="animation", asset_type="Character")

    assert "|Kena_01:root|Kena_01:skel_grp|Kena_01:hip_jnt" in fake.selected
    assert "|Kena_01:root|Kena_01:geo_grp|Kena_01:body_geo" in fake.selected
    assert "|Kena_01:root|Kena_01:rig_grp|Kena_01:ik_ctrl" not in fake.selected


def test_selection_argument_overrides_the_asset_type_block(maya):
    """Wholesale replacement: rig_grp is no longer excluded."""
    fake = maya()

    exporter.export_asset("Kena_01", "D:/out/Kena_01.usd",
                          pipeline_step="layout", asset_type="Character",
                          selection=SelectionRules(include_groups=["rig_grp"]))

    assert fake.selected == ["|Kena_01:root|Kena_01:rig_grp",
                             "|Kena_01:root|Kena_01:rig_grp|Kena_01:ik_ctrl"]


def test_prop_export_still_takes_the_whole_namespace(maya):
    fake = maya()

    exporter.export_asset("Kena_01", "D:/out/Kena_01.usd",
                          pipeline_step="layout", asset_type="Prop")

    assert "|Kena_01:root|Kena_01:rig_grp|Kena_01:ik_ctrl" in fake.selected


def test_empty_selection_warns_and_skips_the_export(maya):
    fake = maya(sets={})

    exporter.export_asset("Kena_01", "D:/out/Kena_01.usd",
                          pipeline_step="animation", asset_type="Character",
                          selection=SelectionRules(object_sets=["MISSING_SET"]))

    assert fake.file_calls == []
    assert fake.warnings


# --- baking ---------------------------------------------------------------

def test_joints_are_baked_before_the_export(maya):
    fake = maya()

    exporter.export_asset("Kena_01", "D:/out/Kena_01.usd",
                          pipeline_step="animation", asset_type="Character")

    kinds = [kind for kind, _ in fake.undo_calls]
    assert kinds.index("bake") < kinds.index("export")


def test_only_joints_in_the_selection_are_baked(maya):
    fake = maya()

    exporter.export_asset("Kena_01", "D:/out/Kena_01.usd",
                          pipeline_step="animation", asset_type="Character")

    assert fake.bake_calls[0]["nodes"] == \
        ["|Kena_01:root|Kena_01:skel_grp|Kena_01:hip_jnt"]


def test_bake_uses_the_playback_range(maya):
    fake = maya(playback=(5.0, 88.0))

    exporter.export_asset("Kena_01", "D:/out/Kena_01.usd",
                          pipeline_step="animation", asset_type="Character")

    assert fake.bake_calls[0]["time"] == (5.0, 88.0)


def test_static_steps_do_not_bake(maya):
    """No `animation` flag, nothing to bake, and the scene stays untouched."""
    fake = maya()

    exporter.export_asset("Kena_01", "D:/out/Kena_01.usd",
                          pipeline_step="layout", asset_type="Character")

    assert fake.bake_calls == []
    assert ("undo", None) not in fake.undo_calls


# --- scene restore --------------------------------------------------------

def test_the_scene_is_restored_after_the_export(maya):
    fake = maya()

    exporter.export_asset("Kena_01", "D:/out/Kena_01.usd",
                          pipeline_step="animation", asset_type="Character")

    kinds = [kind for kind, _ in fake.undo_calls]
    assert kinds == ["openChunk", "bake", "export", "closeChunk", "undo"]


def test_restore_scene_false_leaves_the_bake_in_place(maya):
    fake = maya()

    exporter.export_asset("Kena_01", "D:/out/Kena_01.usd",
                          pipeline_step="animation", asset_type="Character",
                          restore_scene=False)

    assert fake.bake_calls
    assert ("undo", None) not in fake.undo_calls


def test_restore_without_an_undo_queue_raises_before_baking(maya):
    """Discovering this after baking would mean the rig is already gone."""
    fake = maya(undo_enabled=False)

    with pytest.raises(RuntimeError) as excinfo:
        exporter.export_asset("Kena_01", "D:/out/Kena_01.usd",
                              pipeline_step="animation", asset_type="Character")

    assert "restore_scene" in str(excinfo.value)
    assert fake.bake_calls == []
    assert fake.file_calls == []


def test_undo_queue_is_not_required_when_not_restoring(maya):
    fake = maya(undo_enabled=False)

    exporter.export_asset("Kena_01", "D:/out/Kena_01.usd",
                          pipeline_step="animation", asset_type="Character",
                          restore_scene=False)

    assert fake.file_calls


def test_the_scene_is_restored_even_when_the_export_raises(maya):
    fake = maya()

    def boom(path, **kwargs):
        raise RuntimeError("translator exploded")

    fake.file = boom

    with pytest.raises(RuntimeError):
        exporter.export_asset("Kena_01", "D:/out/Kena_01.usd",
                              pipeline_step="animation", asset_type="Character")

    assert ("undo", None) in fake.undo_calls


# --- rootPrim -------------------------------------------------------------

def test_root_prim_is_the_namespace_under_the_configured_prefix(maya):
    fake = maya()

    exporter.export_asset("Kena_01", "D:/out/Kena_01.usd",
                          pipeline_step="animation", asset_type="Character")

    assert parse_options(fake.file_calls[0]["options"])["rootPrim"] == \
        "Characters/Kena_01"


def test_unnamespaced_export_uses_the_filename_and_needs_no_namespace(maya):
    """A T-pose asset in its own file, gathered by unprefixed rule names."""
    fake = maya(
        scene=["|root", "|root|geo_grp", "|root|geo_grp|body_geo",
               "|root|skel_grp", "|root|skel_grp|hip_jnt"],
        children={"|root": ["|root|geo_grp", "|root|skel_grp"],
                  "|root|geo_grp": ["|root|geo_grp|body_geo"],
                  "|root|skel_grp": ["|root|skel_grp|hip_jnt"]},
        sets={"EXPORT_ANIMATION_SET": ["|root|skel_grp|hip_jnt"]},
        types={"|root|skel_grp|hip_jnt": "joint",
               "|root|geo_grp|body_geo": "mesh"},
    )

    exporter.export_asset(None, "D:/out/Kena_Tpose.usd",
                          pipeline_step="layout", asset_type="Character")

    assert parse_options(fake.file_calls[0]["options"])["rootPrim"] == \
        "Characters/Kena_Tpose"
    assert "|root|skel_grp|hip_jnt" in fake.selected


# --- batch ----------------------------------------------------------------

def test_batch_export_keeps_root_prim_from_the_config(maya):
    """Many namespaces in one file: none of them can be its root.

    The fake's nodes are neither referenced nor grouped, so with no
    asset_type= this classifies as the Prop fallback and rootPrim stays
    whatever the config resolved. The invariant asserted is only that no
    namespace was appended.
    """
    fake = maya()

    exporter.export_assets(["Kena_01"], "D:/out/layout.usd",
                           pipeline_step="layout")

    root = parse_options(fake.file_calls[0]["options"])["rootPrim"]
    assert "Kena_01" not in root
