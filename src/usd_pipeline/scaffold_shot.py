"""Scaffold a USD shot around already-exported assets.

The shot is four layers. The root sublayers the other three, strongest first,
so a lighting note beats an animation note beats layout:

    <shot>.usda            subLayers = [lighting, animation, layout]
                           defaultPrim = World, so an import has an anchor
    <shot>_lighting.usda
    <shot>_animation.usda  per-asset animation versions, from add_animation
    <shot>_layout.usda     a version selector, not the layout itself
    layout/<shot>_layout_v001.usda   one version's actual content

Both version axes are variant sets, so switching is a dropdown in Omniverse,
usdview or Maya rather than a file edit:

  * `/World` carries `layoutVersion`. Each variant payloads one content file, so
    a new layout version is a new file plus one more variant — older versions
    stay on disk and stay selectable.
  * every asset prim carries `Representation`, holding a `Layout` variant here.
    The animation layer is stronger, so it adds `Anim_v001`, `Anim_v002`, ... to
    that same set and re-picks per character. One arc is ever composed, so
    switching to an animation cache does not double-load the layout one.

Asset arcs are payloads: a published character can be hundreds of megabytes,
and an artist opening a shot should pay only for what they load.

This module never imports Maya. `assets=` takes whatever you hand it, so a
layout can be built by hand; `manifest=` is only a convenience for chaining
off export_maya_to_usd.export_assets. The manifest is YAML, like the export
config, so it can be written by hand too.
"""

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

import yaml
from pxr import Sdf, Tf, Usd, UsdGeom

from .shot_table import shot_table_path


ROOT_PATH = "/World"
SHOT_PATH = ROOT_PATH  # alias, kept for one release

LAYOUT_VERSION_SET = "layoutVersion"
REPRESENTATION_SET = "Representation"
LAYOUT_VARIANT = "Layout"

# Scopes every shot gets whether or not assets fill them, in this order — a
# layout artist should find the same skeleton in every shot.
BASE_CATEGORIES = ("Characters", "Props", "Environments", "Camera", "Lighting")

# Which scope an export config asset type files under. An unlisted type is
# pluralised, so adding an asset type to the export YAML reaches the shot
# without a code change here.
CATEGORY_FOR_ASSET_TYPE = {
    "Character": "Characters",
    "Prop": "Props",
    "Environment": "Environments",
    "Camera": "Camera"
}

ANIM_VARIANT_PREFIX = "Anim_"

# Scopes a sequence's layout layer owns. An animation shot there must not
# clip LO's set or override LO's camera, so `add_animation` leaves them out.
LAYOUT_OWNED_SCOPES = ("Camera", "Environments")

_VERSION_RE = re.compile(r"_v(\d+)$")
_ANIM_RE = re.compile(rf"^{ANIM_VARIANT_PREFIX}v(\d+)$")


# --- inputs ---------------------------------------------------------------

@dataclass
class ShotAsset:
    """One payloaded asset in the shot's layout.

    `name` becomes the prim name (coerced to a legal identifier), `category`
    the scope it sits under.
    """
    name: str
    path: str
    category: str = "Props"


@dataclass
class ShotSettings:
    """Stage metadata the whole shot agrees on."""
    start: float = 0.0
    end: float = 0.0
    fps: float = 24.0
    up_axis: str = "Z"
    meters_per_unit: float = 0.01


def category_for(asset_type: str) -> str:
    """The scope an asset type belongs in."""
    if not asset_type:
        return "Props"
    return CATEGORY_FOR_ASSET_TYPE.get(asset_type, f"{asset_type}s")


MANIFEST_NAME = "export_manifest.yaml"


def _manifest_path(manifest: str) -> Path:
    """The manifest file, from either a file path or the directory holding it.

    `export_assets(prefix="sh010_")` prefixes its manifest the same way it
    prefixes the files it describes, so a directory is searched rather than
    assumed: the caller should not have to repeat a prefix it already gave the
    export. Several manifests in one directory is an error rather than a guess.
    """
    path = Path(manifest)
    if not path.is_dir():
        return path

    exact = path / MANIFEST_NAME
    if exact.is_file():
        return exact

    found = sorted([p for p in path.glob(f"*{MANIFEST_NAME}") if p.is_file()],key=lambda x: x.stat().st_mtime)
    if len(found) == 1:
        return found[0]
    else:
        return found[-1]
    if not found:
        raise ValueError(
            f"No {MANIFEST_NAME} in '{path}'. Point at the file itself, or "
            f"pass assets= instead."
        )
    raise ValueError(
        f"'{path}' holds several manifests "
        f"({', '.join(p.name for p in found)}); pass the one you want."
    )


def read_manifest(manifest: str) -> Tuple[List[ShotAsset], ShotSettings]:
    """Load the manifest `export_assets` writes beside the exported files.

    Purely a convenience: it carries the asset type and frame range, which the
    exported .usd files themselves cannot tell you. Passing `assets=` instead
    is fully supported and needs no manifest. Writing one by hand is the third
    option — the shape is small enough to type:

        frame_range: [0, 88]
        fps: 30
        assets:
          - namespace: Kena_001
            asset_type: Character
            path: D:/publish/Kena_001.usd

    A directory works in place of a file path, prefixed manifests included.
    """
    path = _manifest_path(manifest)
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}

    assets = [
        ShotAsset(
            name=entry.get("namespace") or Path(entry["path"]).stem,
            path=entry["path"],
            category=category_for(entry.get("asset_type", "")),
        )
        for entry in data.get("assets", [])
    ]

    frame_range = data.get("frame_range") or (0.0, 0.0)
    settings = ShotSettings(
        start=float(frame_range[0]),
        end=float(frame_range[1]),
        fps=float(data.get("fps") or 24.0),
    )
    return assets, settings


# --- paths and layers -----------------------------------------------------

def _as_asset_path(target: str, start: str) -> str:
    """A `./`-anchored relative asset path, or absolute across drives.

    Relative keeps a shot movable; a published asset on another drive has no
    relative form on Windows, so it stays absolute rather than wrong.
    """
    target, start = os.path.abspath(target), os.path.abspath(start)
    try:
        relative = os.path.relpath(target, start)
    except ValueError:
        return target.replace("\\", "/")
    relative = relative.replace("\\", "/")
    return relative if relative.startswith((".", "/")) else f"./{relative}"


def _layer(path: str, clear: bool = False) -> Sdf.Layer:
    """Open or create `path`. `clear` rewrites it from scratch."""
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    layer = Sdf.Layer.FindOrOpen(path)
    if layer is None:
        return Sdf.Layer.CreateNew(path)
    if clear:
        layer.Clear()
    return layer


def _apply(stage: Usd.Stage, settings: ShotSettings) -> None:
    stage.SetStartTimeCode(settings.start)
    stage.SetEndTimeCode(settings.end)
    stage.SetFramesPerSecond(settings.fps)
    stage.SetTimeCodesPerSecond(settings.fps)
    UsdGeom.SetStageUpAxis(stage, settings.up_axis)
    UsdGeom.SetStageMetersPerUnit(stage, settings.meters_per_unit)


def _shot_prim(stage: Usd.Stage, define: bool = True) -> Usd.Prim:
    """`/World` as an Xform, or as an `over` in the contributing layers."""
    if define:
        prim = UsdGeom.Xform.Define(stage, SHOT_PATH).GetPrim()
        stage.SetDefaultPrim(prim)
        return prim
    return stage.OverridePrim(SHOT_PATH)


def _unique(name: str, taken: Set[str]) -> str:
    """A legal identifier not already used in this scope."""
    base = Tf.MakeValidIdentifier(name)
    candidate, index = base, 1
    while candidate in taken:
        index += 1
        candidate = f"{base}_{index}"
    taken.add(candidate)
    return candidate


# --- file names -----------------------------------------------------------

def _paths(shot_dir: str, shot_name: str) -> Dict[str, str]:
    return {
        "root": os.path.join(shot_dir, f"{shot_name}.usda"),
        "lighting": os.path.join(shot_dir, f"{shot_name}_lighting.usda"),
        "animation": os.path.join(shot_dir, f"{shot_name}_animation.usda"),
        "layout": os.path.join(shot_dir, f"{shot_name}_layout.usda"),
        "layout_dir": os.path.join(shot_dir, "layout"),
    }


def _content_path(shot_dir: str, shot_name: str, version: str) -> str:
    return os.path.join(
        _paths(shot_dir, shot_name)["layout_dir"], f"{shot_name}_layout_{version}.usda"
    )


def layout_versions(shot_dir: str, shot_name: str) -> List[str]:
    """Layout version names already on disk, oldest first."""
    layout_dir = Path(_paths(shot_dir, shot_name)["layout_dir"])
    if not layout_dir.is_dir():
        return []
    found = []
    for path in layout_dir.glob(f"{shot_name}_layout_v*.usd*"):
        match = _VERSION_RE.search(path.stem)
        if match:
            found.append((int(match.group(1)), path.stem[match.start() + 1:]))
    return [name for _, name in sorted(found)]


def next_layout_version(shot_dir: str, shot_name: str) -> str:
    """`v001` for a new shot, otherwise one past the highest on disk."""
    existing = layout_versions(shot_dir, shot_name)
    highest = max((int(_VERSION_RE.search(f"_{name}").group(1)) for name in existing),
                  default=0)
    return f"v{highest + 1:03d}"


# --- the layers -----------------------------------------------------------

def _write_layout_content(
    path: str, assets: Sequence[ShotAsset], settings: ShotSettings
) -> None:
    """One layout version: the assets, bucketed by category and payloaded.

    Rewritten from scratch each time — a version is a snapshot, and editing one
    in place is what the next version is for.
    """
    stage = Usd.Stage.Open(_layer(path, clear=True))
    _apply(stage, settings)
    _shot_prim(stage)

    categories = list(BASE_CATEGORIES)
    for asset in assets:
        if asset.category not in categories:
            categories.append(asset.category)
    for category in categories:
        UsdGeom.Scope.Define(stage, f"{SHOT_PATH}/{category}")

    here = os.path.dirname(path)
    taken: Dict[str, Set[str]] = {}
    for asset in assets:
        name = _unique(asset.name, taken.setdefault(asset.category, set()))
        # No type here: a `def Xform` would beat the export's SkelRoot and
        # leave a character unskinned, so the payload supplies the type.
        prim = stage.DefinePrim(f"{SHOT_PATH}/{asset.category}/{name}")

        # The payload goes on the asset prim itself rather than a child, so the
        # prim path stays the same whichever representation is selected — that
        # is what lets the animation layer override it later.
        variants = prim.GetVariantSets().AddVariantSet(REPRESENTATION_SET)
        variants.AddVariant(LAYOUT_VARIANT)
        variants.SetVariantSelection(LAYOUT_VARIANT)
        with variants.GetVariantEditContext():
            prim.GetPayloads().AddPayload(_as_asset_path(asset.path, here))

    stage.GetRootLayer().Save()


def _write_layout_selector(
    path: str, content_path: str, version: str, settings: ShotSettings
) -> None:
    """The layer that chooses which layout version composes.

    Additive on purpose: re-run for `v002` and `v001` stays as a selectable
    variant, so switching back is a dropdown rather than a restore.
    """
    stage = Usd.Stage.Open(_layer(path))
    _apply(stage, settings)
    prim = _shot_prim(stage)

    variants = prim.GetVariantSets().AddVariantSet(LAYOUT_VERSION_SET)
    if version not in variants.GetVariantNames():
        variants.AddVariant(version)
    variants.SetVariantSelection(version)
    with variants.GetVariantEditContext():
        payloads = prim.GetPayloads()
        payloads.ClearPayloads()  # re-scaffolding one version replaces its arc
        payloads.AddPayload(_as_asset_path(content_path, os.path.dirname(path)))

    stage.GetRootLayer().Save()


def _write_contribution_layer(path: str, settings: ShotSettings) -> None:
    """An empty animation or lighting layer, created only if absent.

    Never cleared: these hold hand-authored work, and a re-scaffold of layout
    has no business touching them.
    """
    if os.path.exists(path):
        return
    stage = Usd.Stage.Open(_layer(path))
    _apply(stage, settings)
    _shot_prim(stage, define=False)
    stage.GetRootLayer().Save()


def _write_root(path: str, sublayers: Sequence[str], settings: ShotSettings) -> None:
    """The root layer, sublayering the other three strongest-first.

    Sublayers are inserted only when missing, so a root layer an artist has
    added their own layers or overrides to survives a re-scaffold.

    `defaultPrim` is set here as well as in the contributing layers, because it
    is layer metadata and does not compose up out of a sublayer: without it on
    the root, an Omniverse import has no prim to anchor on. A re-scaffold
    rewrites it. That does not migrate a shot scaffolded when the root was
    `/Shot`: running this over one composes both `/Shot` and `/World`. Delete
    the root `.usda` and `<shot>_layout.usda` first (see the README).
    """
    layer = _layer(path)
    stage = Usd.Stage.Open(layer)
    
    _apply(stage, settings)
    _shot_prim(stage)
    layer.defaultPrim = SHOT_PATH.lstrip("/")

    here = os.path.dirname(path)
    for index, sublayer in enumerate(sublayers):
        asset_path = _as_asset_path(sublayer, here)
        if asset_path not in layer.subLayerPaths:
            layer.subLayerPaths.insert(min(index, len(layer.subLayerPaths)), asset_path)

    layer.Save()


# --- the animation layer's view of the shot -------------------------------

def _asset_prims(stage: Usd.Stage) -> List[Usd.Prim]:
    """The asset prims of a shot stage: `/World/<category>/<asset>`.

    `GetAllChildren`, not `GetChildren`: in the animation layer these are
    `over`s, and the default predicate skips an undefined prim.
    """
    shot = stage.GetPrimAtPath(SHOT_PATH)
    if not shot:
        return []
    return [asset for scope in shot.GetAllChildren()
            for asset in scope.GetAllChildren()]


def _selected_layout_version(shot_dir: str, shot_name: str) -> str:
    """The layout version the shot currently composes."""
    path = _paths(shot_dir, shot_name)["layout"]
    layer = Sdf.Layer.FindOrOpen(path)
    spec = layer.GetPrimAtPath(SHOT_PATH) if layer else None
    version = spec.variantSelections.get(LAYOUT_VERSION_SET) if spec else None
    if not version:
        raise ValueError(
            f"'{shot_name}' has no layout to animate against ('{path}' is "
            f"missing or selects no version). Run scaffold_shot first."
        )
    return version


def _layout_prims(shot_dir: str, shot_name: str) -> Dict[str, List[str]]:
    """Asset name -> the prim path(s) the selected layout version gave it.

    Read from the one layout content file rather than the composed shot: the
    answer is entirely in that file, and opening the shot to get it would pull
    every asset payload. `LoadNone` keeps even that file's payloads unopened.
    """
    version = _selected_layout_version(shot_dir, shot_name)
    content = _content_path(shot_dir, shot_name, version)
    if not os.path.exists(content):
        raise ValueError(
            f"'{shot_name}' selects layout version '{version}', but "
            f"'{content}' is missing."
        )

    found: Dict[str, List[str]] = {}
    stage = Usd.Stage.Open(content, load=Usd.Stage.LoadNone)
    for prim in _asset_prims(stage):
        found.setdefault(prim.GetName(), []).append(prim.GetPath().pathString)
    return found


def _prim_path_for(
    asset: ShotAsset, layout: Dict[str, List[str]], shot_name: str
) -> str:
    """Where in the shot this asset's animation belongs.

    Checked against the layout rather than assumed, because an `over` on a path
    no layout prim occupies composes to nothing: the cache would be silently
    absent from the shot instead of loudly missing. The layout name may have
    been sanitised into an identifier, so that spelling is tried too.
    """
    for name in (asset.name, Tf.MakeValidIdentifier(asset.name)):
        paths = layout.get(name)
        if not paths:
            continue
        if len(paths) == 1:
            return paths[0]
        wanted = f"{SHOT_PATH}/{asset.category}/{name}"
        if wanted in paths:
            return wanted
        raise ValueError(
            f"'{name}' appears more than once in '{shot_name}' "
            f"({', '.join(paths)}); pass category= to say which."
        )

    raise ValueError(
        f"'{shot_name}' has no asset named '{asset.name}' in its layout. "
        f"It has: {', '.join(sorted(layout)) or 'nothing'}"
    )


def _without_layout_owned(
    targets: List[Tuple[str, ShotAsset]], shot_name: str
) -> List[Tuple[str, ShotAsset]]:
    """Drop what a sequence's layout layer owns, saying so, and fail if nothing is left.

    The export allowlist lives in `export_assets`, but an animation manifest
    from a real scene still lists the camera and the environment, and
    attaching those here would clip LO's set and override LO's camera. Done
    before any write, like the name check.
    """
    kept = []
    for prim_path, asset in targets:
        scope = next((scope for scope in LAYOUT_OWNED_SCOPES
                      if prim_path.startswith(f"{ROOT_PATH}/{scope}/")), None)
        if scope:
            print(f"Skipping '{asset.name}': {scope} is owned by the layout layer in a sequence")
        else:
            kept.append((prim_path, asset))
    if not kept:
        raise ValueError(
            f"No animation to add to '{shot_name}': everything given is owned "
            f"by the layout layer in a sequence ({', '.join(LAYOUT_OWNED_SCOPES)}).")
    return kept


def _anim_variant_name(version: str) -> str:
    """`v002`, `Anim_v002` and `2` all name the same variant."""
    name = str(version).strip()
    if _ANIM_RE.match(name):
        return name
    if re.match(r"^v\d+$", name):
        return f"{ANIM_VARIANT_PREFIX}{name}"
    if name.isdigit():
        return f"{ANIM_VARIANT_PREFIX}v{int(name):03d}"
    return name


def _anim_versions(prim: Usd.Prim) -> List[str]:
    """This prim's `Anim_v###` variants, oldest first.

    Only the ones authored where we are looking, which for the animation layer
    is the point: the layout's own `Layout` variant is not a version of it.
    """
    names = [name for name in prim.GetVariantSet(REPRESENTATION_SET).GetVariantNames()
             if _ANIM_RE.match(name)]
    return sorted(names, key=lambda name: int(_ANIM_RE.match(name).group(1)))


def _next_anim_version(prim: Usd.Prim) -> str:
    """`Anim_v001` for a first pass, otherwise one past this asset's highest."""
    existing = _anim_versions(prim)
    highest = max((int(_ANIM_RE.match(name).group(1)) for name in existing), default=0)
    return f"{ANIM_VARIANT_PREFIX}v{highest + 1:03d}"


def _set_root_time(path: str, settings: ShotSettings) -> None:
    """Put the animation's range on the root layer.

    Stage time codes are read from the root layer alone, so writing a range
    into the animation sublayer would leave the timeline untouched. Only the
    time metadata is written — up axis and scale belong to the scaffold.
    """
    layer = _layer(path)
    layer.startTimeCode = settings.start
    layer.endTimeCode = settings.end
    layer.framesPerSecond = settings.fps
    layer.timeCodesPerSecond = settings.fps
    layer.Save()


# --- public API -----------------------------------------------------------

def scaffold_shot(
    shot_dir: str,
    shot_name: str,
    assets: Iterable[ShotAsset] = (),
    manifest: Optional[str] = None,
    version: Optional[str] = None,
    settings: Optional[ShotSettings] = None,
    frame_range: Optional[Tuple[float, float]] = None,
    fps: Optional[float] = None,
) -> str:
    """Build or extend a shot, and write one layout version into it.

    `assets` is the authoritative input — build it by hand and no export is
    involved. `manifest` reads the same list out of an `export_assets` run and
    appends it, along with the frame range and fps that run recorded.

    `version=None` takes the next unused version, so calling this again after a
    re-export adds `v002` and selects it while leaving `v001` on disk and
    switchable. Passing an existing version rewrites just that one.

    Returns the root layer path — the file to open.
    """
    assets = list(assets)
    if manifest:
        from_manifest, manifest_settings = read_manifest(manifest)
        assets.extend(from_manifest)
        settings = settings or manifest_settings

    settings = settings or ShotSettings()
    if frame_range is not None:
        settings.start, settings.end = float(frame_range[0]), float(frame_range[1])
    if fps is not None:
        settings.fps = float(fps)

    if not assets:
        raise ValueError(
            f"No assets to lay out in '{shot_name}'. Pass assets=[ShotAsset(...)] "
            f"or manifest=<the {MANIFEST_NAME} from export_assets>."
        )

    paths = _paths(shot_dir, shot_name)
    os.makedirs(paths["layout_dir"], exist_ok=True)

    version = version or next_layout_version(shot_dir, shot_name)
    content = _content_path(shot_dir, shot_name, version)

    _write_layout_content(content, assets, settings)
    _write_layout_selector(paths["layout"], content, version, settings)
    for key in ("animation", "lighting"):
        _write_contribution_layer(paths[key], settings)
    # Index 0 is strongest.
    _write_root(paths["root"],
                [paths["lighting"], paths["animation"], paths["layout"]],
                settings)

    print(f"Scaffolded '{shot_name}' {version} with {len(assets)} asset(s): "
          f"{paths['root']}")
    return paths["root"]


def add_animation(
    shot_dir: str,
    shot_name: str,
    animations: Iterable[ShotAsset] = (),
    manifest: Optional[str] = None,
    version: Optional[str] = None,
) -> str:
    """Add each asset's animation cache to the shot as an `Anim_v###` variant.

    The mirror image of `scaffold_shot`: `animations=[ShotAsset(...)]` is the
    authoritative input, and `manifest=` reads the same list out of an
    `export_assets` run — an animation one, so `pipeline_step="animation"`.

    The cache is not a second prim. It joins the `Representation` variant set
    the layout already put on the asset prim, and this layer is stronger, so
    picking `Anim_v001` here means the layout payload never composes: one arc,
    same prim path, no doubled geometry.

    Versions are per asset, not per shot — animating one character again takes
    it to `Anim_v002` and leaves everyone else where they are, since a shot is
    rarely re-animated all at once. `version=` rewrites a specific one instead.

    A manifest carrying a frame range also updates the root layer, which is the
    only layer whose time codes reach the composed stage.

    A shot inside a sequence differs in three ways. Names are checked against
    the sequence's selected layout version, which is the layout the shot
    composes. The root's range is left alone, because the shot table owns it;
    a cache of the wrong length is reported by the rebuild instead. And the
    sequence's animation aggregator is rebuilt afterwards, so the new cache
    reaches the sequence timeline straight away.

    Returns the animation layer path.
    """
    animations = list(animations)
    settings: Optional[ShotSettings] = None
    if manifest:
        from_manifest, settings = read_manifest(manifest)
        animations.extend(from_manifest)

    if not animations:
        raise ValueError(
            f"No animation to add to '{shot_name}'. Pass "
            f"animations=[ShotAsset(...)] or manifest=<the {MANIFEST_NAME} "
            f"from an animation export>."
        )

    # Every name is resolved against the layout before anything is written: a
    # half-written layer after a typo in asset three is worse than no layer.
    owner = sequence_for_shot(shot_dir, shot_name)
    layout = _layout_prims(*(owner or (shot_dir, shot_name)))
    targets = [(_prim_path_for(asset, layout, shot_name), asset)
               for asset in animations]
    if owner:
        targets = _without_layout_owned(targets, shot_name)
        # Judged before anything is saved: a cache the rebuild would refuse
        # must not be left selected, or every later edit would refuse too.
        from .scaffold_sequence import validate_new_caches
        validate_new_caches(*owner, [(shot_name, prim_path, asset.path)
                                     for prim_path, asset in targets])

    paths = _paths(shot_dir, shot_name)
    stage = Usd.Stage.Open(_layer(paths["animation"]))
    here = os.path.dirname(paths["animation"])

    for prim_path, asset in targets:
        prim = stage.OverridePrim(prim_path)
        name = _anim_variant_name(version) if version else _next_anim_version(prim)

        variants = prim.GetVariantSets().AddVariantSet(REPRESENTATION_SET)
        if name not in variants.GetVariantNames():
            variants.AddVariant(name)
        variants.SetVariantSelection(name)
        with variants.GetVariantEditContext():
            payloads = prim.GetPayloads()
            payloads.ClearPayloads()  # re-running one version replaces its arc
            payloads.AddPayload(_as_asset_path(asset.path, here))
        print(f"{prim_path} -> {name}")

    stage.GetRootLayer().Save()

    if owner:
        # Imported here: scaffold_sequence imports this module at load time.
        from .scaffold_sequence import rebuild_sequence_animation
        rebuild_sequence_animation(*owner)
    elif settings and (settings.start or settings.end):
        _set_root_time(paths["root"], settings)

    print(f"Added animation for {len(targets)} asset(s) to {paths['animation']}")
    return paths["animation"]


def animation_versions(shot_dir: str, shot_name: str) -> Dict[str, List[str]]:
    """The `Anim_v###` variants each asset has, oldest first.

        {'Kena_001': ['Anim_v001', 'Anim_v002'], 'crate_01': ['Anim_v001']}

    Assets with no animation are absent rather than empty.
    """
    layer = Sdf.Layer.FindOrOpen(_paths(shot_dir, shot_name)["animation"])
    if layer is None:
        return {}

    # The stage stays in a local: a prim expires with the stage that opened it.
    stage = Usd.Stage.Open(layer, load=Usd.Stage.LoadNone)
    found: Dict[str, List[str]] = {}
    for prim in _asset_prims(stage):
        versions = _anim_versions(prim)
        if versions:
            found[prim.GetName()] = versions
    return found


def set_representation(
    shot_dir: str, shot_name: str, asset_name: str, variant: str
) -> None:
    """Pick which arc an asset composes: `Layout`, or one of its `Anim_v###`.

    The same dropdown an artist uses, for a tool or a batch. The selection is
    authored in the animation layer because that is the strongest layer holding
    this variant set — `Layout` there switches the asset back to its layout
    payload without touching the layout layer.

    For a shot inside a sequence the name is checked against the sequence's
    layout, and the sequence's animation aggregator is rebuilt afterwards, so
    switching to `Layout` puts the blocking back on the sequence timeline too.
    """
    paths = _paths(shot_dir, shot_name)
    owner = sequence_for_shot(shot_dir, shot_name)
    prim_path = _prim_path_for(
        ShotAsset(asset_name, "", ""),
        _layout_prims(*(owner or (shot_dir, shot_name))),
        shot_name,
    )

    stage = Usd.Stage.Open(_layer(paths["animation"]))
    prim = stage.OverridePrim(prim_path)
    wanted = variant if variant == LAYOUT_VARIANT else _anim_variant_name(variant)

    available = [LAYOUT_VARIANT] + _anim_versions(prim)
    if wanted not in available:
        raise ValueError(
            f"'{asset_name}' in '{shot_name}' has no representation "
            f"'{variant}'. Available: {', '.join(available)}"
        )

    if owner and wanted != LAYOUT_VARIANT:
        # Before the selection is saved, as in add_animation: a cache the
        # rebuild would refuse must not stay selected.
        from .scaffold_sequence import _variant_payload, validate_new_caches
        cache = _variant_payload(stage.GetRootLayer(), stage.GetRootLayer().GetPrimAtPath(prim_path), wanted)
        if cache:
            validate_new_caches(*owner, [(shot_name, prim_path, cache)])

    prim.GetVariantSets().AddVariantSet(REPRESENTATION_SET).SetVariantSelection(wanted)
    stage.GetRootLayer().Save()
    print(f"{prim_path} is now {wanted}")

    if owner:
        # Imported here: scaffold_sequence imports this module at load time.
        from .scaffold_sequence import rebuild_sequence_animation
        rebuild_sequence_animation(*owner)


def sequence_for_shot(shot_dir: str, shot_name: str) -> Optional[Tuple[str, str]]:
    """The sequence that owns this shot, as `(seq_dir, seq_name)`, or None.

    A shot inside a sequence sublayers the sequence's `<seq>_layout.usda`; a
    standalone shot sublayers only its own `<shot>_layout.usda`. The root
    layer's sublayer list is therefore the ownership record, and reading it
    keeps a shot and its sequence from disagreeing about where it belongs.

    Read as an `Sdf.Layer` rather than a stage: only the root's own metadata
    is needed, and composing the shot would load the whole layout.
    """
    root = _paths(shot_dir, shot_name)["root"]
    if not os.path.exists(root):
        return None
    layer = Sdf.Layer.FindOrOpen(root)
    if layer is None:
        return None
    suffix = "_layout.usda"
    # Weakest first, because the sequence layout is sublayered last; and only
    # a candidate with a shot table beside it counts, so an artist's own
    # `./fx_layout.usda` sublayer is not mistaken for a sequence.
    for entry in reversed(list(layer.subLayerPaths)):
        name = os.path.basename(entry)
        if name.endswith(suffix) and name != f"{shot_name}{suffix}":
            target = os.path.abspath(os.path.join(shot_dir, entry))
            seq_dir, seq_name = os.path.dirname(target), name[: -len(suffix)]
            if os.path.exists(shot_table_path(seq_dir, seq_name)):
                return seq_dir, seq_name
    return None


def set_layout_version(shot_dir: str, shot_name: str, version: str) -> None:
    """Switch the shot to an existing layout version.

    The same thing the artist does from the variant dropdown, for a tool or a
    batch. Refuses an unknown version rather than authoring a selection that
    resolves to nothing.

    Works on a sequence too, `set_layout_version(seq_dir, seq_name, v)`: a
    directory holding a shot table is a sequence, and its animation aggregator
    is rebuilt against the new version, so a cache for an asset that version
    lacks is reported and dropped rather than clipped onto nothing.
    """
    path = _paths(shot_dir, shot_name)["layout"]
    stage = Usd.Stage.Open(path)
    variants = stage.GetPrimAtPath(SHOT_PATH).GetVariantSet(LAYOUT_VERSION_SET)
    available = variants.GetVariantNames()
    if version not in available:
        raise ValueError(
            f"'{shot_name}' has no layout version '{version}'. "
            f"Available: {', '.join(available) or 'none'}"
        )
    variants.SetVariantSelection(version)
    stage.GetRootLayer().Save()
    print(f"'{shot_name}' layout is now {version}")

    # Imported here: scaffold_sequence imports this module at load time.
    from .scaffold_sequence import rebuild_sequence_animation
    if os.path.exists(shot_table_path(shot_dir, shot_name)):
        rebuild_sequence_animation(shot_dir, shot_name)
