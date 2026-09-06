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
    if isinstance(config, USDExportConfig):
        return config
    return load_config(config)


def _ensure_plugin() -> None:
    if not cmds.pluginInfo("mayaUsdPlugin", query=True, loaded=True):
        cmds.loadPlugin("mayaUsdPlugin")


def _assemblies_for(namespace: str) -> Tuple[str, List[str]]:
    ns = namespace.rstrip(":")
    nodes=[x for x in cmds.ls(f"{ns}:*",long=1) if "rig_grp" not in x] or []
    return ns, cmds.ls(f"{ns}:*") or []

def _apply_playback_range(flags: dict) -> None:
    """The frame range is scene state, not config.

    When the resolved flags say to bake animation, take the range from Maya's
    playback options; otherwise leave the config's static range alone.
    """
    if flags.get("animation"):
        flags["startTime"] = cmds.playbackOptions(query=True, minTime=True)
        flags["endTime"] = cmds.playbackOptions(query=True, maxTime=True)
        print(f"Baking animation from frame {flags['startTime']} to {flags['endTime']}")


def _export_selection(target_path: str, flags: dict) -> None:
    print(to_options_string(flags))
    cmds.file(
        target_path,
        force=1,
        options=to_options_string(flags),
        typ=USD_EXPORT_TRANSLATOR,
        pr=1,  # preserveReferences
        es=1,  # exportSelected
    )


def export_asset(
    namespace: str,
    target_path: str,
    pipeline_step: str = "layout",
    config: Union[USDExportConfig, str, None] = None,
) -> None:
    """Export one namespaced asset from Maya to its own USD file.

    `config` accepts a loaded USDExportConfig, a path to a YAML config, or None
    to use the config shipped with the package.

    The file is overwritten. Place the result in a shot layer by referencing it.
    """
    config = _resolve_config(config)
    _ensure_plugin()

    ns, nodes = _assemblies_for(namespace)
    if not nodes:
        cmds.warning(f"No objects found for namespace '{ns}'")
        return

    cmds.select(nodes, replace=True)

    asset_type = get_asset_type(ns, nodes, config)
    flags = config.flags_for(asset_type, pipeline_step)
    _apply_playback_range(flags)

    _export_selection(target_path, flags)
    print(f"Exported {asset_type} '{ns}' to {target_path}")


def export_assets(
    namespaces: Iterable[str],
    target_path: str,
    pipeline_step: str = "layout",
    config: Union[USDExportConfig, str, None] = None,
) -> None:
    """Export several namespaced assets into a single USD file in one pass.

    One file means one option set, so asset-type overrides can only apply when
    every namespace classifies the same way. When the selection is mixed, the
    asset-type layer is dropped — defaults plus the pipeline step only — and a
    warning names the types involved, because silently exporting a Character
    with a Prop's flags would drop its skeleton.
    """
    config = _resolve_config(config)
    _ensure_plugin()

    all_nodes: List[str] = []
    asset_types: List[str] = []
    for namespace in namespaces:
        ns, nodes = _assemblies_for(namespace)
        if not nodes:
            cmds.warning(f"No objects found for namespace '{ns}'")
            continue
        all_nodes.extend(nodes)
        asset_types.append(get_asset_type(ns, nodes, config))

    if not all_nodes:
        cmds.warning(f"Nothing to export to '{target_path}'")
        return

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

    cmds.select(all_nodes, replace=True)
    _apply_playback_range(flags)

    _export_selection(target_path, flags)
    print(f"Exported {len(all_nodes)} root(s) [{', '.join(unique_types)}] to {target_path}")
