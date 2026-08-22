import os
import tempfile
from pxr import Usd, Sdf
from src.usd_pipeline.scaffold_shot import scaffold_shot

def test_scaffold_shot_creates_structure():
    with tempfile.TemporaryDirectory() as temp_dir:
        scaffold_shot(temp_dir, "shot01", "hero_01")
        
        # Verify files exist
        shot_path = os.path.join(temp_dir, "shot01.usda")
        layout_path = os.path.join(temp_dir, "layout.usda")
        anim_path = os.path.join(temp_dir, "animation.usda")
        lighting_path = os.path.join(temp_dir, "lighting.usda")
        asset_path = os.path.join(temp_dir, "assets", "character", "hero_01.usda")
        
        assert os.path.exists(shot_path)
        assert os.path.exists(asset_path)
        
        # Verify layer composition
        stage = Usd.Stage.Open(shot_path)
        assert stage
        
        # Check sublayers in root layer
        root_layer = stage.GetRootLayer()
        sublayers = root_layer.subLayerPaths
        assert len(sublayers) == 3
        # Should be lighting, animation, layout (strongest to weakest)
        assert "lighting.usda" in sublayers[0]
        assert "animation.usda" in sublayers[1]
        assert "layout.usda" in sublayers[2]

def test_layout_references_asset():
    with tempfile.TemporaryDirectory() as temp_dir:
        scaffold_shot(temp_dir, "shot01", "hero_01")
        
        layout_path = os.path.join(temp_dir, "layout.usda")
        layout_stage = Usd.Stage.Open(layout_path)
        
        # Check if dummy asset is referenced at /Shot/Characters/hero_01
        prim = layout_stage.GetPrimAtPath("/Shot/Characters/hero_01")
        assert prim.IsValid()
        assert prim.HasAuthoredReferences()
