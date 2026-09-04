"""Export namespaced Maya assets into USD files.

Export options are not hardcoded here — they come from an export config (see
config.py and configs/export_config.yaml), resolved per asset type and per
pipeline step. This module only gathers scene state and hands it over.

Exports go through `file -typ "USD Export"` rather than cmds.mayaUSDExport:
the two accept different option sets, and the file translator is the one the
Maya USD export UI itself drives.
"""

from typing import Iterable, List, Optional, Sequence, Tuple, Union

try:
    import maya.cmds as cmds
except ImportError:
    cmds = None  # Fallback for testing environments

from .config import (
    USD_EXPORT_TRANSLATOR,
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


def _resolve_config(config: Union[USDExportConfig, str, None]) -> USDExportConfig:
    if isinstance(config, USDExportConfig):
        return config
    return load_config(config)


def _ensure_plugin() -> None:
    if not cmds.pluginInfo("mayaUsdPlugin", query=True, loaded=True):
        cmds.loadPlugin("mayaUsdPlugin")


def _assemblies_for(namespace: str) -> Tuple[str, List[str]]:
    ns = namespace.rstrip(":")
    return ns, cmds.ls(f"{ns}:*", assemblies=True) or []


def _stripped_name(node: str) -> str:
    """The prim name a node collapses to once namespaces are stripped."""
    return node.rsplit("|", 1)[-1].rpartition(":")[2]


def _find_strip_collisions(nodes: Sequence[str]) -> dict:
    """Group nodes that would land on the same prim name with stripping on."""
    by_name: dict = {}
    for node in nodes:
        by_name.setdefault(_stripped_name(node), []).append(node)
    return {name: group for name, group in by_name.items() if len(group) > 1}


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
        pr=0,  # preserveReferences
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

    # Stripping namespaces is what makes a batch export lossy: two assets whose
    # root nodes share a name become one prim. Refuse rather than merge them.
    if flags.get("stripNamespaces"):
        collisions = _find_strip_collisions(all_nodes)
        if collisions:
            detail = "; ".join(
                f"{name} <- {', '.join(group)}"
                for name, group in sorted(collisions.items())
            )
            cmds.warning(
                f"stripNamespaces would merge prims in '{target_path}': {detail}. "
                f"Export these namespaces to separate files, or set "
                f"stripNamespaces=0 for this export."
            )
            return

    cmds.select(all_nodes, replace=True)
    _apply_playback_range(flags)

    _export_selection(target_path, flags)
    print(f"Exported {len(all_nodes)} root(s) [{', '.join(unique_types)}] to {target_path}")
