# Export Selection, Joint Baking, and Namespace rootPrim

## Purpose

Three gaps in `export_maya_to_usd.py`, all hit while exporting characters:

1. **Selection is all-or-nothing.** `_assemblies_for()` gathers with `cmds.ls(f"{ns}:*")`,
   which takes every node in the namespace. Characters need to export only what
   is inside specific groups or objectSets, or everything *except* certain
   groups. Line 72 already attempts a `rig_grp` exclusion, but the function
   returns the unfiltered `cmds.ls()` result, so that filter is dead code.
2. **Not every joint should export, and the ones that do need real keys.**
   The joints to export are those in an objectSet named `EXPORT_ANIMATION_SET`.
   Letting `mayaUSDExport` sample them does not produce the expected result, so
   they must be baked to animCurves before the translator runs. Feature 1 exists
   to make this set reachable.
3. **`rootPrim` is a static string and a namespace is mandatory.** It is
   hardcoded to `Characters/Test` in the YAML, so every asset lands on the same
   prim path. It should be derived from the asset's namespace. Separately, an
   unnamespaced asset (a T-pose character in its own file) cannot be exported at
   all today: `cmds.ls("ns:*")` returns nothing and `export_asset` warns and bails.

## Non-Goals

- Fixing the 7 currently-failing tests. They reflect deliberate in-flight
  changes to the option schema and will keep changing; this work leaves both
  those tests and the existing option set untouched.
- Splitting bake settings across pipeline steps. Bake configuration is per asset
  type only.
- Changing `defaultPrim`. It stays whatever the config says.
- Restoring the namespace-collision check that older tests reference.

## Test Baseline

These 7 tests fail on `main` before any change (`uv run python -m pytest` from
the repo root — plain `pytest` fails to collect, as `src` is not on `sys.path`).
They must still be the *only* failures when this work is done:

```
tests/test_config.py::test_schema_declares_only_translator_options
tests/test_config.py::test_options_string_for_the_default_character_animation_export
tests/test_export_maya_to_usd.py::test_export_asset_never_passes_mayausdexport_flags
tests/test_export_maya_to_usd.py::test_export_asset_sends_config_flags_in_the_options_string
tests/test_export_maya_to_usd.py::test_export_assets_refuses_when_stripping_would_collide
tests/test_export_maya_to_usd.py::test_export_assets_names_the_colliding_namespaces_in_the_warning
tests/test_export_maya_to_usd.py::test_export_assets_allows_duplicate_names_when_not_stripping
```

## Architecture

Two new modules plus additions to the existing two:

| File | Role |
|---|---|
| `config.py` | Adds `SelectionRules` and `BakeRules` dataclasses; loads and validates them |
| `node_selection.py` | **New.** `resolve_nodes(namespace, rules)` — turns rules into a node list |
| `baking.py` | **New.** `bake_joints(nodes, rules, start, end)` — bakes transforms to animCurves |
| `export_maya_to_usd.py` | Orchestrates: classify, resolve, bake, derive rootPrim, export, restore |

`node_selection.py` and `baking.py` both take plain arguments and return plain
values, so each is testable against a fake `cmds` without touching the export
sequence.

### Config schema

`selection` and `bake` are siblings of `overrides`, never keys inside it.
`_validate_overrides()` enforces that everything under `overrides` is a real
`file -typ "USD Export"` translator flag; selection and bake settings are not
translator flags, so putting them outside preserves that invariant. Their own
keys are validated the same way `match` already is — unknown keys raise
`ConfigError` at load time.

```python
@dataclass
class SelectionRules:
    object_sets:    List[str] = field(default_factory=list)
    include_groups: List[str] = field(default_factory=list)
    exclude_groups: List[str] = field(default_factory=list)
    types:          List[str] = field(default_factory=list)

@dataclass
class BakeRules:
    types:      List[str] = field(default_factory=lambda: ["joint"])
    attributes: List[str] = field(default_factory=lambda: ["translate", "rotate", "scale"])
    sample_by:  float = 1.0
```

Both attach to `AssetTypeConfig`:

```python
@dataclass
class AssetTypeConfig:
    match:     AssetTypeMatch = field(default_factory=AssetTypeMatch)
    selection: SelectionRules = field(default_factory=SelectionRules)
    bake:      BakeRules      = field(default_factory=BakeRules)
    overrides: Dict[str, Dict[str, Any]] = field(default_factory=dict)
```

`save_to_yaml()` gains both blocks. Empty defaults mean asset types that omit
them (Prop, Environment) behave exactly as they do today.

`BakeRules` deliberately has **no `enabled` field.** Baking triggers off the
resolved `animation` flag — the same condition `_apply_playback_range()` uses.
A separate switch could contradict it (`enabled: true` with `animation: 0` bakes
keys that nothing reads), so `bake:` describes only *what* to bake.

### YAML

```yaml
asset_types:
  Character:
    match:
      path_contains: ["/characters/", "/chars/"]
      group_contains: [CHR]
    selection:
      object_sets:    [EXPORT_ANIMATION_SET]
      include_groups: [geo_grp]
      exclude_groups: [rig_grp, ctrl_grp]
      types:          []
    bake:
      types:      [joint]
      attributes: [translate, rotate, scale]
      sample_by:  1.0
    overrides:
      general:  {rootPrim: Characters}
      geometry: {exportSkels: auto, exportSkin: auto}
```

`rootPrim` under `overrides.general` changes meaning from "the full prim path"
to "the parent path"; the namespace supplies the leaf. It remains a normal
translator flag, so nothing about validation changes.

## Components

### `node_selection.resolve_nodes(namespace, rules) -> List[str]`

Returns full-path node names, deduplicated, in a stable order.

1. **Prefix.** `prefix = f"{ns}:" if ns else ""`. Every lookup below is
   `prefix + name`, so `EXPORT_ANIMATION_SET` and `Kena_01:EXPORT_ANIMATION_SET`
   take one code path. This is the entire no-namespace mechanism.
2. **Seed.** Union of `cmds.sets(prefix + s, q=True)` for each `object_sets`
   entry, plus `prefix + g` for each `include_groups` entry. A missing set or
   group warns and contributes nothing rather than raising — one stale name in a
   config should not block a publish.
3. **Recurse.** Each seed contributes itself *and* all descendants
   (`cmds.listRelatives(seed, allDescendents=True, fullPath=True)`). Applied
   uniformly: an objectSet's membership is already flat so the walk finds nothing
   extra, while a group needs it. No per-member branching.
4. **Fallback.** No `object_sets` and no `include_groups` → `cmds.ls(f"{ns}:*",
   long=True)`, today's behavior, so existing configs are unaffected.
5. **Exclude.** Resolve each `exclude_groups` entry to full paths, then drop any
   node where `node == ex or node.startswith(ex + "|")`. Ancestry is a full-path
   string test, which is why every step above requests `fullPath`/`long`.
   This applies to the step-4 fallback too, which is what finally makes line 72's
   intended `rig_grp` exclusion real.
6. **Type filter.** If `rules.types`, finish with `cmds.ls(nodes, type=rules.types)`.

**Refusal:** no namespace *and* no seed (empty `object_sets` and
`include_groups`) raises `ConfigError`. The step-4 fallback would become a bare
`cmds.ls()` over the entire scene; exporting the whole file is never the intent.
The message names both `selection=` and the asset type's `selection:` block as
the fix.

### `baking.bake_joints(nodes, rules, start, end) -> List[str]`

Filters `nodes` to `rules.types` and bakes them, returning what it baked (empty
list if nothing matched — a Prop with no joints is not an error):

```python
cmds.bakeResults(joints, simulation=True, time=(start, end),
                 sampleBy=rules.sample_by, at=rules.attributes,
                 disableImplicitControl=True, sparseAnimCurveBake=False,
                 preserveOutsideKeys=False)
```

**Why an explicit bake rather than the translator's own sampling:**
`mayaUSDExport` resolves the skeleton through the skinning graph. Joints driven
by constraints or IK whose drivers sit *outside* the exported selection sample
incorrectly, which is the observed failure. `disableImplicitControl=True`
detaches those drivers and `bakeResults` writes plain animCurves, so the
translator sees literal keys with nothing left to resolve.

### Scene restore

A context manager in the exporter:

1. If the resolved flags say `animation: 0`, or no node matches `bake.types`,
   do nothing and yield.
2. If `restore_scene=True`, check `cmds.undoInfo(q=True, state=True)` **before
   baking** and raise if the undo queue is off (common in batch Maya). Checking
   afterwards would mean discovering the rig cannot be restored only once it has
   already been destroyed.
3. `cmds.undoInfo(openChunk=True)` → bake → yield (caller exports) → in a
   `finally`, `cmds.undoInfo(closeChunk=True)` and, when `restore_scene`, a
   single `cmds.undo()`.

The frame range passed to `bake_joints` is `flags["startTime"]`/`flags["endTime"]`
as left by `_apply_playback_range()` — which populates them from
`cmds.playbackOptions` exactly when `animation` is on. Since baking runs under
that same condition, the values are always the playback range, never the
config's static fallback.

`restore_scene=False` skips both the check and the undo, leaving the scene baked.
That is the batch/headless mode: faster, no undo-stack subtleties, and the
caller accepts that the scene must not be saved and that a second export in the
same session re-bakes already-baked joints.

### rootPrim derivation

```
leaf   = namespace.rstrip(":") or Path(target_path).stem
prefix = configured_rootPrim.strip("/")
result = f"{prefix}/{sanitize(leaf)}" if prefix else sanitize(leaf)
```

`sanitize()` produces a legal USD prim name: non-alphanumeric characters become
`_`, and a leading digit gets an `_` prefix. Necessary because nested namespaces
contain `:` and filename stems contain `.`, `-`, and spaces — all illegal in a
USD identifier.

`export_assets()` (batch) keeps `rootPrim` config-only. It writes many namespaces
into one file, so no single namespace can be its root.

## Data Flow

```
export_asset(namespace, target_path, step, selection=, asset_type=, restore_scene=)
  |
  1. resolve config, ensure mayaUsdPlugin
  2. determine asset type:
       explicit asset_type=  ->  namespace probe (cmds.ls(ns:*) -> reference
       path + parent groups)  ->  guess from target_path against path_contains
       ->  config.fallback_asset_type
  3. rules = selection arg if given else asset_types[type].selection
  4. nodes = node_selection.resolve_nodes(namespace, rules)
       empty -> warn and return (unchanged behavior)
  5. flags = config.flags_for(type, step); _apply_playback_range(flags)
  6. flags["rootPrim"] = derived rootPrim
  7. with bake context (bakes joints among `nodes` when flags["animation"]):
         cmds.select(nodes, replace=True)
         file(target_path, ..., typ="USD Export", pr=1, es=1)
     -> on exit: close chunk, undo if restore_scene
```

Step 2 is two-phase because of a circular dependency: selection rules come from
the asset type, but classification inspects the nodes. With a namespace, the
probe (`cmds.ls(f"{ns}:*")`) supplies nodes to classify from, then the resolved
type's rules gather the real export set. Without a namespace there is nothing to
probe, so classification falls through to matching `target_path` against each
type's `path_contains` — publish paths mirror asset type in practice — and
`asset_type=` remains available to state it outright.

The call-time `selection=` argument **replaces** the asset type's block
wholesale rather than merging field by field. A per-field merge makes "exclude
nothing" impossible to express against a config that excludes something.

### Signature

```python
def export_asset(
    namespace: Optional[str],
    target_path: str,
    pipeline_step: str = "layout",
    config: Union[USDExportConfig, str, None] = None,
    selection: Optional[SelectionRules] = None,
    asset_type: Optional[str] = None,
    restore_scene: bool = True,
) -> None:
```

`namespace` becoming `Optional` is the only change to the existing signature,
and it is backward compatible. `export_assets()` gains `selection=` and
`restore_scene=` with the same meanings.

## Error Handling

| Condition | Behavior |
|---|---|
| objectSet or include group not in scene | `cmds.warning`, contributes nothing |
| Rules resolve to zero nodes | `cmds.warning`, return without exporting (as today) |
| No namespace and no seed rules | `ConfigError`, naming `selection=` and the `selection:` block |
| `restore_scene=True` but undo queue off | Raise **before** baking |
| Unknown key under `selection:`/`bake:` | `ConfigError` at config load |
| No node matches `bake.types` | Skip baking silently; export proceeds |
| `bakeResults` raises | Chunk closes in `finally`, then undo if `restore_scene`; error propagates |

## Testing

Maya is not importable, so tests extend the existing `FakeCmds` recorder in
`tests/test_export_maya_to_usd.py` with `sets()`,
`listRelatives(allDescendents=True)`, `undoInfo()`, `undo()`, and a recording
`bakeResults()`. Existing tests and their fixtures are not modified.

**`tests/test_node_selection.py` (new)** — the resolution table directly:
objectSet seeding; include-group descendant recursion; exclusion of a node and
its descendants by ancestry; exclusion applied to the `cmds.ls` fallback;
the unprefixed no-namespace lookups; the type filter; a missing set warning
rather than raising; the no-namespace/no-seed refusal.

**`tests/test_baking.py` (new)** — joints filtered by `bake.types`; frame range
and `sample_by` reach `bakeResults`; `attributes` passed as `at`; empty result
when nothing matches.

**Exporter tests (added to the existing file)** — bake happens *before* the
`file` call and undo *after* it; `restore_scene=False` bakes without undoing;
undo-disabled plus `restore_scene=True` raises before any bake; `rootPrim`
derives as `Characters/Kena_01`; filename stem used when unnamespaced; illegal
characters sanitized; `asset_type=` skips classification; `target_path` guessing
when unnamespaced; `selection=` overrides the asset type's block wholesale.

## Success Criteria

- A character exports only the nodes in `EXPORT_ANIMATION_SET` and the named
  include groups, with excluded groups and their descendants absent.
- Exported joints carry dense animCurve-derived samples over the playback range,
  and the scene is byte-identical to its pre-export state by default.
- `rootPrim` reads `Characters/<namespace>` per asset, and an unnamespaced T-pose
  asset exports with its filename stem as the leaf.
- The 7 baseline failures listed above remain the only failing tests.
