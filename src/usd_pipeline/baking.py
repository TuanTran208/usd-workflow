"""Bake joint transforms to animCurves before the USD translator runs.

mayaUSDExport resolves the skeleton through the skinning graph. Joints driven
by constraints or IK whose drivers sit outside the exported selection sample
incorrectly, which is why letting the translator do its own sampling does not
produce the expected animation. Baking with `disableImplicitControl` detaches
those drivers and leaves plain animCurves, so the translator sees literal keys
with nothing left to resolve.

This mutates the scene. Rolling that back is the caller's job — see the bake
context in export_maya_to_usd.
"""

from typing import List, Sequence

try:
    import maya.cmds as cmds
except ImportError:
    cmds = None  # Fallback for testing environments

from .config import BakeRules


def joints_to_bake(nodes: Sequence[str], rules: BakeRules) -> List[str]:
    """The subset of `nodes` matching `rules.types`.

    Separate from `bake_joints` so a caller can ask "is there anything to
    bake?" without mutating the scene to find out.
    """
    if not nodes or not rules.types:
        return []
    return cmds.ls(nodes, long=True, type=rules.types) or []


def bake_joints(
    nodes: Sequence[str], rules: BakeRules, start: float, end: float
) -> List[str]:
    """Bake `rules.attributes` on every matching node over [start, end].

    Returns the nodes baked; an empty list when none match, which is normal
    for an asset with no skeleton.
    """
    joints = joints_to_bake(nodes, rules)
    if not joints:
        return []
    cmds.refresh(suspend=True)
    cmds.bakeResults(
        joints,
        simulation=True,
        time=(start, end),
        sampleBy=rules.sample_by,
        attribute=rules.attributes,
        # Replaces constraint/IK drivers with keys; without it the baked values
        # are recomputed on the next evaluation and the bake is pointless.
        disableImplicitControl=True,
        # A dense sample per frame. Curve fitting is what made the translator's
        # own sampling lossy on fast motion.
        sparseAnimCurveBake=False,
        preserveOutsideKeys=False,
    )
    cmds.refresh(suspend=False)
    return joints
