"""Write the sequence shot table from the Maya master scene's sequencer.

Layout works in one master scene whose camera-sequencer `shot` nodes already say
where each shot sits on the sequence timeline and which camera frames it. This
module reads those nodes so the table is derived from the scene Layout is
actually cutting, not retyped by hand.

The Layout team's publish script calls `write_shot_table` at the end of its
publish, then `export_assets(..., pipeline_step="layout",
frame_range=(table.start, table.end))`, so the exported animation spans exactly
the frames the table describes.

Maya-only; the pure table model and its YAML writer live in shot_table.py.
"""

from typing import Mapping, Optional

try:
    import maya.cmds as cmds
except ImportError:
    cmds = None  # Fallback for testing environments

from .export_maya_to_usd import _scene_fps
from .shot_table import ShotEntry, ShotTable
from .shot_table import write_shot_table as _write_table


def camera_prim_for(camera_transform: str) -> str:
    """The camera's prim path inside an exported asset, relative to its root prim.

    Takes the full DAG path of the camera *transform*. Each token loses its
    namespace (USD prim names cannot carry one), and the first token is dropped
    because it is the rig's top node, which the export's root prim replaces:

        "|Misc_CameraPilot_Rig_MASTER:ExportCam"  -> "ExportCam"
        "|ns:Rig|ns:CameraRig|ns:ExportCam"       -> "CameraRig/ExportCam"

    The camera *shape* under the transform is appended, so the result names a
    UsdGeomCamera rather than its parent Xform. If the transform itself is the
    shape (no separate child), the shape detection is a no-op.

    This is a guess: it assumes the exporter's root prim corresponds to the
    first path token. A rig whose export wraps the camera inside an extra scope
    (e.g. ``CAM``) needs ``camera_prims`` passed to ``write_shot_table``.
    """
    tokens = [token.rsplit(":", 1)[-1] for token in camera_transform.split("|") if token]
    if len(tokens) <= 1:
        return "/".join(tokens)
    result = "/".join(tokens[1:])
    shape = cmds.listRelatives(camera_transform, shapes=True, type="camera")
    if shape:
        shape_token = shape[0].split("|")[-1].rsplit(":", 1)[-1]
        return result + "/" + shape_token
    return result


def _camera_transform(node: str) -> str:
    """Full DAG path of the shot's camera transform.

    `currentCamera` may hand back either the shape or the transform depending on
    how the sequencer was set up, and everything downstream (the namespace, the
    prim path) is about the transform, so normalise here.
    """
    cam = cmds.shot(node, query=True, currentCamera=True)
    if cmds.nodeType(cam) == "camera":
        return cmds.listRelatives(cam, parent=True, fullPath=True)[0]
    return cmds.ls(cam, long=True)[0]


def write_shot_table(
    path: str,
    sequence: str,
    camera_prims: Optional[Mapping[str, str]] = None,
) -> ShotTable:
    """Write `path` from the scene's shot nodes and return the validated table.

    `camera_prims` maps shot name -> camera prim for shots where
    `camera_prim_for` guesses wrong. The table is returned so the caller can use
    `table.start, table.end` as the layout export's `frame_range`.
    """
    nodes = cmds.ls(type="shot")
    if not nodes:
        raise ValueError("No shot nodes in the scene")

    fps = _scene_fps()
    if fps is None:
        unit = cmds.currentUnit(query=True, time=True)
        raise ValueError(f"Cannot turn Maya's time unit {unit!r} into an fps for the shot table")

    entries = []
    for node in nodes:
        name = cmds.getAttr(f"{node}.shotName") or node
        seq_start = int(cmds.getAttr(f"{node}.sequenceStartFrame"))
        seq_end = int(cmds.getAttr(f"{node}.sequenceEndFrame"))
        start = int(cmds.getAttr(f"{node}.startFrame"))
        end = int(cmds.getAttr(f"{node}.endFrame"))
        scale = cmds.getAttr(f"{node}.scale")

        # The sequence timeline is the scene timeline here: the export samples
        # scene frames, so any retime between the two would put every shot's
        # animation at the wrong sequence frame.
        if start != seq_start or end != seq_end or scale != 1.0:
            raise ValueError(
                f"{name}: scene time {start}..{end} (scale {scale}) "
                f"does not match sequencer time {seq_start}..{seq_end}")

        transform = _camera_transform(node)
        if not cmds.referenceQuery(transform, isNodeReferenced=True):
            raise ValueError(
                f"{name}: camera '{transform}' is not a referenced asset; "
                f"the table needs its namespace")
        camera = cmds.referenceQuery(transform, namespace=True).lstrip(":")

        if camera_prims and name in camera_prims:
            camera_prim = camera_prims[name]
        else:
            camera_prim = camera_prim_for(transform)

        entries.append(ShotEntry(name, seq_start, seq_end, camera, camera_prim))

    table = ShotTable(sequence, fps, entries)
    # Validates (and sorts) before writing, so a bad table never reaches disk.
    _write_table(path, table)
    return table
