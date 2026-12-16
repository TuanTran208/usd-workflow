"""Turn selection rules into the node list an export selects.

`cmds.ls(f"{ns}:*")` takes everything in a namespace, which is wrong for a
character: the rig controls, and the helper joints that exist only to drive
them, have no place in the USD file. These rules narrow the gather to tagged
object sets and named groups, then subtract whatever must never ship.

Every query asks for full paths. Exclusion is an ancestry test done as a
string prefix compare, and that is only correct on unambiguous full paths.
"""

from typing import Iterable, List, Optional, Sequence

try:
    import maya.cmds as cmds
except ImportError:
    cmds = None  # Fallback for testing environments

from .config import ConfigError, SelectionRules


def _dedup(nodes: Iterable[str]) -> List[str]:
    """Unique nodes, first occurrence order — selection order is reproducible."""
    seen = set()
    unique: List[str] = []
    for node in nodes:
        if node not in seen:
            seen.add(node)
            unique.append(node)
    return unique


def _qualified(prefix: str, name: str) -> Optional[str]:
    """Resolve `name` inside the namespace, falling back to the scene root.

    A referenced character normally carries its own EXPORT_ANIMATION_SET, but
    some rigs keep the tag set outside the namespace. Falling back keeps those
    working; the warning makes it visible rather than surprising.
    """
    if prefix:
        qualified = f"{prefix}{name}"
        if cmds.objExists(qualified):
            return qualified
        if cmds.objExists(name):
            cmds.warning(
                f"'{qualified}' not found; using '{name}' from the scene root"
            )
            return name
    elif cmds.objExists(name):
        return name
    cmds.warning(f"Selection rule names '{name}', which is not in the scene")
    return None


def _with_descendants(node: str) -> List[str]:
    """The node and everything under it, as full paths.

    Applied to every seed uniformly. An object set's membership is already
    flat, so this finds nothing extra there; a group needs it. One rule beats
    branching on what each seed happens to be.
    """
    roots = cmds.ls(node, long=True) or []
    found = list(roots)
    for root in roots:
        found.extend(
            cmds.listRelatives(root, allDescendents=True, fullPath=True) or []
        )
    return found


def _seeds(prefix: str, rules: SelectionRules) -> List[str]:
    seeds: List[str] = []
    for set_name in rules.object_sets:
        qualified = _qualified(prefix, set_name)
        if qualified:
            seeds.extend(cmds.sets(qualified, query=True) or [])
    for group in rules.include_groups:
        qualified = _qualified(prefix, group)
        if qualified:
            seeds.append(qualified)
    return seeds


def _without_excluded(
    nodes: Sequence[str], prefix: str, exclude_groups: Sequence[str]
) -> List[str]:
    roots: List[str] = []
    for group in exclude_groups:
        qualified = _qualified(prefix, group)
        if qualified:
            roots.extend(cmds.ls(qualified, long=True) or [])
    if not roots:
        return list(nodes)
    return [
        node
        for node in nodes
        if not any(node == root or node.startswith(f"{root}|") for root in roots)
    ]


def resolve_nodes(namespace: Optional[str], rules: SelectionRules) -> List[str]:
    """Full paths of the nodes `rules` selects, deduplicated and stable.

    An empty result is a legitimate outcome — a stale set name, say — and the
    caller warns and skips rather than exporting something unintended.
    """
    prefix = f"{namespace.rstrip(':')}:" if namespace else ""

    seeds = _seeds(prefix, rules)
    if seeds:
        nodes: List[str] = []
        for seed in seeds:
            nodes.extend(_with_descendants(seed))
    elif rules.has_seed:
        # The rules named sets or groups and none of them resolved. Falling
        # back to the namespace here would quietly export the whole rig, which
        # is the exact thing the rules exist to prevent.
        nodes = []
    elif prefix:
        nodes = cmds.ls(f"{prefix}*", long=True) or []
    else:
        raise ConfigError(
            "Cannot resolve nodes without a namespace and without selection "
            "rules: there is nothing to gather from, and falling back would "
            "export the entire scene. Give the asset type a `selection:` block "
            "with object_sets or include_groups, or pass selection= to the "
            "export call."
        )

    # `exclude_groups` filters what the seeds captured — rig controls,
    # helper joints — but the caller who asks for all meshes via `types`
    # means it, so those survive the exclusion step.
    nodes = _without_excluded(_dedup(nodes), prefix, rules.exclude_groups)
    if rules.types:
        type_nodes = _dedup(cmds.ls(f"{prefix}*", long=True, type=rules.types) or [])
        nodes.extend(type_nodes)

    return nodes
