"""Scaffold a USD shot around already-exported assets.

The shot is four layers. The root sublayers the other three, strongest first,
so a lighting note beats an animation note beats layout:

    <shot>.usda            subLayers = [lighting, animation, layout]
    <shot>_lighting.usda
    <shot>_animation.usda  where per-asset animation versions land
    <shot>_layout.usda     a version selector, not the layout itself
    layout/<shot>_layout_v001.usda   one version's actual content

Both version axes are variant sets, so switching is a dropdown in Omniverse,
usdview or Maya rather than a file edit:

  * `/Shot` carries `layoutVersion`. Each variant payloads one content file, so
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


SHOT_PATH = "/Shot"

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

_VERSION_RE = re.compile(r"_v(\d+)$")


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

    A directory works in place of a file path.
    """
    path = Path(manifest)
    if path.is_dir():
        path = path / MANIFEST_NAME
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
    """`/Shot` as an Xform, or as an `over` in the contributing layers."""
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
        prim = UsdGeom.Xform.Define(
            stage, f"{SHOT_PATH}/{asset.category}/{name}"
        ).GetPrim()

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
    """
    layer = _layer(path)
    stage = Usd.Stage.Open(layer)
    _apply(stage, settings)

    here = os.path.dirname(path)
    for index, sublayer in enumerate(sublayers):
        asset_path = _as_asset_path(sublayer, here)
        if asset_path not in layer.subLayerPaths:
            layer.subLayerPaths.insert(min(index, len(layer.subLayerPaths)), asset_path)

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


def set_layout_version(shot_dir: str, shot_name: str, version: str) -> None:
    """Switch the shot to an existing layout version.

    The same thing the artist does from the variant dropdown, for a tool or a
    batch. Refuses an unknown version rather than authoring a selection that
    resolves to nothing.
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
