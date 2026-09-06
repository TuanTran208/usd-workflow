"""Selection rule resolution.

The scene in `character_scene()` mirrors a rigged character: a tagged joint
set, a geo group, and a rig group that must never reach the USD file.
"""

import pytest

from src.usd_pipeline import node_selection
from src.usd_pipeline.config import ConfigError, SelectionRules


def character_scene():
    """Full paths, child map, sets and types for a Kena_01-style rig."""
    scene = [
        "|Kena_01:root", "|Kena_01:root|Kena_01:geo_grp",
        "|Kena_01:root|Kena_01:geo_grp|Kena_01:body_geo",
        "|Kena_01:root|Kena_01:rig_grp",
        "|Kena_01:root|Kena_01:rig_grp|Kena_01:ik_ctrl",
        "|Kena_01:root|Kena_01:rig_grp|Kena_01:helper_jnt",
        "|Kena_01:root|Kena_01:skel_grp",
        "|Kena_01:root|Kena_01:skel_grp|Kena_01:hip_jnt",
        "|Kena_01:root|Kena_01:skel_grp|Kena_01:hip_jnt|Kena_01:knee_jnt",
    ]
    children = {
        "|Kena_01:root": ["|Kena_01:root|Kena_01:geo_grp",
                          "|Kena_01:root|Kena_01:rig_grp",
                          "|Kena_01:root|Kena_01:skel_grp"],
        "|Kena_01:root|Kena_01:geo_grp": ["|Kena_01:root|Kena_01:geo_grp|Kena_01:body_geo"],
        "|Kena_01:root|Kena_01:rig_grp": ["|Kena_01:root|Kena_01:rig_grp|Kena_01:ik_ctrl",
                                          "|Kena_01:root|Kena_01:rig_grp|Kena_01:helper_jnt"],
        "|Kena_01:root|Kena_01:skel_grp": ["|Kena_01:root|Kena_01:skel_grp|Kena_01:hip_jnt"],
        "|Kena_01:root|Kena_01:skel_grp|Kena_01:hip_jnt":
            ["|Kena_01:root|Kena_01:skel_grp|Kena_01:hip_jnt|Kena_01:knee_jnt"],
    }
    sets = {"Kena_01:EXPORT_ANIMATION_SET": [
        "|Kena_01:root|Kena_01:skel_grp|Kena_01:hip_jnt",
        "|Kena_01:root|Kena_01:skel_grp|Kena_01:knee_jnt",
    ]}
    types = {
        "|Kena_01:root|Kena_01:geo_grp|Kena_01:body_geo": "mesh",
        "|Kena_01:root|Kena_01:skel_grp|Kena_01:hip_jnt": "joint",
        "|Kena_01:root|Kena_01:skel_grp|Kena_01:hip_jnt|Kena_01:knee_jnt": "joint",
        "|Kena_01:root|Kena_01:rig_grp|Kena_01:helper_jnt": "joint",
        "|Kena_01:root|Kena_01:rig_grp|Kena_01:ik_ctrl": "transform",
    }
    return {"scene": scene, "children": children, "sets": sets, "types": types}


@pytest.fixture
def scene(fake_maya):
    def _install(**overrides):
        data = character_scene()
        data.update(overrides)
        return fake_maya([node_selection], **data)
    return _install


def test_object_set_members_are_gathered(scene):
    scene()
    rules = SelectionRules(object_sets=["EXPORT_ANIMATION_SET"])

    nodes = node_selection.resolve_nodes("Kena_01", rules)

    assert "|Kena_01:root|Kena_01:skel_grp|Kena_01:hip_jnt" in nodes


def test_descendants_of_a_seed_are_gathered(scene):
    """hip_jnt is in the set; knee_jnt is only reachable by recursing."""
    scene()
    rules = SelectionRules(object_sets=["EXPORT_ANIMATION_SET"])

    nodes = node_selection.resolve_nodes("Kena_01", rules)

    assert "|Kena_01:root|Kena_01:skel_grp|Kena_01:hip_jnt|Kena_01:knee_jnt" in nodes


def test_include_group_pulls_in_its_descendants(scene):
    scene()
    rules = SelectionRules(include_groups=["geo_grp"])

    nodes = node_selection.resolve_nodes("Kena_01", rules)

    assert "|Kena_01:root|Kena_01:geo_grp|Kena_01:body_geo" in nodes


def test_seeded_selection_leaves_out_untagged_nodes(scene):
    scene()
    rules = SelectionRules(object_sets=["EXPORT_ANIMATION_SET"])

    nodes = node_selection.resolve_nodes("Kena_01", rules)

    assert "|Kena_01:root|Kena_01:rig_grp|Kena_01:ik_ctrl" not in nodes


def test_exclude_group_drops_the_group_and_its_descendants(scene):
    scene()
    rules = SelectionRules(include_groups=["root"], exclude_groups=["rig_grp"])

    nodes = node_selection.resolve_nodes("Kena_01", rules)

    assert "|Kena_01:root|Kena_01:rig_grp" not in nodes
    assert "|Kena_01:root|Kena_01:rig_grp|Kena_01:helper_jnt" not in nodes
    assert "|Kena_01:root|Kena_01:geo_grp|Kena_01:body_geo" in nodes


def test_exclusion_applies_to_the_whole_namespace_fallback(scene):
    """The `cmds.ls` fallback path honours excludes too."""
    scene()
    rules = SelectionRules(exclude_groups=["rig_grp"])

    nodes = node_selection.resolve_nodes("Kena_01", rules)

    assert "|Kena_01:root|Kena_01:geo_grp" in nodes
    assert "|Kena_01:root|Kena_01:rig_grp|Kena_01:ik_ctrl" not in nodes


def test_no_rules_falls_back_to_the_whole_namespace(scene):
    scene()

    nodes = node_selection.resolve_nodes("Kena_01", SelectionRules())

    assert "|Kena_01:root|Kena_01:rig_grp|Kena_01:ik_ctrl" in nodes


def test_type_filter_is_applied_last(scene):
    scene()
    rules = SelectionRules(include_groups=["root"], types=["joint"])

    nodes = node_selection.resolve_nodes("Kena_01", rules)

    assert "|Kena_01:root|Kena_01:geo_grp|Kena_01:body_geo" not in nodes
    assert "|Kena_01:root|Kena_01:skel_grp|Kena_01:hip_jnt" in nodes


def test_results_are_deduplicated(scene):
    """Overlapping seeds must not select the same node twice."""
    scene()
    rules = SelectionRules(include_groups=["root", "geo_grp"])

    nodes = node_selection.resolve_nodes("Kena_01", rules)

    assert len(nodes) == len(set(nodes))


def test_trailing_colon_on_the_namespace_is_tolerated(scene):
    scene()
    rules = SelectionRules(object_sets=["EXPORT_ANIMATION_SET"])

    with_colon = node_selection.resolve_nodes("Kena_01:", rules)
    without = node_selection.resolve_nodes("Kena_01", rules)

    assert with_colon == without


def unnamespaced_scene():
    """The same rig published as a T-pose file, with no namespace."""
    return {
        "scene": ["|root", "|root|geo_grp", "|root|geo_grp|body_geo",
                  "|root|skel_grp", "|root|skel_grp|hip_jnt"],
        "children": {"|root": ["|root|geo_grp", "|root|skel_grp"],
                     "|root|geo_grp": ["|root|geo_grp|body_geo"],
                     "|root|skel_grp": ["|root|skel_grp|hip_jnt"]},
        "sets": {"EXPORT_ANIMATION_SET": ["|root|skel_grp|hip_jnt"]},
        "types": {"|root|skel_grp|hip_jnt": "joint",
                  "|root|geo_grp|body_geo": "mesh"},
    }


def test_names_resolve_unprefixed_when_there_is_no_namespace(fake_maya):
    fake_maya([node_selection], **unnamespaced_scene())
    rules = SelectionRules(object_sets=["EXPORT_ANIMATION_SET"])

    nodes = node_selection.resolve_nodes(None, rules)

    assert nodes == ["|root|skel_grp|hip_jnt"]


def test_no_namespace_and_no_seed_refuses_rather_than_exporting_the_scene(fake_maya):
    fake_maya([node_selection], **unnamespaced_scene())

    with pytest.raises(ConfigError) as excinfo:
        node_selection.resolve_nodes(None, SelectionRules())

    assert "selection" in str(excinfo.value)


def test_missing_object_set_warns_and_contributes_nothing(scene):
    fake = scene(sets={})
    rules = SelectionRules(object_sets=["EXPORT_ANIMATION_SET"])

    nodes = node_selection.resolve_nodes("Kena_01", rules)

    assert nodes == []
    assert any("EXPORT_ANIMATION_SET" in w for w in fake.warnings)


def test_set_outside_the_namespace_is_found_with_a_warning(fake_maya):
    """Some rigs keep the tag set at scene root even for referenced characters."""
    data = character_scene()
    data["sets"] = {"EXPORT_ANIMATION_SET": [
        "|Kena_01:root|Kena_01:skel_grp|Kena_01:hip_jnt"]}
    fake = fake_maya([node_selection], **data)
    rules = SelectionRules(object_sets=["EXPORT_ANIMATION_SET"])

    nodes = node_selection.resolve_nodes("Kena_01", rules)

    assert "|Kena_01:root|Kena_01:skel_grp|Kena_01:hip_jnt" in nodes
    assert any("scene root" in w for w in fake.warnings)
