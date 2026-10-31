"""Scaffold a USD sequence: one layout for many shots, on one timeline.

Layout publishes once per sequence rather than once per shot, so the layout
lives here and every shot borrows it. On disk:

    <seq>.usda             subLayers = [lighting, animation, layout]
                           defaultPrim = World, timeline = the whole table
    <seq>_lighting.usda
    <seq>_animation.usda
    <seq>_layout.usda      the layoutVersion selector, as in a shot
    layout/<seq>_layout_v001.usda   one version's content, plus SequenceCamera
    <seq>_manifest.yaml    a copy of the shot table this layout was built from
    clips/                 per-asset clip manifests (the aggregator's)
    shots/<shot>/          one shot each, which sublayers <seq>_layout.usda

The layers are the shot scaffold's own: the same selector, the same additive
layout versions, the same never-cleared lighting and animation layers. Only
the time range differs, and it comes from the shot table rather than the
export, because the table is what an editor changes when a cut moves.

`/World/Camera/SequenceCamera` is the one thing a sequence has that no shot
does: a camera that cuts between the shot cameras at the table's boundaries,
so the whole sequence plays back through one viewport. It is baked into the
layout content rather than composed, because "camera A until 1050, then
camera B" has no composition arc; it is a per-frame choice.

Like scaffold_shot, this module never imports Maya.
"""

import os
from typing import Dict, List, Optional, Sequence, Tuple, Union

from pxr import Tf, Usd, UsdGeom

from .scaffold_shot import (
    ROOT_PATH,
    ShotAsset,
    ShotSettings,
    _content_path,
    _paths,
    _write_contribution_layer,
    _write_layout_content,
    _write_layout_selector,
    _write_root,
    next_layout_version,
    read_manifest,
)
from .shot_table import (
    ShotEntry,
    ShotTable,
    read_shot_table,
    shot_table_path,
    validate,
    warn,
    write_shot_table,
)


SEQUENCE_CAMERA = "SequenceCamera"
CAMERA_SCOPE = f"{ROOT_PATH}/Camera"

# The lens, as opposed to the transform. An attribute no shot camera authors
# is left off, so SequenceCamera keeps the schema fallback without pinning it.
# One that any camera authors is written for every shot, so the cut also cuts
# the lens rather than holding the previous shot's value.
LENS_ATTRIBUTES = ("focalLength", "horizontalAperture", "verticalAperture",
                   "horizontalApertureOffset", "verticalApertureOffset", "clippingRange")


# --- file names -----------------------------------------------------------

def _sequence_paths(seq_dir: str, seq_name: str) -> Dict[str, str]:
    """The shot scaffold's layer names, plus what only a sequence has."""
    paths = _paths(seq_dir, seq_name)
    paths.update(
        clips_dir=os.path.join(seq_dir, "clips"),
        shots_dir=os.path.join(seq_dir, "shots"),
        table=shot_table_path(seq_dir, seq_name),
    )
    return paths


def shot_dir_for(seq_dir: str, shot_name: str) -> str:
    """Where a sequence keeps one shot: <seq_dir>/shots/<shot_name>."""
    return os.path.join(seq_dir, "shots", shot_name)


def camera_names(content_path: str) -> List[str]:
    """The prim names under /World/Camera in one layout content file.

    `LoadNone`: the names are in the content file itself, and loading would
    open every asset payload just to list them. `GetAllChildren` because the
    camera asset prims are typeless until their payload loads.
    """
    stage = Usd.Stage.Open(content_path, load=Usd.Stage.LoadNone)
    scope = stage.GetPrimAtPath(CAMERA_SCOPE)
    return [prim.GetName() for prim in scope.GetAllChildren()] if scope else []


# --- the sequence camera --------------------------------------------------

def _camera_asset(shot: ShotEntry, assets: Sequence[ShotAsset]) -> ShotAsset:
    """The layout export that holds this shot's camera.

    Compared as identifiers on both sides, because that is the spelling the
    layout gives the prim: a table naming `cam:A` should find the `cam_A` the
    artist sees in the stage.
    """
    wanted = Tf.MakeValidIdentifier(shot.camera)
    for asset in assets:
        if Tf.MakeValidIdentifier(asset.name) == wanted:
            return asset
    raise ValueError(f"{shot.name}: camera '{shot.camera}' is not in the layout export")


def _source_camera(
    shot: ShotEntry, assets: Sequence[ShotAsset]
) -> Tuple[Usd.Stage, UsdGeom.Camera]:
    """The exported UsdGeomCamera a shot is framed through.

    The stage is returned with it: a prim expires with the stage that opened
    it. `camera_prim` is relative to the export's default prim, because the
    export names its root after the Maya node and the table should not have to
    repeat that.
    """
    asset = _camera_asset(shot, assets)
    stage = Usd.Stage.Open(asset.path)
    default = stage.GetDefaultPrim()
    prim = (stage.GetPrimAtPath(default.GetPath().AppendPath(shot.camera_prim))
            if default else Usd.Prim())
    camera = UsdGeom.Camera(prim)
    if not camera:
        raise ValueError(
            f"{shot.name}: camera_prim '{shot.camera_prim}' is not a "
            f"UsdGeomCamera in {asset.path}")
    return stage, camera


def bake_sequence_camera(
    content_path: str, table: ShotTable, assets: Sequence[ShotAsset]
) -> None:
    """Write `/World/Camera/SequenceCamera` into one layout content file.

    Each shot's range is sampled from that shot's camera, every frame, so the
    cut lands exactly on the table's boundary: held samples switch at the next
    authored frame, and the next shot's camera authors that frame.

    The transform is the source's local-to-world, baked into one matrix op, so
    whatever parenting the export carried is flattened rather than having to
    be reproduced. Baked into the content file because a version is a
    snapshot: v001's camera should not move when v002 is published.

    A lens attribute is decided across all the shots, not per shot. Were one
    camera's unauthored focalLength simply skipped, the previous shot's last
    sample would hold straight through it; instead that shot writes the value
    its camera actually has, the schema fallback.
    """
    stage = Usd.Stage.Open(content_path, load=Usd.Stage.LoadNone)
    cam = UsdGeom.Camera.Define(stage, f"{CAMERA_SCOPE}/{SEQUENCE_CAMERA}")
    op = cam.AddTransformOp()

    # The stages stay in the list: a prim expires with the stage that opened it.
    sources = [(shot, *_source_camera(shot, assets)) for shot in table.shots]
    lens = [name for name in LENS_ATTRIBUTES
            if any(source.GetPrim().GetAttribute(name).HasAuthoredValue()
                   for _shot, _stage, source in sources)]

    for shot, _stage, source in sources:
        source_xf = UsdGeom.Xformable(source.GetPrim())
        attrs = [(cam.GetPrim().GetAttribute(name), source.GetPrim().GetAttribute(name))
                 for name in lens]
        for f in range(shot.seq_start, shot.seq_end + 1):
            op.Set(source_xf.ComputeLocalToWorldTransform(Usd.TimeCode(f)), f)
            for target, attr in attrs:
                target.Set(attr.Get(f), f)

    stage.GetRootLayer().Save()


# --- public API -----------------------------------------------------------

def _load_table(shot_table: Union[str, ShotTable]) -> ShotTable:
    """A validated table, from a path or an object built in code.

    An object is validated here too, since validation is what puts the shots
    in playback order and everything below reads `table.start`/`table.end`.
    """
    if isinstance(shot_table, ShotTable):
        validate(shot_table)
        return shot_table
    return read_shot_table(shot_table)


def scaffold_sequence(
    seq_dir: str,
    seq_name: str,
    shot_table: Union[str, ShotTable],
    layout_manifest: str,
    version: Optional[str] = None,
) -> str:
    """Build or extend a sequence, and write one layout version into it.

    `shot_table` is a table path or a `ShotTable`; it sets the timeline and
    fps. `layout_manifest` is the layout step's `export_assets` manifest (file
    or directory) and supplies the assets. Where the two disagree on fps the
    table wins with a warning: the table is the editorial truth, and the
    export may simply have been made with the wrong scene setting.

    Every shot's camera is resolved before any layer is written, so a typo in
    the table leaves the sequence as it was rather than half-rebuilt.

    `version=None` takes the next unused layout version, as in scaffold_shot.
    Returns the root layer path.
    """
    table = _load_table(shot_table)
    assets, manifest_settings = read_manifest(layout_manifest)
    if manifest_settings.fps != table.fps:
        warn(f"layout export is {manifest_settings.fps:g} fps but the shot table "
             f"says {table.fps:g} fps; using the table")
    settings = ShotSettings(start=table.start, end=table.end, fps=table.fps)

    for shot in table.shots:
        _source_camera(shot, assets)

    paths = _sequence_paths(seq_dir, seq_name)
    os.makedirs(paths["layout_dir"], exist_ok=True)

    version = version or next_layout_version(seq_dir, seq_name)
    content = _content_path(seq_dir, seq_name, version)

    _write_layout_content(content, assets, settings)
    bake_sequence_camera(content, table, assets)
    _write_layout_selector(paths["layout"], content, version, settings)
    for key in ("animation", "lighting"):
        _write_contribution_layer(paths[key], settings)
    # Index 0 is strongest.
    _write_root(paths["root"],
                [paths["lighting"], paths["animation"], paths["layout"]],
                settings)
    write_shot_table(paths["table"], table)

    print(f"Scaffolded sequence '{seq_name}' {version} with {len(assets)} asset(s) "
          f"and {len(table.shots)} shot(s): {paths['root']}")
    return paths["root"]
