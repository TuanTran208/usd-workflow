"""Scaffold a USD sequence: one layout for many shots, on one timeline.

Layout publishes once per sequence rather than once per shot, so the layout
lives here and every shot borrows it. On disk:

    <seq>.usda             subLayers = [lighting, animation, layout]
                           defaultPrim = World, timeline = the whole table
    <seq>_lighting.usda
    <seq>_animation.usda   generated from the shots: Value Clips, never hand-edited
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

`<seq>_animation.usda` is the other: the aggregator. Animation is authored
per shot, each cache on its shot's own 0-based timeline, and the sequence has
to play them back to back on its timeline. Value Clips do exactly that, per
asset, so the layer is generated from the shots by
`rebuild_sequence_animation` rather than authored, and rebuilt whenever a
shot's animation or the table changes.

Like scaffold_shot, this module never imports Maya.
"""

import os
from collections import Counter
from typing import Dict, List, Optional, Sequence, Tuple, Union

from pxr import Gf, Sdf, Tf, Usd, UsdGeom, Vt

from .scaffold_shot import (
    ANIM_VARIANT_PREFIX,
    LAYOUT_VARIANT,
    REPRESENTATION_SET,
    ROOT_PATH,
    ShotAsset,
    ShotSettings,
    _apply,
    _as_asset_path,
    _content_path,
    _layer,
    _paths,
    _selected_layout_version,
    _shot_prim,
    _write_contribution_layer,
    _write_layout_content,
    _write_layout_selector,
    _write_root,
    next_layout_version,
    read_manifest,
)
from .sequence_clips import build_slots, clip_active, clip_times, write_clip_manifest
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

# How far short of the next shot's first frame a shot's last extra sample sits.
CUT_EPSILON = 1e-3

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


# --- files the pipeline does not own ---------------------------------------

def _open_unowned(path: str, metadata_only: bool = False) -> Optional[Sdf.Layer]:
    """A fresh read of a file some other tool writes, or None if it is missing.

    `FindOrOpen` and `Usd.Stage.Open(path)` hand back the in-memory layer
    while any stage in the process holds it. Inside Maya that is the previous
    publish's content after the file was replaced on disk, so a re-publish
    would bake the old camera and check the old caches. An anonymous layer is
    always read from disk and is never shared.

    Only for layout exports, camera exports and animation caches. The
    pipeline's own layers are not opened this way: they may hold unsaved
    artist edits that a fresh read would not see.

    `metadata_only` is for checks that read `defaultPrim` and time codes, so
    a large cache is not parsed to be measured.
    """
    return Sdf.Layer.OpenAsAnonymous(path, metadataOnly=metadata_only)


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
    layer = _open_unowned(asset.path)
    if layer is None:
        raise ValueError(f"{shot.name}: camera export is missing: {asset.path}")
    stage = Usd.Stage.Open(layer)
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
    cut lands exactly on the table's boundary: the next shot's camera authors
    the next frame.

    Between two authored samples USD interpolates, so a time between the last
    frame of one shot and the first of the next (1050.5 across a 35 and a 50
    lens) would read a blend of the two cameras. Every shot but the last
    therefore gets one more sample, a millisecond-of-a-frame short of the cut
    (`CUT_EPSILON`), taken from its own camera: the blend is squeezed into
    that sliver and any sub-frame time before the cut reads the shot's own
    camera. Sub-frame playback and motion blur sample there.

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

    for index, (shot, _stage, source) in enumerate(sources):
        source_xf = UsdGeom.Xformable(source.GetPrim())
        attrs = [(cam.GetPrim().GetAttribute(name), source.GetPrim().GetAttribute(name))
                 for name in lens]
        times = [float(f) for f in range(shot.seq_start, shot.seq_end + 1)]
        if index < len(sources) - 1:
            times.append(shot.seq_end + 1 - CUT_EPSILON)
        for t in times:
            op.Set(source_xf.ComputeLocalToWorldTransform(Usd.TimeCode(t)), t)
            for target, attr in attrs:
                target.Set(attr.Get(t), t)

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
    up_axis: str = "Z",
    meters_per_unit: float = 0.01,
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
    _apply(stage, ShotSettings(start=0, end=shot.local_end, fps=fps,
                               up_axis=up_axis, meters_per_unit=meters_per_unit))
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


def _warn_unknown_shots(shots_dir: str, table: ShotTable) -> None:
    """Warn for every shot folder on disk that the table does not list.

    The folder is left alone rather than deleted: it may hold lighting or
    animation work, and a shot dropped from a cut is often back in the next
    one. Its animation simply stops reaching the sequence, which is what the
    warning is for.
    """
    known = {shot.name for shot in table.shots}
    if not os.path.isdir(shots_dir):
        return
    for name in sorted(os.listdir(shots_dir)):
        if name not in known and os.path.isdir(os.path.join(shots_dir, name)):
            warn(f"{name} is on disk but not in the shot table")


def _write_shots(seq_dir: str, seq_name: str, table: ShotTable, content: str,
                 up_axis: str = "Z", meters_per_unit: float = 0.01) -> None:
    """Every table shot's directory.

    Folders the table no longer lists are reported by the aggregator rebuild,
    which `scaffold_sequence` runs last, so the warning is given once.
    """
    paths = _sequence_paths(seq_dir, seq_name)
    names = camera_names(content)
    for shot in table.shots:
        shot_paths = _paths(shot_dir_for(seq_dir, shot.name), shot.name)
        local = ShotSettings(start=0, end=shot.local_end, fps=table.fps,
                             up_axis=up_axis, meters_per_unit=meters_per_unit)
        for key in ("animation", "lighting"):
            _write_contribution_layer(shot_paths[key], local)
        write_shot_camera_layer(shot_paths["layout"], names,
                                Tf.MakeValidIdentifier(shot.camera))
        # Index 0 is strongest; the sequence layout goes last, weakest.
        write_shot_root(shot_paths["root"],
                        [shot_paths["lighting"], shot_paths["animation"], shot_paths["layout"]],
                        paths["layout"], shot, table.fps, up_axis=up_axis,
                        meters_per_unit=meters_per_unit)


# --- the aggregator -------------------------------------------------------

def _asset_specs(layer: Sdf.Layer) -> List[Sdf.PrimSpec]:
    """The prim specs at `/World/<scope>/<asset>` in one layer.

    Read off the layer rather than a stage: everything needed is in the one
    file, and a stage would open every payload to show it.
    """
    world = layer.GetPrimAtPath(ROOT_PATH)
    if world is None:
        return []
    return [asset for scope in world.nameChildren for asset in scope.nameChildren]


def _variant_payload(layer: Sdf.Layer, spec: Sdf.PrimSpec, variant: str) -> Optional[str]:
    """The absolute path a `Representation` variant payloads, or None if this layer has none."""
    variant_set = spec.variantSets.get(REPRESENTATION_SET)
    variant_spec = variant_set.variants.get(variant) if variant_set else None
    payloads = variant_spec.primSpec.payloadList.prependedItems if variant_spec else []
    if not payloads:
        return None
    return layer.ComputeAbsolutePath(payloads[0].assetPath)


def _layout_exports(content: str) -> Dict[str, str]:
    """`{prim path: layout export path}` for every asset in one layout version.

    The cameras are left out: the sequence is viewed through SequenceCamera,
    which is baked from them, so clipping a shot camera would change nothing
    anyone looks through.
    """
    layer = Sdf.Layer.FindOrOpen(content)
    if layer is None:
        raise ValueError(f"layout content '{content}' is missing")
    exports: Dict[str, str] = {}
    for spec in _asset_specs(layer):
        if spec.path.GetParentPath() == Sdf.Path(CAMERA_SCOPE):
            continue
        path = _variant_payload(layer, spec, LAYOUT_VARIANT)
        if path:
            exports[str(spec.path)] = path
    return exports


def _selected_caches(
    seq_dir: str, table: ShotTable, layout: Dict[str, str], version: str
) -> Dict[str, Dict[str, str]]:
    """`{prim path: {shot name: cache path}}` for each shot's selected `Anim_` variant.

    Read from each shot's animation layer, which is where `add_animation`
    authors the variant and its selection. A shot whose asset still selects
    `Layout` contributes nothing, and the asset falls back to blocking there.
    An asset the current layout version no longer has is skipped with a
    warning: there is no layout export to fall back to around it.
    """
    caches: Dict[str, Dict[str, str]] = {}
    for shot in table.shots:
        layer = Sdf.Layer.FindOrOpen(_paths(shot_dir_for(seq_dir, shot.name), shot.name)["animation"])
        if layer is None:
            continue
        for spec in _asset_specs(layer):
            path, name = str(spec.path), spec.name
            if path not in layout:
                warn(f"{shot.name}: animation layer has '{name}', which layout {version} does not")
                continue
            selection = spec.variantSelections.get(REPRESENTATION_SET, "")
            if not selection.startswith(ANIM_VARIANT_PREFIX):
                continue
            cache = _variant_payload(layer, spec, selection)
            if cache is None:
                warn(f"{shot.name}: '{name}' selects {selection}, but its animation "
                     f"layer has no payload for it; using layout")
                continue
            caches.setdefault(path, {})[shot.name] = cache
    return caches


def _check_cache_file(shot_name: str, name: str, cache: str, prim_name: str) -> Sdf.Layer:
    """The hard rules for one cache: it exists and roots at the layout export's prim.

    Shared by the rebuild and by `validate_new_caches`, so a cache is judged
    the same before it is saved as after. Returns the cache's metadata layer.
    """
    layer = _open_unowned(cache, metadata_only=True)
    if layer is None:
        raise ValueError(f"{shot_name}: cache for '{name}' is missing: {cache}")
    if layer.defaultPrim != prim_name:
        raise ValueError(
            f"{shot_name}: cache for '{name}' has defaultPrim '{layer.defaultPrim}', "
            f"layout export has '{prim_name}'")
    return layer


def validate_new_caches(
    seq_dir: str, seq_name: str, caches: Sequence[Tuple[str, str, str]]
) -> None:
    """Refuse bad caches before a shot's animation layer is written.

    `caches` is `(shot name, asset prim path, cache path)`. The rebuild
    raises on a cache whose defaultPrim differs from the layout export's, but
    by then `add_animation` has saved the selection, and the bad cache would
    stay selected: every later edit in the sequence, and the next
    `scaffold_sequence`, would raise on it too. Checking here, first, leaves
    the shot as it was.

    The layout export is resolved from the selected layout version, as the
    rebuild does. A prim the version lacks is left to the caller's name check.
    """
    version = _selected_layout_version(seq_dir, seq_name)
    layout = _layout_exports(_content_path(seq_dir, seq_name, version))
    for shot_name, prim_path, cache in caches:
        export = layout.get(prim_path)
        if export is None:
            continue
        export_layer = _open_unowned(export, metadata_only=True)
        if export_layer is None:
            raise ValueError(f"layout export for '{prim_path}' is missing: {export}")
        _check_cache_file(shot_name, Sdf.Path(prim_path).name, cache, export_layer.defaultPrim)


def _check_caches(table: ShotTable, name: str, by_shot: Dict[str, str], prim_name: str) -> None:
    """The spec's mismatch rules for one asset's caches.

    A different root prim is an error: the clip reads one prim path from every
    file, so the cache would compose as nothing at all. A cache that starts
    late or runs short or long still plays, from its frame 0 for the shot's
    length, so those only warn. So does a different fps: the shot view
    time-scales such a cache by the ratio, but the clip view does not, so the
    two would disagree without a word.
    """
    for shot_name, cache in by_shot.items():
        layer = _check_cache_file(shot_name, name, cache, prim_name)
        if layer.HasTimeCodesPerSecond() and layer.timeCodesPerSecond != table.fps:
            warn(f"{shot_name}: {name} cache is {layer.timeCodesPerSecond:g} fps, "
                 f"sequence is {table.fps:g} fps")
        start, end = layer.startTimeCode, layer.endTimeCode
        if start != 0:
            warn(f"{shot_name}: cache for '{name}' starts at {start:g}, expected 0")
        frames = int(end - start) + 1
        count = table.shot(shot_name).frame_count
        if frames != count:
            warn(f"{shot_name}: {name} cache is {frames} frames, shot is {count} frames")


def rebuild_sequence_animation(seq_dir: str, seq_name: str) -> str:
    """Regenerate `<seq>_animation.usda` from the shots' selected caches.

    Every asset with a selected `Anim_` cache in at least one shot gets a
    Value Clip set on its `/World/<scope>/<asset>` prim. Clips are a
    per-asset arc, and they are stronger than the layout payload underneath,
    so they replace that asset's blocking for the whole sequence; an asset
    with no cache anywhere gets nothing and keeps composing from layout.

    There is one slot per table row, plus one per gap, so the clip arrays
    read like the table: slot n is a shot or the space between two. A shot
    without a cache, and every gap, gets a slot that plays the layout export
    at the same sequence frames. That is not redundant with leaving those
    frames out: once an asset has clips, some clip is always active (the
    first reaches back to the start of time, each runs until the next begins,
    the last runs on forever), so frames left out would read a neighbouring
    shot's cache, held at its end, instead of the blocking.

    Each asset also gets a clip manifest, `clips/<asset>.manifest.usda`. It
    tells USD up front which attributes the clips carry, rather than USD
    opening every clip to find out, and it is where an attribute the layout
    holds only as a default keeps that default in slots whose file does not
    sample it. `interpolateMissingClipValues` is never set: a value invented
    across a cut is worse than one reported missing.

    Everything is checked before anything is written, so a bad cache leaves
    the previous aggregator and manifests in place. The layer is built from
    scratch at `<target>.tmp.usda` and moved over the target in one step,
    then reloaded if open, so a stage holding it never reads a half-written
    file. It is built as a file beside the target rather than as an anonymous
    layer because the clip paths are relative to `seq_dir`: an anonymous layer
    has no location to resolve them from, and USD warns about every clip as
    it is authored.

    Returns the aggregator path.
    """
    paths = _sequence_paths(seq_dir, seq_name)
    table = read_shot_table(paths["table"])
    version = _selected_layout_version(seq_dir, seq_name)
    layout = _layout_exports(_content_path(seq_dir, seq_name, version))
    caches = _selected_caches(seq_dir, table, layout, version)
    _warn_unknown_shots(paths["shots_dir"], table)

    prim_names: Dict[str, str] = {}
    for prim_path, by_shot in caches.items():
        layout_layer = _open_unowned(layout[prim_path], metadata_only=True)
        if layout_layer is None:
            raise ValueError(f"layout export for '{prim_path}' is missing: {layout[prim_path]}")
        prim_names[prim_path] = layout_layer.defaultPrim
        _check_caches(table, Sdf.Path(prim_path).name, by_shot, prim_names[prim_path])

    target = paths["animation"]
    tmp = target + ".tmp.usda"
    layer = _layer(tmp, clear=True)
    stage = Usd.Stage.Open(layer)
    # Up axis and scale too, as `_write_contribution_layer` gave this layer.
    _apply(stage, ShotSettings(start=table.start, end=table.end, fps=table.fps))
    stage.OverridePrim(ROOT_PATH)

    os.makedirs(paths["clips_dir"], exist_ok=True)
    # Counted over the whole layout, not just the cached assets, so a
    # manifest keeps its name when a same-named asset elsewhere gains a cache.
    shared = Counter(Sdf.Path(p).name for p in layout)
    for prim_path, by_shot in caches.items():
        path = Sdf.Path(prim_path)
        name, layout_path = path.name, layout[prim_path]
        clip_prim = "/" + prim_names[prim_path]
        slots = build_slots(table, by_shot, layout_path)

        stem = name if shared[name] == 1 else f"{path.GetParentPath().name}_{name}"
        manifest = os.path.join(paths["clips_dir"], f"{stem}.manifest.usda")
        for message in write_clip_manifest(manifest, slots, clip_prim, layout_path):
            warn(f"{name}: {message}")

        clips = Usd.ClipsAPI(stage.OverridePrim(prim_path))
        # One asset path per slot, the layout export repeated: clip index == slot index.
        clips.SetClipAssetPaths(
            Sdf.AssetPathArray([Sdf.AssetPath(_as_asset_path(slot.asset_path, seq_dir))
                                for slot in slots]), "default")
        clips.SetClipPrimPath(clip_prim, "default")
        clips.SetClipActive(Vt.Vec2dArray([Gf.Vec2d(*a) for a in clip_active(slots)]), "default")
        clips.SetClipTimes(Vt.Vec2dArray([Gf.Vec2d(*t) for t in clip_times(slots)]), "default")
        clips.SetClipManifestAssetPath(Sdf.AssetPath(_as_asset_path(manifest, seq_dir)), "default")

    layer.Save()
    os.replace(tmp, target)
    existing = Sdf.Layer.Find(target)
    if existing:
        # Forced: a rebuild within the file system's timestamp resolution
        # would otherwise look unchanged and be skipped.
        existing.Reload(force=True)
    return target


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
    The animation aggregator is rebuilt last, against the new version and
    table, so a moved cut moves every cache with it.
    Returns the root layer path.
    """
    table = _load_table(shot_table)
    assets, manifest_settings = read_manifest(layout_manifest)
    if manifest_settings.fps != table.fps:
        warn(f"layout export is {manifest_settings.fps:g} fps but the shot table "
             f"says {table.fps:g} fps; using the table")

    # The layout exports carry the scene's up-axis and units; the scaffold must
    # match them, or the composed stage rotates the assets against itself.
    export_up = None
    export_mu = None
    for asset in assets:
        layer = _open_unowned(asset.path, metadata_only=True)
        if layer is not None:
            export_up = layer.pseudoRoot.GetInfo("upAxis") if layer.pseudoRoot.HasInfo("upAxis") else export_up
            if layer.pseudoRoot.HasInfo("metersPerUnit"):
                export_mu = layer.pseudoRoot.GetInfo("metersPerUnit")
            if export_up and export_mu is not None:
                break
    up_axis = export_up or "Z"
    meters_per_unit = export_mu if export_mu is not None else 0.01
    if up_axis != "Z":
        print(f"Detected upAxis={up_axis} from the layout exports; using that "
              f"instead of Z for the sequence layers.")
    settings = ShotSettings(start=table.start, end=table.end, fps=table.fps,
                            up_axis=up_axis, meters_per_unit=meters_per_unit)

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
    _write_shots(seq_dir, seq_name, table, content, up_axis=up_axis,
                 meters_per_unit=meters_per_unit)
    write_shot_table(paths["table"], table)
    rebuild_sequence_animation(seq_dir, seq_name)

    print(f"Scaffolded sequence '{seq_name}' {version} with {len(assets)} asset(s) "
          f"and {len(table.shots)} shot(s): {paths['root']}")
    return paths["root"]
