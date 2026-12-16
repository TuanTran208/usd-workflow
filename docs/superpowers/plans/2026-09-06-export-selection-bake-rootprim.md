# Export Selection, Joint Baking, and Namespace rootPrim Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let a character export only the nodes named by objectSets/groups (minus excluded groups), bake those joints to animCurves before the USD translator runs, and derive `rootPrim` from the asset's namespace — including assets that have no namespace.

**Architecture:** Two new leaf modules with no knowledge of the export sequence — `node_selection.py` (rules → node list) and `baking.py` (nodes → baked joints) — plus two new dataclasses in `config.py` that sit *beside* `overrides`, never inside it. `export_maya_to_usd.py` stays the only orchestrator: it classifies, resolves, bakes inside an undo chunk, derives `rootPrim`, exports, then undoes.

**Tech Stack:** Python 3.10, `maya.cmds` (import-guarded — absent in tests), PyYAML, pytest.

**Spec:** `docs/superpowers/specs/2026-09-06-export-selection-bake-rootprim-design.md`

## Global Constraints

- Tests run as `uv run python -m pytest` **from the repo root**. Plain `pytest` fails to collect (`src` is not on `sys.path`). Do not add `sys.path` manipulation to fix this — it is out of scope.
- **These 7 tests already fail on `main` and must remain the only failures.** Never edit them, and never edit `src/usd_pipeline/configs/export_config.yaml`'s existing flag values to make them pass:
  ```
  tests/test_config.py::test_schema_declares_only_translator_options
  tests/test_config.py::test_options_string_for_the_default_character_animation_export
  tests/test_export_maya_to_usd.py::test_export_asset_never_passes_mayausdexport_flags
  tests/test_export_maya_to_usd.py::test_export_asset_sends_config_flags_in_the_options_string
  tests/test_export_maya_to_usd.py::test_export_assets_refuses_when_stripping_would_collide
  tests/test_export_maya_to_usd.py::test_export_assets_names_the_colliding_namespaces_in_the_warning
  tests/test_export_maya_to_usd.py::test_export_assets_allows_duplicate_names_when_not_stripping
  ```
- **Never modify `tests/test_config.py` or `tests/test_export_maya_to_usd.py`.** All new tests go in new files. This is why new test files exist rather than new functions in the existing ones.
- Anything under `overrides:` in the YAML must be a real `file -typ "USD Export"` translator flag. `selection:` and `bake:` are siblings of `overrides`, never keys inside it.
- Every `cmds` query that feeds selection asks for full paths (`long=True` / `fullPath=True`). Exclusion is a string-prefix ancestry test that is only correct on unambiguous full paths.
- `maya.cmds` is imported behind `try/except ImportError` in every new module, matching the existing pattern.
- Comment density and docstring voice match the existing modules: explain *why*, not *what*.

---

### Task 1: Config schema for `selection:` and `bake:`

**Files:**
- Modify: `src/usd_pipeline/config.py` (add dataclasses near `AssetTypeMatch:139-150`; extend `load_from_yaml:303-348` and `save_to_yaml:287-301`)
- Modify: `src/usd_pipeline/configs/export_config.yaml` (add blocks to `Character` only)
- Test: `tests/test_config_selection.py` (create)

**Interfaces:**
- Consumes: nothing.
- Produces: `SelectionRules(object_sets: List[str], include_groups: List[str], exclude_groups: List[str], types: List[str])` with property `has_seed -> bool`; `BakeRules(types: List[str], attributes: List[str], sample_by: float)`; `AssetTypeConfig.selection: SelectionRules` and `AssetTypeConfig.bake: BakeRules`. All exported from `src.usd_pipeline.config`.

- [ ] **Step 1: Write the failing tests**

Create `tests/test_config_selection.py`:

```python
"""Selection and bake rules in the export config.

These live beside `overrides` rather than inside it: `_validate_overrides`
guarantees every key under `overrides` is a real USD Export translator flag,
and selection/bake settings are not translator flags.
"""

import pytest
import yaml

from src.usd_pipeline.config import (
    BakeRules,
    ConfigError,
    SelectionRules,
    USDExportConfig,
    load_default_config,
)


def write_config(tmp_path, data):
    path = tmp_path / "cfg.yaml"
    path.write_text(yaml.dump(data), encoding="utf-8")
    return str(path)


def test_asset_type_defaults_to_empty_selection_rules():
    """A type with no `selection:` block keeps today's whole-namespace behavior."""
    rules = load_default_config().asset_types["Prop"].selection

    assert rules.object_sets == []
    assert rules.include_groups == []
    assert rules.exclude_groups == []
    assert rules.has_seed is False


def test_selection_rules_load_from_yaml(tmp_path):
    path = write_config(tmp_path, {
        "asset_types": {
            "Character": {
                "selection": {
                    "object_sets": ["EXPORT_ANIMATION_SET"],
                    "include_groups": ["geo_grp"],
                    "exclude_groups": ["rig_grp", "ctrl_grp"],
                },
            },
        },
    })

    rules = USDExportConfig.load_from_yaml(path).asset_types["Character"].selection

    assert rules.object_sets == ["EXPORT_ANIMATION_SET"]
    assert rules.include_groups == ["geo_grp"]
    assert rules.exclude_groups == ["rig_grp", "ctrl_grp"]
    assert rules.has_seed is True


def test_has_seed_is_true_for_include_groups_alone(tmp_path):
    path = write_config(tmp_path, {
        "asset_types": {"Character": {"selection": {"include_groups": ["geo_grp"]}}},
    })

    assert USDExportConfig.load_from_yaml(path).asset_types["Character"].selection.has_seed


def test_unknown_selection_key_is_rejected(tmp_path):
    path = write_config(tmp_path, {
        "asset_types": {"Character": {"selection": {"objectsets": ["X"]}}},
    })

    with pytest.raises(ConfigError) as excinfo:
        USDExportConfig.load_from_yaml(path)

    assert "objectsets" in str(excinfo.value)
    assert "object_sets" in str(excinfo.value)


def test_bake_rules_default_to_joints_and_transforms():
    rules = load_default_config().asset_types["Prop"].bake

    assert rules.types == ["joint"]
    assert rules.attributes == ["translate", "rotate", "scale"]
    assert rules.sample_by == 1.0


def test_bake_rules_load_from_yaml(tmp_path):
    path = write_config(tmp_path, {
        "asset_types": {
            "Character": {"bake": {"types": ["joint", "transform"], "sample_by": 0.5}},
        },
    })

    rules = USDExportConfig.load_from_yaml(path).asset_types["Character"].bake

    assert rules.types == ["joint", "transform"]
    assert rules.sample_by == 0.5
    assert rules.attributes == ["translate", "rotate", "scale"]


def test_unknown_bake_key_is_rejected(tmp_path):
    path = write_config(tmp_path, {
        "asset_types": {"Character": {"bake": {"enabled": True}}},
    })

    with pytest.raises(ConfigError) as excinfo:
        USDExportConfig.load_from_yaml(path)

    assert "enabled" in str(excinfo.value)


def test_selection_is_not_accepted_inside_overrides(tmp_path):
    """`overrides` holds translator flags only; a `selection` section there is a typo."""
    path = write_config(tmp_path, {
        "asset_types": {"Character": {"overrides": {"selection": {"object_sets": []}}}},
    })

    with pytest.raises(ConfigError) as excinfo:
        USDExportConfig.load_from_yaml(path)

    assert "unknown section 'selection'" in str(excinfo.value)


def test_round_trip_preserves_selection_and_bake(tmp_path):
    source = write_config(tmp_path, {
        "asset_types": {
            "Character": {
                "selection": {"object_sets": ["EXPORT_ANIMATION_SET"],
                              "exclude_groups": ["rig_grp"]},
                "bake": {"sample_by": 0.25},
            },
        },
    })
    config = USDExportConfig.load_from_yaml(source)
    out = str(tmp_path / "out.yaml")

    config.save_to_yaml(out)
    reloaded = USDExportConfig.load_from_yaml(out)

    assert reloaded.asset_types["Character"].selection.object_sets == ["EXPORT_ANIMATION_SET"]
    assert reloaded.asset_types["Character"].selection.exclude_groups == ["rig_grp"]
    assert reloaded.asset_types["Character"].bake.sample_by == 0.25


def test_shipped_config_gives_character_the_animation_set():
    rules = load_default_config().asset_types["Character"].selection

    assert "EXPORT_ANIMATION_SET" in rules.object_sets
    assert "rig_grp" in rules.exclude_groups


def test_shipped_config_root_prim_is_a_parent_path_only():
    """rootPrim is now a prefix; the namespace supplies the leaf."""
    flags = load_default_config().flags_for("Character", "animation")

    assert flags["rootPrim"] == "Characters"
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run python -m pytest tests/test_config_selection.py -v`
Expected: FAIL — `ImportError: cannot import name 'SelectionRules'`.

- [ ] **Step 3: Add the two dataclasses**

In `src/usd_pipeline/config.py`, insert after `AssetTypeMatch` (line 144) and before `AssetTypeConfig`:

```python
@dataclass
class SelectionRules:
    """Which scene nodes an export gathers.

    Not translator flags: these drive the `cmds` queries that build the export
    selection, so they sit beside `overrides` rather than inside it. Naming any
    object set or include group narrows the export to those nodes and their
    descendants; naming none falls back to the whole namespace.
    """
    object_sets: List[str] = field(default_factory=list)
    include_groups: List[str] = field(default_factory=list)
    exclude_groups: List[str] = field(default_factory=list)
    types: List[str] = field(default_factory=list)

    @property
    def has_seed(self) -> bool:
        """True when the rules name somewhere to start gathering from."""
        return bool(self.object_sets or self.include_groups)


@dataclass
class BakeRules:
    """What to bake before handing the selection to the translator.

    There is deliberately no `enabled` flag: baking triggers off the resolved
    `animation` flag, so a second switch could only ever contradict it.
    """
    types: List[str] = field(default_factory=lambda: ["joint"])
    attributes: List[str] = field(
        default_factory=lambda: ["translate", "rotate", "scale"]
    )
    sample_by: float = 1.0
```

- [ ] **Step 4: Attach them to `AssetTypeConfig`**

Replace the `AssetTypeConfig` definition:

```python
@dataclass
class AssetTypeConfig:
    match: AssetTypeMatch = field(default_factory=AssetTypeMatch)
    selection: SelectionRules = field(default_factory=SelectionRules)
    bake: BakeRules = field(default_factory=BakeRules)
    overrides: Dict[str, Dict[str, Any]] = field(default_factory=dict)
```

- [ ] **Step 5: Add the shared key validator**

Add above `_validate_overrides`:

```python
def _validate_keys(raw: Any, allowed: Iterable[str], where: str) -> Dict[str, Any]:
    """Reject unknown keys in a dataclass-shaped YAML block."""
    if not isinstance(raw, dict):
        raise ConfigError(f"{where}: expected a mapping")
    allowed = set(allowed)
    unknown = set(raw) - allowed
    if unknown:
        raise ConfigError(
            f"{where}: unknown key(s) {', '.join(sorted(unknown))}. "
            f"Available: {', '.join(sorted(allowed))}"
        )
    return raw
```

- [ ] **Step 6: Load and save the new blocks**

In `load_from_yaml`, replace the whole `for name, raw in (data.get("asset_types") or {}).items():` body with:

```python
        for name, raw in (data.get("asset_types") or {}).items():
            raw = raw or {}
            match_raw = _validate_keys(
                raw.get("match") or {},
                ("path_contains", "group_contains"),
                f"asset_types.{name}.match",
            )
            selection_raw = _validate_keys(
                raw.get("selection") or {},
                (f.name for f in fields(SelectionRules)),
                f"asset_types.{name}.selection",
            )
            bake_raw = _validate_keys(
                raw.get("bake") or {},
                (f.name for f in fields(BakeRules)),
                f"asset_types.{name}.bake",
            )
            asset_types[name] = AssetTypeConfig(
                match=AssetTypeMatch(**match_raw),
                selection=SelectionRules(**selection_raw),
                bake=BakeRules(**bake_raw),
                overrides=_validate_overrides(
                    raw.get("overrides") or {}, f"asset_types.{name}.overrides"
                ),
            )
```

Note `_validate_keys` replaces the hand-rolled `unknown = set(match_raw) - {...}` check that was inline — same error wording shape, now shared by three blocks.

In `save_to_yaml`, replace the `asset_types` comprehension:

```python
            "asset_types": {
                name: {
                    "match": asdict(cfg.match),
                    "selection": asdict(cfg.selection),
                    "bake": asdict(cfg.bake),
                    "overrides": cfg.overrides,
                }
                for name, cfg in self.asset_types.items()
            },
```

`asdict` skips the `has_seed` property, so the round trip stays clean.

- [ ] **Step 7: Run the config tests**

Run: `uv run python -m pytest tests/test_config_selection.py -v`
Expected: the two `test_shipped_config_*` tests still FAIL (the YAML has no `selection:` block yet); everything else PASSES.

- [ ] **Step 8: Update the shipped YAML**

In `src/usd_pipeline/configs/export_config.yaml`, replace the `Character` entry (lines 62-70) with:

```yaml
  Character:
    match:
      path_contains: ["/characters/", "/chars/"]
      group_contains: [CHR]
    # Only the joints the rigger tagged, plus the geo. The rig controls and the
    # helper joints that merely drive them have no place in the USD file.
    selection:
      object_sets: [EXPORT_ANIMATION_SET]
      include_groups: [geo_grp]
      exclude_groups: [rig_grp, ctrl_grp]
    bake:
      types: [joint]
      attributes: [translate, rotate, scale]
      sample_by: 1.0
    overrides:
      general:
        # A parent path only: export_asset appends the namespace as the leaf,
        # so each asset lands on Characters/<namespace>.
        rootPrim: Characters
      geometry:
        exportSkels: auto
        exportSkin: auto
        exportBlendShapes: 0
```

Leave `defaults.general.rootPrim` (`"Characters/Test"`) alone — it is the fallback for types with no override and is not part of this task.

- [ ] **Step 9: Run the full suite and confirm the baseline**

Run: `uv run python -m pytest -q`
Expected: `tests/test_config_selection.py` all PASS. Total failures still exactly the 7 baseline tests from Global Constraints — no more, and none newly added.

- [ ] **Step 10: Commit**

```bash
git add src/usd_pipeline/config.py src/usd_pipeline/configs/export_config.yaml tests/test_config_selection.py
git commit -m "feat(config): add selection and bake rules to asset types"
```

---

### Task 2: `node_selection.resolve_nodes`

**Files:**
- Create: `src/usd_pipeline/node_selection.py`
- Create: `tests/conftest.py` (shared `FakeMaya` double for all new test files)
- Test: `tests/test_node_selection.py` (create)

**Interfaces:**
- Consumes: `SelectionRules`, `ConfigError` from Task 1.
- Produces: `node_selection.resolve_nodes(namespace: Optional[str], rules: SelectionRules) -> List[str]` returning deduplicated full paths in stable order. Also `tests/conftest.py`'s `fake_maya` fixture — a factory taking `scene`, `sets`, `children`, `types`, `playback`, `undo_enabled`, installing the double onto named modules and returning it.

- [ ] **Step 1: Write the shared test double**

Create `tests/conftest.py`. Named `fake_maya`, *not* `fake_cmds` — `tests/test_export_maya_to_usd.py` defines its own `fake_cmds` fixture, and a same-named conftest fixture would be shadowed confusingly.

```python
"""A recording `maya.cmds` double for the selection/baking/export tests.

Maya is not importable here. `tests/test_export_maya_to_usd.py` has its own
older, narrower fake; this one models the scene as a node graph so that
descendant walks and full-path ancestry can be exercised for real.
"""

import pytest


class FakeMaya:
    """Models a Maya scene as full-path strings.

    `scene` is the full-path node list. `children` maps a full path to its
    immediate children; descendants are walked transitively from it. `sets`
    maps an objectSet name to its members. `types` maps a full path to its
    node type.
    """

    def __init__(self, scene=(), sets=None, children=None, types=None,
                 playback=(1.0, 24.0), undo_enabled=True):
        self.scene = list(scene)
        self.sets_map = dict(sets or {})
        self.children = dict(children or {})
        self.types = dict(types or {})
        self._playback = playback
        self._undo_enabled = undo_enabled
        # recorded calls
        self.warnings = []
        self.bake_calls = []
        self.file_calls = []
        self.selected = None
        self.undo_calls = []

    # --- recorders ---

    def warning(self, message):
        self.warnings.append(message)

    def select(self, nodes, **kwargs):
        self.selected = list(nodes)

    def file(self, path, **kwargs):
        self.file_calls.append({"path": path, **kwargs})
        # Order matters: a later assertion checks bake happened first.
        self.undo_calls.append(("export", path))

    def bakeResults(self, nodes, **kwargs):
        self.bake_calls.append({"nodes": list(nodes), **kwargs})
        self.undo_calls.append(("bake", tuple(nodes)))

    def undoInfo(self, **kwargs):
        if kwargs.get("query"):
            return self._undo_enabled
        if kwargs.get("openChunk"):
            self.undo_calls.append(("openChunk", None))
        if kwargs.get("closeChunk"):
            self.undo_calls.append(("closeChunk", None))

    def undo(self):
        self.undo_calls.append(("undo", None))

    # --- scene queries ---

    def pluginInfo(self, *args, **kwargs):
        return True

    def loadPlugin(self, *args, **kwargs):
        pass

    def objExists(self, name):
        """Match object sets, full paths, and unique short names.

        Real Maya resolves `Kena_01:rig_grp` to a node whose full path is
        `|Kena_01:root|Kena_01:rig_grp`, and selection rules are written as
        short names, so the double has to do the same.
        """
        if name in self.sets_map:
            return True
        return any(n == name or self._leaf(n) == name for n in self.scene)

    def sets(self, name, **kwargs):
        return list(self.sets_map.get(name, []))

    def playbackOptions(self, **kwargs):
        if kwargs.get("minTime"):
            return self._playback[0]
        if kwargs.get("maxTime"):
            return self._playback[1]
        raise AssertionError(f"unexpected playbackOptions kwargs: {kwargs}")

    def referenceQuery(self, node, **kwargs):
        raise RuntimeError("not a referenced node")

    def ls(self, *args, **kwargs):
        """Resolve names to full paths, optionally filtered by type."""
        if not args:
            names = list(self.scene)
        else:
            first = args[0]
            names = list(first) if isinstance(first, (list, tuple)) else [first]
            names = self._expand(names)
        wanted = kwargs.get("type")
        if wanted:
            wanted = [wanted] if isinstance(wanted, str) else list(wanted)
            names = [n for n in names if self.types.get(n) in wanted]
        return names

    def _expand(self, names):
        out = []
        for name in names:
            if name.endswith("*"):
                stem = name[:-1]
                out.extend(n for n in self.scene if self._leaf(n).startswith(stem)
                           or n.startswith(stem))
            elif name in self.scene:
                out.append(name)
            else:
                # a short name resolves to any node whose leaf matches
                out.extend(n for n in self.scene if self._leaf(n) == name)
        return out

    @staticmethod
    def _leaf(full_path):
        return full_path.rsplit("|", 1)[-1]

    def listRelatives(self, node, **kwargs):
        if kwargs.get("allParents"):
            return []
        if not kwargs.get("allDescendents"):
            return []
        out = []
        stack = list(self.children.get(node, []))
        while stack:
            child = stack.pop(0)
            out.append(child)
            stack.extend(self.children.get(child, []))
        return out


@pytest.fixture
def fake_maya(monkeypatch):
    """Install a FakeMaya as `cmds` on the given modules."""
    def _install(modules, **kwargs):
        fake = FakeMaya(**kwargs)
        for module in modules:
            monkeypatch.setattr(module, "cmds", fake)
        return fake
    return _install
```

- [ ] **Step 2: Write the failing selection tests**

Create `tests/test_node_selection.py`:

```python
"""Selection rule resolution.

The scene in `character_scene()` mirrors a rigged character: a tagged joint
set, a geo group, and a rig group that must never reach the USD file.
"""

import pytest

from src.usd_pipeline import node_selection
from src.usd_pipeline.config import ConfigError, SelectionRules


def character_scene():
    """Full paths, child map, sets and types for a Kena_01-style rig."""
    scene = [
        "|Kena_01:root", "|Kena_01:root|Kena_01:geo_grp",
        "|Kena_01:root|Kena_01:geo_grp|Kena_01:body_geo",
        "|Kena_01:root|Kena_01:rig_grp",
        "|Kena_01:root|Kena_01:rig_grp|Kena_01:ik_ctrl",
        "|Kena_01:root|Kena_01:rig_grp|Kena_01:helper_jnt",
        "|Kena_01:root|Kena_01:skel_grp",
        "|Kena_01:root|Kena_01:skel_grp|Kena_01:hip_jnt",
        "|Kena_01:root|Kena_01:skel_grp|Kena_01:hip_jnt|Kena_01:knee_jnt",
    ]
    children = {
        "|Kena_01:root": ["|Kena_01:root|Kena_01:geo_grp",
                          "|Kena_01:root|Kena_01:rig_grp",
                          "|Kena_01:root|Kena_01:skel_grp"],
        "|Kena_01:root|Kena_01:geo_grp": ["|Kena_01:root|Kena_01:geo_grp|Kena_01:body_geo"],
        "|Kena_01:root|Kena_01:rig_grp": ["|Kena_01:root|Kena_01:rig_grp|Kena_01:ik_ctrl",
                                          "|Kena_01:root|Kena_01:rig_grp|Kena_01:helper_jnt"],
        "|Kena_01:root|Kena_01:skel_grp": ["|Kena_01:root|Kena_01:skel_grp|Kena_01:hip_jnt"],
        "|Kena_01:root|Kena_01:skel_grp|Kena_01:hip_jnt":
            ["|Kena_01:root|Kena_01:skel_grp|Kena_01:hip_jnt|Kena_01:knee_jnt"],
    }
    sets = {"Kena_01:EXPORT_ANIMATION_SET": [
        "|Kena_01:root|Kena_01:skel_grp|Kena_01:hip_jnt",
        "|Kena_01:root|Kena_01:skel_grp|Kena_01:knee_jnt",
    ]}
    types = {
        "|Kena_01:root|Kena_01:geo_grp|Kena_01:body_geo": "mesh",
        "|Kena_01:root|Kena_01:skel_grp|Kena_01:hip_jnt": "joint",
        "|Kena_01:root|Kena_01:skel_grp|Kena_01:hip_jnt|Kena_01:knee_jnt": "joint",
        "|Kena_01:root|Kena_01:rig_grp|Kena_01:helper_jnt": "joint",
        "|Kena_01:root|Kena_01:rig_grp|Kena_01:ik_ctrl": "transform",
    }
    return {"scene": scene, "children": children, "sets": sets, "types": types}


@pytest.fixture
def scene(fake_maya):
    def _install(**overrides):
        data = character_scene()
        data.update(overrides)
        return fake_maya([node_selection], **data)
    return _install


def test_object_set_members_are_gathered(scene):
    scene()
    rules = SelectionRules(object_sets=["EXPORT_ANIMATION_SET"])

    nodes = node_selection.resolve_nodes("Kena_01", rules)

    assert "|Kena_01:root|Kena_01:skel_grp|Kena_01:hip_jnt" in nodes


def test_descendants_of_a_seed_are_gathered(scene):
    """hip_jnt is in the set; knee_jnt is only reachable by recursing."""
    scene()
    rules = SelectionRules(object_sets=["EXPORT_ANIMATION_SET"])

    nodes = node_selection.resolve_nodes("Kena_01", rules)

    assert "|Kena_01:root|Kena_01:skel_grp|Kena_01:hip_jnt|Kena_01:knee_jnt" in nodes


def test_include_group_pulls_in_its_descendants(scene):
    scene()
    rules = SelectionRules(include_groups=["geo_grp"])

    nodes = node_selection.resolve_nodes("Kena_01", rules)

    assert "|Kena_01:root|Kena_01:geo_grp|Kena_01:body_geo" in nodes


def test_seeded_selection_leaves_out_untagged_nodes(scene):
    scene()
    rules = SelectionRules(object_sets=["EXPORT_ANIMATION_SET"])

    nodes = node_selection.resolve_nodes("Kena_01", rules)

    assert "|Kena_01:root|Kena_01:rig_grp|Kena_01:ik_ctrl" not in nodes


def test_exclude_group_drops_the_group_and_its_descendants(scene):
    scene()
    rules = SelectionRules(include_groups=["root"], exclude_groups=["rig_grp"])

    nodes = node_selection.resolve_nodes("Kena_01", rules)

    assert "|Kena_01:root|Kena_01:rig_grp" not in nodes
    assert "|Kena_01:root|Kena_01:rig_grp|Kena_01:helper_jnt" not in nodes
    assert "|Kena_01:root|Kena_01:geo_grp|Kena_01:body_geo" in nodes


def test_exclusion_applies_to_the_whole_namespace_fallback(scene):
    """The `cmds.ls` fallback path honours excludes too."""
    scene()
    rules = SelectionRules(exclude_groups=["rig_grp"])

    nodes = node_selection.resolve_nodes("Kena_01", rules)

    assert "|Kena_01:root|Kena_01:geo_grp" in nodes
    assert "|Kena_01:root|Kena_01:rig_grp|Kena_01:ik_ctrl" not in nodes


def test_no_rules_falls_back_to_the_whole_namespace(scene):
    scene()

    nodes = node_selection.resolve_nodes("Kena_01", SelectionRules())

    assert "|Kena_01:root|Kena_01:rig_grp|Kena_01:ik_ctrl" in nodes


def test_type_filter_is_applied_last(scene):
    scene()
    rules = SelectionRules(include_groups=["root"], types=["joint"])

    nodes = node_selection.resolve_nodes("Kena_01", rules)

    assert "|Kena_01:root|Kena_01:geo_grp|Kena_01:body_geo" not in nodes
    assert "|Kena_01:root|Kena_01:skel_grp|Kena_01:hip_jnt" in nodes


def test_results_are_deduplicated(scene):
    """Overlapping seeds must not select the same node twice."""
    scene()
    rules = SelectionRules(include_groups=["root", "geo_grp"])

    nodes = node_selection.resolve_nodes("Kena_01", rules)

    assert len(nodes) == len(set(nodes))


def test_trailing_colon_on_the_namespace_is_tolerated(scene):
    scene()
    rules = SelectionRules(object_sets=["EXPORT_ANIMATION_SET"])

    with_colon = node_selection.resolve_nodes("Kena_01:", rules)
    without = node_selection.resolve_nodes("Kena_01", rules)

    assert with_colon == without
```

Append the unnamespaced and missing-name cases to the same file:

```python
def unnamespaced_scene():
    """The same rig published as a T-pose file, with no namespace."""
    return {
        "scene": ["|root", "|root|geo_grp", "|root|geo_grp|body_geo",
                  "|root|skel_grp", "|root|skel_grp|hip_jnt"],
        "children": {"|root": ["|root|geo_grp", "|root|skel_grp"],
                     "|root|geo_grp": ["|root|geo_grp|body_geo"],
                     "|root|skel_grp": ["|root|skel_grp|hip_jnt"]},
        "sets": {"EXPORT_ANIMATION_SET": ["|root|skel_grp|hip_jnt"]},
        "types": {"|root|skel_grp|hip_jnt": "joint",
                  "|root|geo_grp|body_geo": "mesh"},
    }


def test_names_resolve_unprefixed_when_there_is_no_namespace(fake_maya):
    fake_maya([node_selection], **unnamespaced_scene())
    rules = SelectionRules(object_sets=["EXPORT_ANIMATION_SET"])

    nodes = node_selection.resolve_nodes(None, rules)

    assert nodes == ["|root|skel_grp|hip_jnt"]


def test_no_namespace_and_no_seed_refuses_rather_than_exporting_the_scene(fake_maya):
    fake_maya([node_selection], **unnamespaced_scene())

    with pytest.raises(ConfigError) as excinfo:
        node_selection.resolve_nodes(None, SelectionRules())

    assert "selection" in str(excinfo.value)


def test_missing_object_set_warns_and_contributes_nothing(scene):
    fake = scene(sets={})
    rules = SelectionRules(object_sets=["EXPORT_ANIMATION_SET"])

    nodes = node_selection.resolve_nodes("Kena_01", rules)

    assert nodes == []
    assert any("EXPORT_ANIMATION_SET" in w for w in fake.warnings)


def test_missing_seeds_do_not_fall_back_to_the_whole_namespace(scene):
    """A stale set name must not silently export the entire rig."""
    fake = scene(sets={})
    rules = SelectionRules(object_sets=["EXPORT_ANIMATION_SET"])

    nodes = node_selection.resolve_nodes("Kena_01", rules)

    assert nodes == []
    assert fake.warnings


def test_set_outside_the_namespace_is_found_with_a_warning(fake_maya):
    """Some rigs keep the tag set at scene root even for referenced characters."""
    data = character_scene()
    data["sets"] = {"EXPORT_ANIMATION_SET": [
        "|Kena_01:root|Kena_01:skel_grp|Kena_01:hip_jnt"]}
    fake = fake_maya([node_selection], **data)
    rules = SelectionRules(object_sets=["EXPORT_ANIMATION_SET"])

    nodes = node_selection.resolve_nodes("Kena_01", rules)

    assert "|Kena_01:root|Kena_01:skel_grp|Kena_01:hip_jnt" in nodes
    assert any("scene root" in w for w in fake.warnings)
```

- [ ] **Step 3: Run the tests to verify they fail**

Run: `uv run python -m pytest tests/test_node_selection.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'src.usd_pipeline.node_selection'`.

- [ ] **Step 4: Write the module**

Create `src/usd_pipeline/node_selection.py`:

```python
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

    nodes = _without_excluded(_dedup(nodes), prefix, rules.exclude_groups)
    if rules.types:
        nodes = cmds.ls(nodes, long=True, type=rules.types) or []
    return nodes
```

- [ ] **Step 5: Run the selection tests**

Run: `uv run python -m pytest tests/test_node_selection.py -v`
Expected: all PASS. If `test_exclusion_applies_to_the_whole_namespace_fallback` fails, the fake's `ls("Kena_01:*")` glob is not matching — fix the *test double*, not the module.

- [ ] **Step 6: Confirm the baseline is untouched**

Run: `uv run python -m pytest -q`
Expected: still exactly the 7 baseline failures.

- [ ] **Step 7: Commit**

```bash
git add src/usd_pipeline/node_selection.py tests/conftest.py tests/test_node_selection.py
git commit -m "feat: resolve export selection from object sets and groups"
```

---

### Task 3: `baking.bake_joints`

**Files:**
- Create: `src/usd_pipeline/baking.py`
- Test: `tests/test_baking.py` (create)

**Interfaces:**
- Consumes: `BakeRules` from Task 1; `fake_maya` fixture from Task 2.
- Produces: `baking.joints_to_bake(nodes: Sequence[str], rules: BakeRules) -> List[str]` and `baking.bake_joints(nodes: Sequence[str], rules: BakeRules, start: float, end: float) -> List[str]`, both returning the joints involved (empty list when none match).

- [ ] **Step 1: Write the failing tests**

Create `tests/test_baking.py`:

```python
"""Joint baking.

mayaUSDExport resolves the skeleton through the skinning graph, so joints
driven by constraints or IK whose drivers sit outside the exported selection
sample wrong. These tests pin the bakeResults call that replaces that.
"""

import pytest

from src.usd_pipeline import baking
from src.usd_pipeline.config import BakeRules


SCENE = {
    "scene": ["|root|hip_jnt", "|root|body_geo", "|root|ik_ctrl"],
    "types": {"|root|hip_jnt": "joint", "|root|body_geo": "mesh",
              "|root|ik_ctrl": "transform"},
}
NODES = ["|root|hip_jnt", "|root|body_geo", "|root|ik_ctrl"]


@pytest.fixture
def maya(fake_maya):
    return lambda: fake_maya([baking], **SCENE)


def test_joints_to_bake_keeps_only_the_configured_types(maya):
    maya()

    assert baking.joints_to_bake(NODES, BakeRules()) == ["|root|hip_jnt"]


def test_joints_to_bake_is_empty_when_nothing_matches(maya):
    maya()

    assert baking.joints_to_bake(["|root|body_geo"], BakeRules()) == []


def test_bake_joints_bakes_only_the_joints(maya):
    fake = maya()

    baked = baking.bake_joints(NODES, BakeRules(), 1.0, 48.0)

    assert baked == ["|root|hip_jnt"]
    assert fake.bake_calls[0]["nodes"] == ["|root|hip_jnt"]


def test_bake_joints_passes_the_frame_range(maya):
    fake = maya()

    baking.bake_joints(NODES, BakeRules(), 5.0, 88.0)

    assert fake.bake_calls[0]["time"] == (5.0, 88.0)


def test_bake_joints_passes_sample_by_and_attributes(maya):
    fake = maya()

    baking.bake_joints(NODES, BakeRules(sample_by=0.5, attributes=["translate"]),
                       1.0, 10.0)

    assert fake.bake_calls[0]["sampleBy"] == 0.5
    assert fake.bake_calls[0]["attribute"] == ["translate"]


def test_bake_joints_disables_implicit_control(maya):
    """Detaching constraint/IK drivers is the whole point of baking here."""
    fake = maya()

    baking.bake_joints(NODES, BakeRules(), 1.0, 10.0)

    assert fake.bake_calls[0]["disableImplicitControl"] is True
    assert fake.bake_calls[0]["simulation"] is True
    assert fake.bake_calls[0]["sparseAnimCurveBake"] is False


def test_bake_joints_does_nothing_when_there_are_no_joints(maya):
    """A Prop with no joints is not an error."""
    fake = maya()

    assert baking.bake_joints(["|root|body_geo"], BakeRules(), 1.0, 10.0) == []
    assert fake.bake_calls == []


def test_bake_joints_respects_a_custom_type_list(maya):
    fake = maya()

    baked = baking.bake_joints(NODES, BakeRules(types=["transform"]), 1.0, 10.0)

    assert baked == ["|root|ik_ctrl"]
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run python -m pytest tests/test_baking.py -v`
Expected: FAIL — no module named `baking`.

- [ ] **Step 3: Write the module**

Create `src/usd_pipeline/baking.py`:

```python
"""Bake joint transforms to animCurves before the USD translator runs.

mayaUSDExport resolves the skeleton through the skinning graph. Joints driven
by constraints or IK whose drivers sit outside the exported selection sample
incorrectly, which is why letting the translator do its own sampling does not
produce the expected animation. Baking with `disableImplicitControl` detaches
those drivers and leaves plain animCurves, so the translator sees literal keys
with nothing left to resolve.

This mutates the scene. Rolling that back is the caller's job — see the bake
context in export_maya_to_usd.
"""

from typing import List, Sequence

try:
    import maya.cmds as cmds
except ImportError:
    cmds = None  # Fallback for testing environments

from .config import BakeRules


def joints_to_bake(nodes: Sequence[str], rules: BakeRules) -> List[str]:
    """The subset of `nodes` matching `rules.types`.

    Separate from `bake_joints` so a caller can ask "is there anything to
    bake?" without mutating the scene to find out.
    """
    if not nodes or not rules.types:
        return []
    return cmds.ls(nodes, long=True, type=rules.types) or []


def bake_joints(
    nodes: Sequence[str], rules: BakeRules, start: float, end: float
) -> List[str]:
    """Bake `rules.attributes` on every matching node over [start, end].

    Returns the nodes baked; an empty list when none match, which is normal
    for an asset with no skeleton.
    """
    joints = joints_to_bake(nodes, rules)
    if not joints:
        return []
    cmds.bakeResults(
        joints,
        simulation=True,
        time=(start, end),
        sampleBy=rules.sample_by,
        attribute=rules.attributes,
        # Replaces constraint/IK drivers with keys; without it the baked values
        # are recomputed on the next evaluation and the bake is pointless.
        disableImplicitControl=True,
        # A dense sample per frame. Curve fitting is what made the translator's
        # own sampling lossy on fast motion.
        sparseAnimCurveBake=False,
        preserveOutsideKeys=False,
    )
    return joints
```

- [ ] **Step 4: Run the baking tests**

Run: `uv run python -m pytest tests/test_baking.py -v`
Expected: all PASS.

- [ ] **Step 5: Confirm the baseline and commit**

Run: `uv run python -m pytest -q` — still exactly the 7 baseline failures.

```bash
git add src/usd_pipeline/baking.py tests/test_baking.py
git commit -m "feat: bake joint transforms to animCurves before USD export"
```

---

### Task 4: rootPrim derivation and classification fallbacks

**Files:**
- Modify: `src/usd_pipeline/export_maya_to_usd.py` (add helpers; do not wire them into `export_asset` yet)
- Test: `tests/test_export_root_prim.py` (create)

**Interfaces:**
- Consumes: `USDExportConfig` from Task 1.
- Produces: `_sanitize_prim_name(name: str) -> str`, `_root_prim(namespace: Optional[str], target_path: str, configured: str) -> str`, and `_classify(namespace: Optional[str], target_path: str, config: USDExportConfig, asset_type: Optional[str]) -> str` — all consumed by Task 5.

- [ ] **Step 1: Write the failing tests**

Create `tests/test_export_root_prim.py`:

```python
"""rootPrim derivation and asset-type classification fallbacks."""

import pytest

from src.usd_pipeline import export_maya_to_usd as exporter
from src.usd_pipeline.config import load_default_config


def test_root_prim_joins_the_configured_prefix_and_the_namespace():
    assert exporter._root_prim("Kena_01", "D:/out/x.usd", "Characters") == \
        "Characters/Kena_01"


def test_root_prim_tolerates_a_trailing_colon():
    assert exporter._root_prim("Kena_01:", "D:/out/x.usd", "Characters") == \
        "Characters/Kena_01"


def test_root_prim_falls_back_to_the_filename_stem_without_a_namespace():
    assert exporter._root_prim(None, "D:/out/Kena_Tpose.usd", "Characters") == \
        "Characters/Kena_Tpose"


def test_root_prim_without_a_prefix_is_just_the_leaf():
    assert exporter._root_prim("Kena_01", "D:/out/x.usd", "") == "Kena_01"


def test_root_prim_strips_stray_slashes_from_the_prefix():
    assert exporter._root_prim("Kena_01", "D:/out/x.usd", "/Characters/") == \
        "Characters/Kena_01"


def test_nested_namespace_colons_are_sanitized():
    """`:` is illegal in a USD identifier."""
    assert exporter._root_prim("shot:Kena_01", "D:/out/x.usd", "Characters") == \
        "Characters/shot_Kena_01"


def test_filename_punctuation_is_sanitized():
    assert exporter._root_prim(None, "D:/out/Kena-Tpose v2.usd", "Characters") == \
        "Characters/Kena_Tpose_v2"


def test_leading_digit_gets_an_underscore():
    """A USD identifier cannot start with a digit."""
    assert exporter._sanitize_prim_name("01_kena") == "_01_kena"


def test_sanitize_never_returns_an_empty_name():
    assert exporter._sanitize_prim_name("!!!") == "___"


def test_classify_prefers_the_explicit_asset_type():
    result = exporter._classify(None, "D:/out/x.usd", load_default_config(),
                                "Character")

    assert result == "Character"


def test_classify_guesses_from_the_target_path_without_a_namespace(fake_maya):
    fake_maya([exporter], scene=[])

    result = exporter._classify(None, "D:/show/assets/characters/Kena_Tpose.usd",
                                load_default_config(), None)

    assert result == "Character"


def test_classify_normalizes_windows_separators_in_the_target_path(fake_maya):
    """`path_contains` uses forward slashes; Maya and os.path hand back both."""
    fake_maya([exporter], scene=[])

    result = exporter._classify(None, r"D:\show\assets\characters\Kena.usd",
                                load_default_config(), None)

    assert result == "Character"


def test_classify_falls_back_to_the_configured_default(fake_maya):
    fake_maya([exporter], scene=[])
    config = load_default_config()

    result = exporter._classify(None, "D:/out/mystery.usd", config, None)

    assert result == config.fallback_asset_type
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run python -m pytest tests/test_export_root_prim.py -v`
Expected: FAIL — `AttributeError: module ... has no attribute '_root_prim'`.

- [ ] **Step 3: Add the imports**

In `src/usd_pipeline/export_maya_to_usd.py`, replace the import block at the top (lines 12-24) with:

```python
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
```

- [ ] **Step 4: Add the three helpers**

Insert after `get_asset_type` (line 56):

```python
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
```

- [ ] **Step 5: Run the tests**

Run: `uv run python -m pytest tests/test_export_root_prim.py -v`
Expected: all PASS.

- [ ] **Step 6: Confirm the baseline and commit**

Run: `uv run python -m pytest -q` — still exactly the 7 baseline failures. The import block change touches every existing exporter test, so verify this carefully before committing.

```bash
git add src/usd_pipeline/export_maya_to_usd.py tests/test_export_root_prim.py
git commit -m "feat: derive rootPrim from the namespace, with classification fallbacks"
```

---

### Task 5: Wire selection, baking, and rootPrim into the export calls

**Files:**
- Modify: `src/usd_pipeline/export_maya_to_usd.py` (replace `_assemblies_for:70-73`; rewrite `export_asset:99-127` and `export_assets:130-178`)
- Test: `tests/test_export_selection_bake.py` (create)

**Interfaces:**
- Consumes: everything from Tasks 1-4.
- Produces: `export_asset(namespace, target_path, pipeline_step="layout", config=None, selection=None, asset_type=None, restore_scene=True)` and `export_assets(namespaces, target_path, pipeline_step="layout", config=None, selection=None, restore_scene=True)`.

- [ ] **Step 1: Write the failing tests**

Create `tests/test_export_selection_bake.py`:

```python
"""End-to-end wiring: selection, baking, undo restore, and rootPrim.

The scene mirrors a rigged character. `undo_calls` on the fake records bake,
export, chunk and undo in order, which is how the bake-before-export and
undo-after-export orderings are asserted.
"""

import pytest
import yaml

from src.usd_pipeline import baking, export_maya_to_usd as exporter, node_selection
from src.usd_pipeline.config import SelectionRules


MODULES = (exporter, node_selection, baking)

SCENE = {
    "scene": [
        "|Kena_01:root", "|Kena_01:root|Kena_01:geo_grp",
        "|Kena_01:root|Kena_01:geo_grp|Kena_01:body_geo",
        "|Kena_01:root|Kena_01:rig_grp",
        "|Kena_01:root|Kena_01:rig_grp|Kena_01:ik_ctrl",
        "|Kena_01:root|Kena_01:skel_grp",
        "|Kena_01:root|Kena_01:skel_grp|Kena_01:hip_jnt",
    ],
    "children": {
        "|Kena_01:root": ["|Kena_01:root|Kena_01:geo_grp",
                          "|Kena_01:root|Kena_01:rig_grp",
                          "|Kena_01:root|Kena_01:skel_grp"],
        "|Kena_01:root|Kena_01:geo_grp":
            ["|Kena_01:root|Kena_01:geo_grp|Kena_01:body_geo"],
        "|Kena_01:root|Kena_01:rig_grp":
            ["|Kena_01:root|Kena_01:rig_grp|Kena_01:ik_ctrl"],
        "|Kena_01:root|Kena_01:skel_grp":
            ["|Kena_01:root|Kena_01:skel_grp|Kena_01:hip_jnt"],
    },
    "sets": {"Kena_01:EXPORT_ANIMATION_SET":
             ["|Kena_01:root|Kena_01:skel_grp|Kena_01:hip_jnt"]},
    "types": {"|Kena_01:root|Kena_01:skel_grp|Kena_01:hip_jnt": "joint",
              "|Kena_01:root|Kena_01:geo_grp|Kena_01:body_geo": "mesh",
              "|Kena_01:root|Kena_01:rig_grp|Kena_01:ik_ctrl": "transform"},
}


def parse_options(options: str) -> dict:
    parsed = {}
    for pair in options.split(";"):
        if not pair:
            continue
        key, _, value = pair.partition("=")
        parsed[key] = value
    return parsed


@pytest.fixture
def maya(fake_maya):
    def _install(**overrides):
        data = dict(SCENE)
        data.update(overrides)
        return fake_maya(MODULES, **data)
    return _install


# --- selection ------------------------------------------------------------

def test_character_export_selects_only_the_tagged_and_included_nodes(maya):
    fake = maya()

    exporter.export_asset("Kena_01", "D:/out/Kena_01.usd",
                          pipeline_step="animation", asset_type="Character")

    assert "|Kena_01:root|Kena_01:skel_grp|Kena_01:hip_jnt" in fake.selected
    assert "|Kena_01:root|Kena_01:geo_grp|Kena_01:body_geo" in fake.selected
    assert "|Kena_01:root|Kena_01:rig_grp|Kena_01:ik_ctrl" not in fake.selected


def test_selection_argument_overrides_the_asset_type_block(maya):
    """Wholesale replacement: rig_grp is no longer excluded."""
    fake = maya()

    exporter.export_asset("Kena_01", "D:/out/Kena_01.usd",
                          pipeline_step="layout", asset_type="Character",
                          selection=SelectionRules(include_groups=["rig_grp"]))

    assert fake.selected == ["|Kena_01:root|Kena_01:rig_grp",
                             "|Kena_01:root|Kena_01:rig_grp|Kena_01:ik_ctrl"]


def test_prop_export_still_takes_the_whole_namespace(maya):
    fake = maya()

    exporter.export_asset("Kena_01", "D:/out/Kena_01.usd",
                          pipeline_step="layout", asset_type="Prop")

    assert "|Kena_01:root|Kena_01:rig_grp|Kena_01:ik_ctrl" in fake.selected


def test_empty_selection_warns_and_skips_the_export(maya):
    fake = maya(sets={})

    exporter.export_asset("Kena_01", "D:/out/Kena_01.usd",
                          pipeline_step="animation", asset_type="Character",
                          selection=SelectionRules(object_sets=["MISSING_SET"]))

    assert fake.file_calls == []
    assert fake.warnings


# --- baking ---------------------------------------------------------------

def test_joints_are_baked_before_the_export(maya):
    fake = maya()

    exporter.export_asset("Kena_01", "D:/out/Kena_01.usd",
                          pipeline_step="animation", asset_type="Character")

    kinds = [kind for kind, _ in fake.undo_calls]
    assert kinds.index("bake") < kinds.index("export")


def test_only_joints_in_the_selection_are_baked(maya):
    fake = maya()

    exporter.export_asset("Kena_01", "D:/out/Kena_01.usd",
                          pipeline_step="animation", asset_type="Character")

    assert fake.bake_calls[0]["nodes"] == \
        ["|Kena_01:root|Kena_01:skel_grp|Kena_01:hip_jnt"]


def test_bake_uses_the_playback_range(maya):
    fake = maya(playback=(5.0, 88.0))

    exporter.export_asset("Kena_01", "D:/out/Kena_01.usd",
                          pipeline_step="animation", asset_type="Character")

    assert fake.bake_calls[0]["time"] == (5.0, 88.0)


def test_static_steps_do_not_bake(maya):
    """No `animation` flag, nothing to bake, and the scene stays untouched."""
    fake = maya()

    exporter.export_asset("Kena_01", "D:/out/Kena_01.usd",
                          pipeline_step="layout", asset_type="Character")

    assert fake.bake_calls == []
    assert ("undo", None) not in fake.undo_calls


# --- scene restore --------------------------------------------------------

def test_the_scene_is_restored_after_the_export(maya):
    fake = maya()

    exporter.export_asset("Kena_01", "D:/out/Kena_01.usd",
                          pipeline_step="animation", asset_type="Character")

    kinds = [kind for kind, _ in fake.undo_calls]
    assert kinds == ["openChunk", "bake", "export", "closeChunk", "undo"]


def test_restore_scene_false_leaves_the_bake_in_place(maya):
    fake = maya()

    exporter.export_asset("Kena_01", "D:/out/Kena_01.usd",
                          pipeline_step="animation", asset_type="Character",
                          restore_scene=False)

    assert fake.bake_calls
    assert ("undo", None) not in fake.undo_calls


def test_restore_without_an_undo_queue_raises_before_baking(maya):
    """Discovering this after baking would mean the rig is already gone."""
    fake = maya(undo_enabled=False)

    with pytest.raises(RuntimeError) as excinfo:
        exporter.export_asset("Kena_01", "D:/out/Kena_01.usd",
                              pipeline_step="animation", asset_type="Character")

    assert "restore_scene" in str(excinfo.value)
    assert fake.bake_calls == []
    assert fake.file_calls == []


def test_undo_queue_is_not_required_when_not_restoring(maya):
    fake = maya(undo_enabled=False)

    exporter.export_asset("Kena_01", "D:/out/Kena_01.usd",
                          pipeline_step="animation", asset_type="Character",
                          restore_scene=False)

    assert fake.file_calls


def test_the_scene_is_restored_even_when_the_export_raises(maya):
    fake = maya()

    def boom(path, **kwargs):
        raise RuntimeError("translator exploded")

    fake.file = boom

    with pytest.raises(RuntimeError):
        exporter.export_asset("Kena_01", "D:/out/Kena_01.usd",
                              pipeline_step="animation", asset_type="Character")

    assert ("undo", None) in fake.undo_calls


# --- rootPrim -------------------------------------------------------------

def test_root_prim_is_the_namespace_under_the_configured_prefix(maya):
    fake = maya()

    exporter.export_asset("Kena_01", "D:/out/Kena_01.usd",
                          pipeline_step="animation", asset_type="Character")

    assert parse_options(fake.file_calls[0]["options"])["rootPrim"] == \
        "Characters/Kena_01"


def test_unnamespaced_export_uses_the_filename_and_needs_no_namespace(maya):
    """A T-pose asset in its own file, gathered by unprefixed rule names."""
    fake = maya(
        scene=["|root", "|root|geo_grp", "|root|geo_grp|body_geo",
               "|root|skel_grp", "|root|skel_grp|hip_jnt"],
        children={"|root": ["|root|geo_grp", "|root|skel_grp"],
                  "|root|geo_grp": ["|root|geo_grp|body_geo"],
                  "|root|skel_grp": ["|root|skel_grp|hip_jnt"]},
        sets={"EXPORT_ANIMATION_SET": ["|root|skel_grp|hip_jnt"]},
        types={"|root|skel_grp|hip_jnt": "joint",
               "|root|geo_grp|body_geo": "mesh"},
    )

    exporter.export_asset(None, "D:/out/Kena_Tpose.usd",
                          pipeline_step="layout", asset_type="Character")

    assert parse_options(fake.file_calls[0]["options"])["rootPrim"] == \
        "Characters/Kena_Tpose"
    assert "|root|skel_grp|hip_jnt" in fake.selected


# --- batch ----------------------------------------------------------------

def test_batch_export_keeps_root_prim_from_the_config(maya):
    """Many namespaces in one file: none of them can be its root.

    The fake's nodes are neither referenced nor grouped, so with no
    asset_type= this classifies as the Prop fallback and rootPrim stays
    whatever the config resolved. The invariant asserted is only that no
    namespace was appended.
    """
    fake = maya()

    exporter.export_assets(["Kena_01"], "D:/out/layout.usd",
                           pipeline_step="layout")

    root = parse_options(fake.file_calls[0]["options"])["rootPrim"]
    assert "Kena_01" not in root
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run python -m pytest tests/test_export_selection_bake.py -v`
Expected: FAIL — `export_asset() got an unexpected keyword argument 'asset_type'`.

- [ ] **Step 3: Replace `_assemblies_for` with the selection-driven gather**

Delete `_assemblies_for` (lines 70-73 — including the dead `rig_grp` filter, whose intent now lives in `exclude_groups`). It was the only user of `Tuple`, so drop `Tuple` from the `typing` import added in Task 4. Put in its place:

```python
def _rules_for(
    config: USDExportConfig, asset_type: str, selection: Optional[SelectionRules]
) -> SelectionRules:
    """The call's rules, or the asset type's.

    An explicit `selection` replaces the config block wholesale rather than
    merging field by field: a per-field merge makes "exclude nothing"
    impossible to say against a config that excludes something.
    """
    if selection is not None:
        return selection
    return config.asset_types[asset_type].selection
```

- [ ] **Step 4: Add the bake context manager**

Insert after `_apply_playback_range`:

```python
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
```

- [ ] **Step 5: Rewrite `export_asset`**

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
    """Export one asset from Maya to its own USD file.

    `config` accepts a loaded USDExportConfig, a path to a YAML config, or None
    to use the config shipped with the package.

    `namespace` may be None for an asset that has none — a T-pose published on
    its own — in which case the asset type's selection rules are looked up
    unprefixed and the output filename names the root prim.

    `selection` replaces the asset type's rules for this call. `asset_type`
    skips classification. `restore_scene=False` leaves baked joints in the
    scene, which is faster and only appropriate in batch.

    The file is overwritten. Place the result in a shot layer by referencing it.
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
        return

    flags = config.flags_for(asset_type, pipeline_step)
    _apply_playback_range(flags)
    flags["rootPrim"] = _root_prim(namespace, target_path, flags.get("rootPrim", ""))

    with _baked(nodes, config.asset_types[asset_type].bake, flags, restore_scene):
        cmds.select(nodes, replace=True)
        _export_selection(target_path, flags)

    print(f"Exported {asset_type} '{namespace or Path(target_path).stem}' "
          f"({len(nodes)} node(s)) to {target_path}")
```

- [ ] **Step 6: Rewrite `export_assets`**

Keep the existing mixed-type warning and its wording verbatim; only the gather, bake and new parameters change. `rootPrim` is left as the config resolved it.

```python
def export_assets(
    namespaces: Iterable[str],
    target_path: str,
    pipeline_step: str = "layout",
    config: Union[USDExportConfig, str, None] = None,
    selection: Optional[SelectionRules] = None,
    restore_scene: bool = True,
) -> None:
    """Export several namespaced assets into a single USD file in one pass.

    One file means one option set, so asset-type overrides can only apply when
    every namespace classifies the same way. When the selection is mixed, the
    asset-type layer is dropped — defaults plus the pipeline step only — and a
    warning names the types involved, because silently exporting a Character
    with a Prop's flags would drop its skeleton.

    `rootPrim` stays as configured here: many namespaces share one file, so no
    single namespace can be its root.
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
    _apply_playback_range(flags)

    with _baked(all_nodes, bake_rules, flags, restore_scene):
        cmds.select(all_nodes, replace=True)
        _export_selection(target_path, flags)

    print(f"Exported {len(all_nodes)} node(s) [{', '.join(unique_types)}] to {target_path}")
```

The last `bake_rules` wins on a mixed batch — same compromise the flags already make, and the mixed-type warning already tells the operator to split the export.

- [ ] **Step 7: Run the new tests**

Run: `uv run python -m pytest tests/test_export_selection_bake.py -v`
Expected: all PASS.

- [ ] **Step 8: Check the baseline one final time**

Run: `uv run python -m pytest -q`

Expected: exactly the 7 baseline failures from Global Constraints, and nothing else. `export_asset` and `export_assets` changed shape, so scrutinise this run. Two existing tests are the ones to watch:
- `test_export_asset_selects_the_namespaced_nodes` — passes `"hero_01:"`, `Prop` has no seed rules, so it takes the `cmds.ls` fallback. The old fake's `ls` ignores `long=True` and returns short names, which still satisfies the assertion.
- `test_export_asset_warns_and_skips_when_namespace_is_empty` — empty `ls` still warns and returns.

If either now fails, the fix belongs in the source, not the test.

- [ ] **Step 9: Commit**

```bash
git add src/usd_pipeline/export_maya_to_usd.py tests/test_export_selection_bake.py
git commit -m "feat: wire selection rules, joint baking and namespace rootPrim into exports"
```

---

### Task 6: Document the new options

**Files:**
- Modify: `README.md`

**Interfaces:**
- Consumes: the finished API from Task 5.
- Produces: nothing code-facing.

- [ ] **Step 1: Read the README's existing export section**

Run: `grep -n "export_asset\|## " README.md`

Match the surrounding heading depth and prose style; do not restructure the document.

- [ ] **Step 2: Add a section documenting the three features**

Cover, with a YAML snippet and a call example each:
- `selection:` — `object_sets`, `include_groups`, `exclude_groups`, `types`; that seeds gather themselves plus descendants; that naming nothing keeps whole-namespace behavior; and the `selection=` per-call override being wholesale.
- `bake:` — that it triggers off the pipeline step's `animation` flag rather than its own switch, and that `restore_scene=False` is the batch escape hatch.
- `rootPrim` — that the YAML value is now a *parent path* and the namespace or filename supplies the leaf, and that `export_assets` is unaffected.

State plainly that baking mutates the scene and is undone by default.

- [ ] **Step 3: Commit**

```bash
git add README.md
git commit -m "docs: document selection rules, bake behavior and rootPrim derivation"
```

---

## Notes for the executor

- **`node_selection` and `baking` each import `cmds` separately.** A test that
  exercises the export path must patch `cmds` on *every* module it touches —
  that is why the `fake_maya` fixture takes a module list. Patching only
  `exporter` leaves the other two holding `None` and fails with
  `AttributeError: 'NoneType'`.
- **One behavior here exceeds the spec:** `_qualified` falls back to an
  unprefixed name when `Kena_01:EXPORT_ANIMATION_SET` does not exist, warning
  when it does so. The spec assumed the set always lives inside the namespace;
  this was flagged as unverified against the real rigs. If the fallback proves
  unwanted, deleting the middle branch of `_qualified` and its one test removes
  it.
- **`_classify` guessing from `target_path`** means a Prop published to
  `.../characters/crate.usd` classifies as a Character. That was accepted
  deliberately over raising, but it is the most likely source of a surprising
  export; `asset_type=` is the override.
