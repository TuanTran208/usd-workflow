"""Export namespaced Maya assets into USD files.

Export options are not hardcoded here — they come from an export config (see
config.py and configs/export_config.yaml), resolved per asset type and per
pipeline step. This module only gathers scene state and hands it over.

Exports go through `file -typ "USD Export"` rather than cmds.mayaUSDExport:
the two accept different option sets, and the file translator is the one the
Maya USD export UI itself drives.
"""

import re
from contextlib import contextmanager
from pathlib import Path
from typing import Iterable, Iterator, List, Optional, Sequence, Tuple, Union

import yaml

try:
    import maya.cmds as cmds
except ImportError:
    cmds = None  # Fallback for testing environments

from . import baking, node_selection
from .config import (
    USD_EXPORT_TRANSLATOR,
    BakeRules,
    SelectionRules,
    USDExportConfig,
    load_config,
    to_options_string,
)


def _query_reference_path(nodes: Sequence[str]) -> Optional[str]:
    """Return the file path the nodes were referenced from, if any."""
    for node in nodes:
        try:
            ref_node = cmds.referenceQuery(node, referenceNode=True)
            if ref_node:
                return cmds.referenceQuery(ref_node, filename=True)
        except Exception:
            continue  # Not referenced, or the node is gone
    return None


def _query_parent_groups(nodes: Sequence[str]) -> List[str]:
    """Return the names of every ancestor group of the given nodes."""
    groups: List[str] = []
    for node in nodes:
        groups.extend(cmds.listRelatives(node, allParents=True) or [])
    return groups


def get_asset_type(namespace: str, nodes: Sequence[str], config: USDExportConfig) -> str:
    """Classify an asset using the match rules in `config`.

    Scene queries happen here; the matching itself lives in the config so new
    asset types need only a YAML entry.
    """
    return config.classify(
        reference_path=_query_reference_path(nodes),
        group_names=_query_parent_groups(nodes),
    )


# Maya's own bookkeeping reference nodes. They answer `ls(references=True)`
# but have no namespace and no nodes behind them.
_SKIPPED_REFERENCE_NODES = ("sharedReferenceNode", "_UNKNOWN_REF_NODE_")


def scene_reference_namespaces() -> List[str]:
    """Namespaces of every loaded reference in the scene, in scene order.

    This is how a batch export finds its work: one loaded reference is one
    asset, and its namespace is the only handle that carries through to the
    exported filename and root prim. An unloaded reference has no nodes to
    gather, so it is dropped rather than exported empty.
    """
    namespaces: List[str] = []
    for ref_node in cmds.ls(references=True) or []:
        if any(skip in ref_node for skip in _SKIPPED_REFERENCE_NODES):
            continue
        try:
            if not cmds.referenceQuery(ref_node, isLoaded=True):
                continue
            namespace = cmds.referenceQuery(ref_node, namespace=True, shortName=True)
        except Exception as error:
            cmds.warning(f"Skipping reference node '{ref_node}': {error}")
            continue
        namespace = (namespace or "").strip(":")
        if namespace and namespace not in namespaces:
            namespaces.append(namespace)
    return namespaces


_ILLEGAL_PRIM_CHARS = re.compile(r"[^A-Za-z0-9_]")


def _sanitize_prim_name(name: str) -> str:
    """Coerce `name` into a legal USD identifier.

    Nested namespaces contain `:` and filename stems contain `.`, `-` and
    spaces — all illegal in a prim name, and all reachable from the two
    sources we derive the leaf from.
    """
    cleaned = _ILLEGAL_PRIM_CHARS.sub("_", name)
    if not cleaned:
        return "_"
    if cleaned[0].isdigit():
        cleaned = f"_{cleaned}"
    return cleaned


# Everything Windows refuses in a filename. `:` is the one that matters — a
# nested namespace (`show:Baron`) carries it.
_ILLEGAL_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*]')


def _filename_for(namespace: str, prefix: str, extension: str) -> str:
    """`Baron` -> `Baron.usd`, with `prefix` in front and `:` flattened."""
    stem = _ILLEGAL_FILENAME_CHARS.sub("_", namespace.strip(":")) or "asset"
    suffix = extension if extension.startswith(".") else f".{extension}"
    return f"{prefix}{stem}{suffix}"


def _root_prim(namespace: Optional[str], target_path: str, configured: str) -> str:
    """Join the config's parent path with a per-asset leaf.

    `configured` is the asset type's `rootPrim`, read as a parent path rather
    than a full prim path: the namespace is what makes each asset land
    somewhere different. Unnamespaced assets — a T-pose in its own file — have
    no namespace to use, so the output filename names the prim instead.
    """
    leaf = (namespace or "").rstrip(":") or Path(target_path).stem
    prefix = (configured or "").strip("/")
    leaf = _sanitize_prim_name(leaf)
    return f"{prefix}/{leaf}" if prefix else leaf


def _classify(
    namespace: Optional[str],
    target_path: str,
    config: USDExportConfig,
    asset_type: Optional[str],
) -> str:
    """Decide the asset type, strongest signal first.

    Selection rules come from the asset type but classification reads the
    nodes, so this runs before the real gather: it probes the namespace to get
    something to classify, and the resolved type's rules then gather what
    actually exports. With no namespace there is nothing to probe, so the
    output path stands in — publish paths mirror asset type in practice.
    """
    if asset_type:
        return asset_type
    if namespace:
        probe = cmds.ls(f"{namespace.rstrip(':')}:*", long=True) or []
        if probe:
            return get_asset_type(namespace, probe, config)
    return config.classify(reference_path=target_path.replace("\\", "/"))


def _resolve_config(config: Union[USDExportConfig, str, None]) -> USDExportConfig:
    print(type(config),isinstance(config, USDExportConfig) )
    print(type(config).__name__)
    if type(config).__name__ == "USDExportConfig":
        return config
    return load_config(config)


def _ensure_plugin() -> None:
    if not cmds.pluginInfo("mayaUsdPlugin", query=True, loaded=True):
        cmds.loadPlugin("mayaUsdPlugin")


def _rules_for(
    config: USDExportConfig, asset_type: str, selection: Optional[SelectionRules]
) -> SelectionRules:
    """The call's rules, or the asset type's.

    An explicit `selection` replaces the config block wholesale rather than
    merging field by field: a per-field merge makes "exclude nothing"
    impossible to say against a config that excludes something.
    """
    if selection is not None:
        selection: SelectionRules = SelectionRules(include_groups=selection)
        return selection
    return config.asset_types[asset_type].selection


def _apply_playback_range(
    flags: dict, frame_range: Optional[Tuple[float, float]] = None
) -> None:
    """The frame range is scene state, not config.

    When the resolved flags say to bake animation, take the range from
    `frame_range` if the caller gave one, else from Maya's playback options;
    otherwise leave the config's static range alone. An explicit range exists
    because a sequence's layout export must span the whole sequence, and the
    publish script that runs it cannot be relied on to set the playback range.
    """
    if flags.get("animation"):
        if frame_range is not None:
            flags["startTime"] = float(frame_range[0])
            flags["endTime"] = float(frame_range[1])
        else:
            flags["startTime"] = cmds.playbackOptions(query=True, minTime=True)
            flags["endTime"] = cmds.playbackOptions(query=True, maxTime=True)
        print(f"Baking animation from frame {flags['startTime']} to {flags['endTime']}")


@contextmanager
def _baked(
    nodes: Sequence[str],
    rules: BakeRules,
    flags: dict,
    restore_scene: bool,
) -> Iterator[None]:
    """Bake the joints in `nodes` for the duration of the export.

    Baking replaces constraint and IK output with dense keys, which is a
    destructive edit to the animator's scene. By default the whole thing runs
    inside one undo chunk that is undone once the file is written, so the rig
    is exactly as it was found.
    """
    joints = baking.joints_to_bake(nodes, rules) if flags.get("animation") else []
    if not joints:
        yield
        return

    if restore_scene and not cmds.undoInfo(query=True, state=True):
        # Checked before baking on purpose: afterwards the rig is already gone
        # and there is no way to put it back.
        raise RuntimeError(
            "restore_scene=True needs Maya's undo queue, which is off in this "
            "session. Enable undo, or pass restore_scene=False to accept a "
            "scene left with baked joints."
        )

    cmds.undoInfo(openChunk=True)
    try:
        baking.bake_joints(joints, rules, flags["startTime"], flags["endTime"])
        print(f"Baked {len(joints)} joint(s) before export")
        yield
    finally:
        cmds.undoInfo(closeChunk=True)
        if restore_scene:
            cmds.undo()


def _export_selection(target_path: str, flags: dict) -> None:
    cmds.file(
        target_path,
        force=1,
        options=to_options_string(flags),
        typ=USD_EXPORT_TRANSLATOR,
        pr=1,  # preserveReferences
        es=1,  # exportSelected
    )


def _landed(target_path: str, label: str) -> bool:
    """Whether the batch's export actually left a file behind.

    `file -es` can warn and return normally when the translator refuses a
    selection — a node type it will not translate, a locked path, a skeleton it
    cannot resolve — so a call that did not raise is not proof of an export.

    Checked in the batch rather than in `export_asset`, because the batch is
    what writes the manifest: a path recorded there that was never written
    becomes a shot payloading a file that does not exist, and an asset quietly
    missing from the layout. A direct `export_asset` call still returns its
    path and leaves the translator's own warnings to the caller.
    """
    if Path(target_path).is_file():
        return True
    cmds.warning(
        f"Export of '{label}' wrote no file to '{target_path}'; "
        f"leaving it out of the manifest"
    )
    return False


def export_asset(
    namespace: Optional[str],
    target_path: str,
    pipeline_step: str = "layout",
    config: Union[USDExportConfig, str, None] = None,
    selection: Optional[SelectionRules] = None,
    asset_type: Optional[str] = None,
    restore_scene: bool = True,
    frame_range: Optional[Tuple[float, float]] = None,
) -> Optional[str]:
    """Export one asset from Maya to its own USD file.

    `config` accepts a loaded USDExportConfig, a path to a YAML config, or None
    to use the config shipped with the package.

    `namespace` may be None for an asset that has none — a T-pose published on
    its own — in which case the asset type's selection rules are looked up
    unprefixed and the output filename names the root prim.

    `selection` replaces the asset type's rules for this call. `asset_type`
    skips classification. `restore_scene=False` leaves baked joints in the
    scene, which is faster and only appropriate in batch. `frame_range` is a
    (start, end) pair that replaces Maya's playback range for the bake and the
    export; it only matters when the step animates.

    This does not consult the step's asset type allowlist: asking for one asset
    by name is an explicit request. The allowlist is applied by `export_assets`,
    which picks assets from the whole scene.

    The file is overwritten. Place the result in a shot layer by referencing it.
    Returns the path written, or None when there was nothing to export.
    """
    config = _resolve_config(config)
    _ensure_plugin()
        
    asset_type = _classify(namespace, target_path, config, asset_type)
    rules = _rules_for(config, asset_type, selection)
    nodes = node_selection.resolve_nodes(namespace, rules)
    if not nodes:
        cmds.warning(
            f"No objects to export for '{namespace or target_path}' "
            f"(asset type {asset_type})"
        )
        return None

    flags = config.flags_for(asset_type, pipeline_step)
    _apply_playback_range(flags, frame_range)
    flags["rootPrim"] = _root_prim(namespace, target_path, flags.get("rootPrim", ""))

    with _baked(nodes, config.asset_types[asset_type].bake, flags, restore_scene):
        cmds.select(nodes, replace=True)
        _export_selection(target_path, flags)

    print(f"Exported {asset_type} '{namespace or Path(target_path).stem}' "
          f"({len(nodes)} node(s)) to {target_path}")
    return target_path


MANIFEST_NAME = "export_manifest.yaml"

# Maya names its time unit; USD wants a number. Custom rates come back as
# "48fps", which the pattern below covers.
_FPS_FOR_TIME_UNIT = {
    "game": 15.0, "film": 24.0, "pal": 25.0, "ntsc": 30.0,
    "show": 48.0, "palf": 50.0, "ntscf": 60.0,
}


def _scene_fps() -> Optional[float]:
    """Maya's playback rate as a number, or None if the unit is unrecognised."""
    unit = cmds.currentUnit(query=True, time=True) or ""
    if unit in _FPS_FOR_TIME_UNIT:
        return _FPS_FOR_TIME_UNIT[unit]
    match = re.match(r"^([\d.]+)fps$", unit)
    return float(match.group(1)) if match else None


def _write_manifest(
    directory: Path,
    exported: Sequence[dict],
    pipeline_step: str,
    config: USDExportConfig,
    prefix: str = "",
    frame_range: Optional[Tuple[float, float]] = None,
) -> str:
    """Record what a batch produced, for whatever builds the shot next.

    The asset type is the reason this file exists: it decides which scope an
    asset lands in, and neither the exported filename nor the USD file itself
    carries it. The frame range rides along because the shot's layers all want
    the same one: the explicit `frame_range` the batch exported with if there
    was one, else Maya's playback range when the step animates.

    `prefix` is the one the batch gave its files, so the manifest sits with
    them under the same name: a layout batch and an animation batch sharing an
    output directory each keep their own, where one plain `export_manifest.yaml`
    would leave the second overwriting the first.

    YAML, like the export config, so there is one format in the repo and one
    that reads well by hand — a shot laid out from assets that never came
    through `export_assets` just needs this file written manually.
    """
    if frame_range is not None:
        recorded_range = [float(frame_range[0]), float(frame_range[1])]
    elif config.flags_for(None, pipeline_step).get("animation"):
        recorded_range = [
            cmds.playbackOptions(query=True, minTime=True),
            cmds.playbackOptions(query=True, maxTime=True),
        ]
    else:
        recorded_range = None

    manifest = {
        "version": 1,
        "output_dir": str(directory).replace("\\", "/"),
        "pipeline_step": pipeline_step,
        "frame_range": recorded_range,
        "fps": _scene_fps(),
        "assets": [
            {**entry, "path": entry["path"].replace("\\", "/")} for entry in exported
        ],
    }

    path = directory / f"{prefix}{MANIFEST_NAME}"
    path.write_text(
        yaml.safe_dump(manifest, sort_keys=False, default_flow_style=False),
        encoding="utf-8",
    )
    print(f"Wrote {path}")
    return str(path)


def export_assets(
    output_dir: str,
    namespaces: Optional[Iterable[str]] = None,
    pipeline_step: str = "layout",
    config: Union[USDExportConfig, str, None] = None,
    selection: Optional[list] = None,
    prefix: str = "",
    extension: str = ".usd",
    restore_scene: bool = True,
    write_manifest: bool = True,
    frame_range: Optional[Tuple[float, float]] = None,
) -> List[str]:
    """Export each asset in the scene to its own USD file under `output_dir`.

    One file per asset is what a shot layer wants: it references them, so each
    can be versioned and re-published without touching the others. Two
    characters, an environment and a prop become four files, and each carries
    the flags its own asset type resolves — which one combined file cannot do,
    since a Character's skeleton flags would have to apply to the prop too.

    `namespaces=None` takes every loaded reference in the scene. The namespace
    names the file, so `Baron` lands on `<output_dir>/Baron.usd`, and `prefix`
    goes in front of that. The directory is created if it does not exist.

    Returns the paths actually written. One asset failing is warned about and
    skipped rather than abandoning the rest of the batch — a broken rig in
    shot 40 should not cost you the other three exports. A raised error, an
    empty selection and a translator that wrote no file are all handled the
    same way: warn, leave the asset out of the manifest, carry on. A closing
    warning names everything that did not make it, so a farm log shows what
    needs re-exporting without a diff of the output directory.

    `write_manifest` also drops a `<prefix>export_manifest.yaml` beside the
    files, recording each asset's type and the frame range. scaffold_shot can
    read it to bucket assets into the shot's scopes — neither the filenames nor
    the USD files themselves carry the asset type.

    `frame_range` is a (start, end) pair used for every asset's bake and
    recorded in the manifest in place of Maya's playback range. A sequence
    layout export passes the whole sequence's range here, because the playback
    range is not something the publish script can be trusted to have set.

    Assets whose type the `pipeline_step` does not export (its `asset_types`
    allowlist) are skipped with a printed note: Anim must never export a
    Camera or Environment, or it would override the camera layout set. A
    skipped asset is neither a failure nor in the manifest.
    """
    config = _resolve_config(config)
    _ensure_plugin()

    if namespaces is None:
        namespaces = scene_reference_namespaces()
    else:
        namespaces = list(namespaces)
    if not namespaces:
        cmds.warning(f"No assets to export to '{output_dir}'")
        return []

    directory = Path(output_dir)
    directory.mkdir(parents=True, exist_ok=True)

    written: List[str] = []
    exported: List[dict] = []
    failed: List[str] = []
    claimed: dict = {}
    for namespace in namespaces:
        filename = _filename_for(namespace, prefix, extension)
        if filename in claimed:
            # Distinct namespaces can flatten to the same filename. Silently
            # overwriting would leave one asset missing with no sign of it.
            cmds.warning(
                f"'{namespace}' and '{claimed[filename]}' both resolve to "
                f"'{filename}'; skipping '{namespace}'"
            )
            continue
        claimed[filename] = namespace
        asset_type = _classify(namespace, str(directory / filename), config, None)
        if not config.step_exports(pipeline_step, asset_type):
            types = config.pipeline_steps[pipeline_step].asset_types
            print(
                f"Skipping {asset_type} '{namespace}': the '{pipeline_step}' "
                f"step exports only {', '.join(types)}"
            )
            continue

        try:
            path = export_asset(
                namespace,
                str(directory / filename),
                pipeline_step=pipeline_step,
                config=config,
                selection=selection,
                restore_scene=restore_scene,
                frame_range=frame_range,
            )
        except Exception as error:
            # A rig the translator chokes on, an empty selection, a locked
            # path: whatever went wrong is this asset's problem, not the
            # batch's. Name it and move on.
            cmds.warning(f"Export failed for '{namespace}': {error}")
            failed.append(namespace)
            continue

        if not path:
            # Nothing to export — export_asset warned already. Recorded here
            # only so the summary can name it.
            failed.append(namespace)
            continue

        if not _landed(path, namespace):
            failed.append(namespace)
            continue

        written.append(path)
        exported.append({
            "namespace": namespace,
            "asset_type": asset_type,
            "path": path,
            "root_prim": _root_prim(namespace, path, ""),
        })

    # Only what actually landed: the manifest is what scaffold_shot builds the
    # shot from, so an asset that failed must be absent from it rather than
    # present and unresolvable.
    if write_manifest and exported:
        _write_manifest(
            directory, exported, pipeline_step, config, prefix, frame_range
        )

    print(f"Exported {len(written)} of {len(namespaces)} asset(s) to {directory}")
    if failed:
        cmds.warning(
            f"{len(failed)} of {len(namespaces)} asset(s) did not export and "
            f"are absent from the manifest: {', '.join(failed)}"
        )
    return written


def export_combined(
    namespaces: Iterable[str],
    target_path: str,
    pipeline_step: str = "layout",
    config: Union[USDExportConfig, str, None] = None,
    selection: Optional[list] = None,
    restore_scene: bool = True,
    frame_range: Optional[Tuple[float, float]] = None,
) -> Optional[str]:
    """Export several namespaced assets into a single USD file in one pass.

    Prefer `export_assets`, which gives each asset its own file and so its own
    version history. This exists for the cases that genuinely want one file —
    a set dressing bundle, a throwaway turntable.

    One file means one option set, so asset-type overrides can only apply when
    every namespace classifies the same way. When the selection is mixed, the
    asset-type layer is dropped — defaults plus the pipeline step only — and a
    warning names the types involved, because silently exporting a Character
    with a Prop's flags would drop its skeleton.

    `rootPrim` stays as configured here: many namespaces share one file, so no
    single namespace can be its root.

    `frame_range` replaces Maya's playback range for the bake and the export,
    as in `export_assets`. The step's asset type allowlist is not applied here:
    the caller names the namespaces, so they are taken as asked for.
    """
    config = _resolve_config(config)
    _ensure_plugin()

    all_nodes: List[str] = []
    asset_types: List[str] = []
    bake_rules = BakeRules()
    for namespace in namespaces:
        resolved = _classify(namespace, target_path, config, None)
        rules = _rules_for(config, resolved, selection)
        nodes = node_selection.resolve_nodes(namespace, rules)
        if not nodes:
            cmds.warning(f"No objects found for namespace '{namespace}'")
            continue
        all_nodes.extend(nodes)
        asset_types.append(resolved)
        bake_rules = config.asset_types[resolved].bake

    if not all_nodes:
        cmds.warning(f"Nothing to export to '{target_path}'")
        return None

    unique_types = sorted(set(asset_types))
    if len(unique_types) == 1:
        asset_type = unique_types[0]
    else:
        asset_type = None
        cmds.warning(
            f"Mixed asset types in one export ({', '.join(unique_types)}); "
            f"using default flags for '{pipeline_step}'. Export each type "
            f"separately to keep its overrides."
        )

    flags = config.flags_for(asset_type, pipeline_step)
    _apply_playback_range(flags, frame_range)

    with _baked(all_nodes, bake_rules, flags, restore_scene):
        cmds.select(all_nodes, replace=True)
        _export_selection(target_path, flags)

    print(f"Exported {len(all_nodes)} node(s) [{', '.join(unique_types)}] to {target_path}")
    return target_path
