"""Configuration for Maya -> USD exports.

Flags resolve in three layers, weakest to strongest:

    defaults  ->  asset_types[<type>].overrides  ->  pipeline_steps[<step>].overrides

The dataclasses below are the schema: they declare which flags exist and what
they default to. The YAML only needs to spell out what differs.

The flag names are the options understood by Maya's `file -typ "USD Export"`
translator, which are NOT the same as `cmds.mayaUSDExport`'s keyword arguments.
Anything mayaUSDExport-only (selection, append, filterTypes, exportRoots,
usdModelRootOverridePath) has no place here.
"""

import yaml
from dataclasses import dataclass, field, asdict, fields
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional


class ConfigError(ValueError):
    """Raised when an export config is malformed."""


DEFAULT_CONFIG_PATH = Path(__file__).parent / "configs" / "export_config.yaml"

#: Name of the Maya file translator these options belong to.
USD_EXPORT_TRANSLATOR = "USD Export"


# --- flag schema ----------------------------------------------------------

@dataclass
class GeneralSettings:
    excludeExportTypes: List[str] = field(default_factory=list)
    defaultUSDFormat: str = "usda"  # usda | usdc
    # Assets export flat and are placed in the shot hierarchy by reference, so
    # rootPrim stays empty unless a config deliberately nests an asset type.
    rootPrim: str = "Test"
    rootPrimType: str = "xform"
    defaultPrim: str = ""
    worldspace: int = 0


@dataclass
class GeometrySettings:
    exportUVs: int = 1
    exportColorSets: int = 1
    exportComponentTags: int = 1
    exportDisplayColor: int = 0
    defaultMeshScheme: str = "catmullClark"
    filterTypes:str= "nurbsCurve"
    exportSkels: str = field(
        default="none",
        metadata={
            "help": "Defines skeleton export behavior.",
            "choices": ["none", "auto", "explicit"],
        },
    )
    exportSkin: str = field(
        default="none",
        metadata={
            "help": "Defines skin cluster export behavior.",
            "choices": ["none", "auto", "explicit"],
        },
    )
    exportBlendShapes: int = 0
    


@dataclass
class MaterialSettings:
    exportMaterials: int = 1
    shadingMode: str = "useRegistry"
    convertMaterialsTo: List[str] = field(default_factory=lambda: ["UsdPreviewSurface"])
    exportAssignedMaterials: int = 1
    exportRelativeTextures: str = "automatic"
    legacyMaterialScope: int = 0


@dataclass
class AnimationSettings:
    animation: int = 0
    eulerFilter: int = 0
    staticSingleSample: int = 0
    # startTime/endTime are only a fallback: export_asset overwrites them with
    # Maya's playback range when the pipeline step bakes animation.
    startTime: float = 1.0
    endTime: float = 1.0
    frameStride: float = 1.0
    frameSample: float = 0.0


@dataclass
class AdvancedSettings:
    exportStagesAsRefs: int = 1
    exportVisibility: int = 1
    exportInstances: int = 1
    mergeTransformAndShape: int = 1
    includeEmptyTransforms: int = 1
    stripNamespaces: int = 1


SECTIONS = {
    "general": GeneralSettings,
    "geometry": GeometrySettings,
    "materials": MaterialSettings,
    "animation": AnimationSettings,
    "advanced": AdvancedSettings,
}


def _section_flags(section: str) -> set:
    return {f.name for f in fields(SECTIONS[section])}


def _build_flag_index() -> Dict[str, str]:
    """Map every flag to its section, refusing a flag declared in two sections.

    A duplicate would make the flattened merge order ambiguous.
    """
    index: Dict[str, str] = {}
    for section in SECTIONS:
        for flag in _section_flags(section):
            if flag in index:
                raise ConfigError(
                    f"Flag '{flag}' is declared in both '{index[flag]}' and '{section}'"
                )
            index[flag] = section
    return index


_FLAG_TO_SECTION = _build_flag_index()


# --- asset types and pipeline steps ---------------------------------------

@dataclass
class AssetTypeMatch:
    """Substrings identifying an asset type. Matching is case-insensitive."""
    path_contains: List[str] = field(default_factory=list)
    group_contains: List[str] = field(default_factory=list)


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


@dataclass
class AssetTypeConfig:
    match: AssetTypeMatch = field(default_factory=AssetTypeMatch)
    selection: SelectionRules = field(default_factory=SelectionRules)
    bake: BakeRules = field(default_factory=BakeRules)
    overrides: Dict[str, Dict[str, Any]] = field(default_factory=dict)


@dataclass
class PipelineStepConfig:
    """Flag overrides for one pipeline step, plus which asset types it exports.

    `asset_types` is an allowlist: None means the step exports every type. A
    step lists types when another layer owns the rest, e.g. the animation step
    must not re-export the camera or set that the layout layer already owns.
    """
    overrides: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    asset_types: Optional[List[str]] = None


def _default_sections() -> Dict[str, Any]:
    return {name: section_cls() for name, section_cls in SECTIONS.items()}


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


def _validate_overrides(overrides: Any, where: str) -> Dict[str, Dict[str, Any]]:
    """Reject unknown sections and flags so typos fail loudly at load time."""
    if not isinstance(overrides, dict):
        raise ConfigError(f"{where}: expected a mapping of section -> flags")

    for section, flags in overrides.items():
        if section not in SECTIONS:
            raise ConfigError(
                f"{where}: unknown section '{section}'. "
                f"Known sections: {', '.join(SECTIONS)}"
            )
        if not isinstance(flags, dict):
            raise ConfigError(f"{where}.{section}: expected a mapping of flag -> value")
        known = _section_flags(section)
        for flag in flags:
            if flag not in known:
                raise ConfigError(
                    f"{where}.{section}: unknown flag '{flag}'. "
                    f"Known flags: {', '.join(sorted(known))}"
                )
    return overrides


def _step_to_dict(step: PipelineStepConfig) -> Dict[str, Any]:
    """Serialize a step, writing the allowlist only when one is set.

    Omitting it keeps "every type" (None) distinct from an empty allowlist.
    """
    data: Dict[str, Any] = {"overrides": step.overrides}
    if step.asset_types is not None:
        data["asset_types"] = list(step.asset_types)
    return data


def _flatten(overrides: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    flat: Dict[str, Any] = {}
    for flags in overrides.values():
        flat.update(flags)
    return flat


def _serialize_value(value: Any) -> str:
    """Render one value the way the USD Export translator expects it."""
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(_serialize_value(item) for item in value) + "]"
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, float) and value.is_integer():
        # Maya writes whole frame numbers as `startTime=1`, not `startTime=1.0`.
        return str(int(value))
    return str(value)


def to_options_string(flags: Dict[str, Any]) -> str:
    """Serialize resolved flags into the `;key=value` string `file` expects."""
    return "".join(f";{key}={_serialize_value(value)}" for key, value in flags.items())


@dataclass
class USDExportConfig:
    defaults: Dict[str, Any] = field(default_factory=_default_sections)
    asset_types: Dict[str, AssetTypeConfig] = field(default_factory=dict)
    pipeline_steps: Dict[str, PipelineStepConfig] = field(default_factory=dict)
    fallback_asset_type: str = "Prop"

    # --- lookups ---

    def _asset_type(self, name: str) -> AssetTypeConfig:
        try:
            return self.asset_types[name]
        except KeyError:
            known = ", ".join(self.asset_types) or "<none>"
            raise ConfigError(
                f"Unknown asset type '{name}'. Configured asset types: {known}"
            ) from None

    def _pipeline_step(self, name: str) -> PipelineStepConfig:
        try:
            return self.pipeline_steps[name]
        except KeyError:
            known = ", ".join(self.pipeline_steps) or "<none>"
            raise ConfigError(
                f"Unknown pipeline step '{name}'. Configured steps: {known}"
            ) from None

    def step_exports(self, pipeline_step: str, asset_type: str) -> bool:
        """True when `pipeline_step` exports assets of `asset_type`."""
        types = self._pipeline_step(pipeline_step).asset_types
        return types is None or asset_type in types

    # --- resolution ---

    def flags_for(
        self,
        asset_type: Optional[str] = None,
        pipeline_step: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Flatten the three layers into one mayaUSDExport kwargs dict."""
        flags: Dict[str, Any] = {}
        for section in self.defaults.values():
            flags.update(asdict(section))
        if pipeline_step is not None:
            flags.update(_flatten(self._pipeline_step(pipeline_step).overrides))
        if asset_type is not None:
            flags.update(_flatten(self._asset_type(asset_type).overrides))
        return flags

    def options_for(
        self,
        asset_type: Optional[str] = None,
        pipeline_step: Optional[str] = None,
    ) -> str:
        """Resolved flags as the options string for `file -typ "USD Export"`."""
        return to_options_string(self.flags_for(asset_type, pipeline_step))

    def classify(
        self,
        reference_path: Optional[str] = None,
        group_names: Iterable[str] = (),
    ) -> str:
        """Identify an asset type from its reference path or parent groups.

        The reference path is the stronger signal, so it wins over group names.
        Asset types are tried in the order they appear in the config.
        """
        path = (reference_path or "").lower()
        if path:
            for name, cfg in self.asset_types.items():
                if any(token.lower() in path for token in cfg.match.path_contains):
                    return name

        groups = [g.upper() for g in group_names or ()]
        if groups:
            for name, cfg in self.asset_types.items():
                for token in cfg.match.group_contains:
                    if any(token.upper() in group for group in groups):
                        return name

        return self.fallback_asset_type

    # --- serialization ---

    def save_to_yaml(self, filepath: str) -> None:
        data = {
            "fallback_asset_type": self.fallback_asset_type,
            "defaults": {name: asdict(inst) for name, inst in self.defaults.items()},
            "pipeline_steps": {
                name: _step_to_dict(cfg)
                for name, cfg in self.pipeline_steps.items()
            },
            "asset_types": {
                name: {
                    "match": asdict(cfg.match),
                    "selection": asdict(cfg.selection),
                    "bake": asdict(cfg.bake),
                    "overrides": cfg.overrides,
                }
                for name, cfg in self.asset_types.items()
            },
        }
        with open(filepath, "w", encoding="utf-8") as f:
            yaml.dump(data, f, default_flow_style=False, sort_keys=False)

    @classmethod
    def load_from_yaml(cls, filepath: str) -> "USDExportConfig":
        with open(filepath, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        if not isinstance(data, dict):
            raise ConfigError(f"{filepath}: expected a top-level mapping")

        defaults_data = _validate_overrides(data.get("defaults") or {}, "defaults")
        defaults = {
            name: section_cls(**defaults_data.get(name, {}))
            for name, section_cls in SECTIONS.items()
        }

        asset_types = {}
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

        pipeline_steps = {}
        for name, raw in (data.get("pipeline_steps") or {}).items():
            raw = _validate_keys(
                raw or {}, ("overrides", "asset_types"), f"pipeline_steps.{name}"
            )
            allowed_types = raw.get("asset_types")
            if allowed_types is not None:
                if not isinstance(allowed_types, list):
                    raise ConfigError(
                        f"pipeline_steps.{name}.asset_types: expected a list of asset types"
                    )
                # A typo here would silently skip a type's export, so fail on load.
                for type_name in allowed_types:
                    if type_name not in asset_types:
                        raise ConfigError(
                            f"pipeline_steps.{name}.asset_types: unknown asset type "
                            f"'{type_name}'. Configured asset types: "
                            f"{', '.join(asset_types) or '<none>'}"
                        )
            pipeline_steps[name] = PipelineStepConfig(
                overrides=_validate_overrides(
                    raw.get("overrides") or {}, f"pipeline_steps.{name}.overrides"
                ),
                asset_types=None if allowed_types is None else list(allowed_types),
            )

        return cls(
            defaults=defaults,
            asset_types=asset_types,
            pipeline_steps=pipeline_steps,
            fallback_asset_type=data.get("fallback_asset_type", "Prop"),
        )


def load_default_config() -> USDExportConfig:
    """Load the config shipped with the package."""
    return USDExportConfig.load_from_yaml(str(DEFAULT_CONFIG_PATH))


def load_config(filepath: Optional[str] = None) -> USDExportConfig:
    """Load `filepath`, or the shipped default when no path is given."""
    if filepath is None:
        return load_default_config()
    return USDExportConfig.load_from_yaml(filepath)
