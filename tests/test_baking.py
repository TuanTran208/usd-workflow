"""Joint baking.

mayaUSDExport resolves the skeleton through the skinning graph, so joints
driven by constraints or IK whose drivers sit outside the exported selection
sample wrong. These tests pin the bakeResults call that replaces that.
"""

import pytest

from src.usd_pipeline import baking
from src.usd_pipeline.config import BakeRules


SCENE = {
    "scene": ["|root|hip_jnt", "|root|body_geo", "|root|ik_ctrl"],
    "types": {"|root|hip_jnt": "joint", "|root|body_geo": "mesh",
              "|root|ik_ctrl": "transform"},
}
NODES = ["|root|hip_jnt", "|root|body_geo", "|root|ik_ctrl"]


@pytest.fixture
def maya(fake_maya):
    return lambda: fake_maya([baking], **SCENE)


def test_joints_to_bake_keeps_only_the_configured_types(maya):
    maya()

    assert baking.joints_to_bake(NODES, BakeRules()) == ["|root|hip_jnt"]


def test_joints_to_bake_is_empty_when_nothing_matches(maya):
    maya()

    assert baking.joints_to_bake(["|root|body_geo"], BakeRules()) == []


def test_bake_joints_bakes_only_the_joints(maya):
    fake = maya()

    baked = baking.bake_joints(NODES, BakeRules(), 1.0, 48.0)

    assert baked == ["|root|hip_jnt"]
    assert fake.bake_calls[0]["nodes"] == ["|root|hip_jnt"]


def test_bake_joints_passes_the_frame_range(maya):
    fake = maya()

    baking.bake_joints(NODES, BakeRules(), 5.0, 88.0)

    assert fake.bake_calls[0]["time"] == (5.0, 88.0)


def test_bake_joints_passes_sample_by_and_attributes(maya):
    fake = maya()

    baking.bake_joints(NODES, BakeRules(sample_by=0.5, attributes=["translate"]),
                       1.0, 10.0)

    assert fake.bake_calls[0]["sampleBy"] == 0.5
    assert fake.bake_calls[0]["attribute"] == ["translate"]


def test_bake_joints_disables_implicit_control(maya):
    """Detaching constraint/IK drivers is the whole point of baking here."""
    fake = maya()

    baking.bake_joints(NODES, BakeRules(), 1.0, 10.0)

    assert fake.bake_calls[0]["disableImplicitControl"] is True
    assert fake.bake_calls[0]["simulation"] is True
    assert fake.bake_calls[0]["sparseAnimCurveBake"] is False


def test_bake_joints_does_nothing_when_there_are_no_joints(maya):
    """A Prop with no joints is not an error."""
    fake = maya()

    assert baking.bake_joints(["|root|body_geo"], BakeRules(), 1.0, 10.0) == []
    assert fake.bake_calls == []


def test_bake_joints_respects_a_custom_type_list(maya):
    fake = maya()

    baked = baking.bake_joints(NODES, BakeRules(types=["transform"]), 1.0, 10.0)

    assert baked == ["|root|ik_ctrl"]
