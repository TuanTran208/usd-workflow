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

A shot inside a sequence is the shot scaffold's four layers with two changes:

    shots/<shot>/<shot>.usda   subLayers = [lighting, animation, layout,
                                            ../../<seq>_layout.usda  (offset -seq_start)]
    shots/<shot>/<shot>_layout.usda   not a selector: deactivates every camera
                                      but the shot's own

The shot borrows the sequence layout rather than owning one, so a layout
publish reaches every shot at once. The offset puts the sequence's frame
`seq_start` at the shot's frame 0, which is where the shot's own animation
starts; a cut moving in the table moves the offset on the next scaffold and
nothing else.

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

from pxr import Sdf, Tf, Usd, UsdGeom

from .scaffold_shot import (
    ROOT_PATH,
    ShotAsset,
    ShotSettings,
    _apply,
    _as_asset_path,
    _content_path,
    _layer,
    _paths,
    _shot_prim,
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


# --- shots inside the sequence --------------------------------------------

def write_shot_camera_layer(path: str, names: Sequence[str], own_camera: str) -> None:
    """The shot's `<shot>_layout.usda`: every camera but its own, deactivated.

    The sequence layout carries every shot's camera and SequenceCamera, and a
    shot opened on its own should frame through exactly one. Deactivating
    rather than deleting is the only option from a stronger layer, and it is
    also what leaves the other cameras one checkbox away.

    Cleared and rewritten each time: the camera list follows the layout
    version, so last run's overs could name a camera that no longer exists.
    """
    stage = Usd.Stage.Open(_layer(path, clear=True))
    _shot_prim(stage, define=False)
    for name in names:
        if name != own_camera:
            stage.OverridePrim(f"{CAMERA_SCOPE}/{name}").SetActive(False)
    stage.GetRootLayer().Save()


def _same_file(entry: str, here: str, target: str) -> bool:
    """Whether a sublayer entry, resolved from `here`, names `target`.

    Compared as resolved paths so a re-run finds an entry however it was
    spelled: `./../..`, a different case on Windows, or absolute.
    """
    def norm(path):
        return os.path.normcase(os.path.abspath(path))
    return norm(os.path.join(here, entry)) == norm(target)


def write_shot_root(
    path: str,
    sublayers: Sequence[str],
    sequence_layout: str,
    shot: ShotEntry,
    fps: float,
) -> None:
    """A shot root on its own timeline that borrows the sequence layout.

    The time range is local, 0..`local_end`, because the shot's animation is
    authored from frame 0. The sequence layout is sublayered last, so the
    weakest, so anything the shot authors wins over the shared layout; its
    layer offset of -`seq_start` maps sequence frame `seq_start` to frame 0.

    Like `_write_root`, sublayers are inserted only when missing so an
    artist's own layers survive. The offset, though, is set on every call:
    it is derived from the table, and a moved cut must move it.
    """
    layer = _layer(path)
    stage = Usd.Stage.Open(layer)
    # Up axis and scale as well as time, as `_write_root` does: stage
    # metadata is read from the root layer alone, not from the sublayers.
    _apply(stage, ShotSettings(start=0, end=shot.local_end, fps=fps))
    _shot_prim(stage)
    layer.defaultPrim = ROOT_PATH.lstrip("/")

    here = os.path.dirname(path)
    for index, sublayer in enumerate(sublayers):
        asset_path = _as_asset_path(sublayer, here)
        if asset_path not in layer.subLayerPaths:
            layer.subLayerPaths.insert(min(index, len(layer.subLayerPaths)), asset_path)

    entries = list(layer.subLayerPaths)
    found = [i for i, entry in enumerate(entries)
             if _same_file(entry, here, sequence_layout)]
    if found:
        index = found[0]
    else:
        layer.subLayerPaths.append(_as_asset_path(sequence_layout, here))
        index = len(entries)
    layer.subLayerOffsets[index] = Sdf.LayerOffset(offset=-shot.seq_start)

    layer.Save()


def _write_shots(seq_dir: str, seq_name: str, table: ShotTable, content: str) -> None:
    """Every table shot's directory, then a warning for any the table lost.

    A shot folder no longer in the table is left alone rather than deleted:
    it may hold lighting or animation work, and a shot dropped from a cut is
    often back in the next one.
    """
    paths = _sequence_paths(seq_dir, seq_name)
    names = camera_names(content)
    for shot in table.shots:
        shot_paths = _paths(shot_dir_for(seq_dir, shot.name), shot.name)
        local = ShotSettings(start=0, end=shot.local_end, fps=table.fps)
        for key in ("animation", "lighting"):
            _write_contribution_layer(shot_paths[key], local)
        write_shot_camera_layer(shot_paths["layout"], names,
                                Tf.MakeValidIdentifier(shot.camera))
        # Index 0 is strongest; the sequence layout goes last, weakest.
        write_shot_root(shot_paths["root"],
                        [shot_paths["lighting"], shot_paths["animation"], shot_paths["layout"]],
                        paths["layout"], shot, table.fps)

    known = {shot.name for shot in table.shots}
    shots_dir = paths["shots_dir"]
    for name in sorted(os.listdir(shots_dir)):
        if name not in known and os.path.isdir(os.path.join(shots_dir, name)):
            warn(f"{name} is on disk but not in the shot table")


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
    _write_shots(seq_dir, seq_name, table, content)
    write_shot_table(paths["table"], table)

    print(f"Scaffolded sequence '{seq_name}' {version} with {len(assets)} asset(s) "
          f"and {len(table.shots)} shot(s): {paths['root']}")
    return paths["root"]
