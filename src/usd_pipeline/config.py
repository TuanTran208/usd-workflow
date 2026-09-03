import yaml
from dataclasses import dataclass, field, asdict
from typing import Literal, List


@dataclass
class GeneralSettings:
    selection: int = 1
    append: int = 0
    filterTypes: List[str] = field(default_factory=lambda: ["nurbsCurve"])
    defaultUSDFormat: str = "usda" # defaultUSDFormat=usdc
    rootPrimType="scope"
    defaultPrim="Nukai_HealingCenter_v003:pPlane3"

@dataclass
class GeometrySettings:
    exportUVs: int = 1
    defaultMeshScheme: str = "none"
    exportColorSets = 1
    exportComponentTags = 1
    exportSkels: str = field(
        default="none",
        metadata={
            "help": "Defines skeleton export behavior.",
            "choices": ["none", "auto", "skel"]
        }
    )
    exportSkin: str = field(
        default="none",
        metadata={
            "help": "Defines skeleton export behavior.",
            "choices": ["none", "auto", "skel"]
        }
    )
    exportBlendShapes=0,
    exportDisplayColor=0


@dataclass
class MaterialSettings:
    exportMaterials: int = 1
    shadingMode: str = "useRegistry"
    exportAssignedMaterials = 1
    convertMaterialsTo=["UsdPreviewSurface"]
    exportRelativeTextures="automatic"

@dataclass
class AnimationSettings:
    animation: int = 1
    startTime=1
    endTime=1
    frameStride=1
    frameSample=0.0
    staticSingleSample=0
    eulerFilter: int = 0


@dataclass
class AdvancedSettings:
    exportInstances=1
    mergeTransformAndShape=1
    includeEmptyTransforms=1
    exportVisibility=1
    stripNamespaces=0
    worldspace=0
    exportStagesAsRefs=1
    legacyMaterialScope=0
    includeEmptyTransforms=1
    excludeExportTypes=[]


@dataclass
class USDExportConfig:
    general: GeneralSettings = field(default_factory=GeneralSettings)
    materials: MaterialSettings = field(default_factory=MaterialSettings)
    animation: AnimationSettings = field(default_factory=AnimationSettings)

    def to_maya_flags(self) -> dict:
        """Flattens the configuration for Maya's commands."""
        flags = {}
        flags.update(asdict(self.general))
        flags.update(asdict(self.materials))
        flags.update(asdict(self.animation))
        return flags

    def save_to_yaml(self, filepath: str):
        """Serializes the dataclasses and saves them to a YAML file."""
        with open(filepath, 'w') as f:
            # asdict() turns the nested dataclasses into a nested dictionary
            # default_flow_style=False ensures a clean, vertical YAML layout
            yaml.dump(asdict(self), f, default_flow_style=False, sort_keys=False)

    @classmethod
    def load_from_yaml(cls, filepath: str) -> 'USDExportConfig':
        """Loads a YAML file and reconstructs the configuration object."""
        with open(filepath, 'r') as f:
            data = yaml.safe_load(f) or {}

        # Reconstruct each sub-dataclass.
        # Using .get(key, {}) combined with ** unpacking means if a section
        # is missing from the YAML, it safely uses the dataclass defaults.
        general = GeneralSettings(**data.get('general', {}))
        materials = MaterialSettings(**data.get('materials', {}))
        animation = AnimationSettings(**data.get('animation', {}))

        return cls(general=general, materials=materials, animation=animation)
