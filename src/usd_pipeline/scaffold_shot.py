import os
from pxr import Usd, Sdf, UsdGeom

def scaffold_shot(base_dir: str, shot_name: str, asset_name: str) -> None:
    # Create asset directory
    asset_dir = os.path.join(base_dir, "assets", "character")
    os.makedirs(asset_dir, exist_ok=True)
    
    # Create dummy asset
    asset_path = os.path.join(asset_dir, f"{asset_name}.usda")
    asset_stage = Usd.Stage.CreateNew(asset_path)
    UsdGeom.Xform.Define(asset_stage, f"/{asset_name}")
    asset_stage.GetRootLayer().Save()

    # Create sublayers
    layers = ["layout.usda", "animation.usda", "lighting.usda"]
    for layer in layers:
        layer_path = os.path.join(base_dir, layer)
        stage = Usd.Stage.CreateNew(layer_path)
        
        if layer == "layout.usda":
            UsdGeom.Xform.Define(stage, "/Shot")
            UsdGeom.Xform.Define(stage, "/Shot/Characters")
            
            asset_prim = stage.DefinePrim(f"/Shot/Characters/{asset_name}")
            rel_asset_path = f"./assets/character/{asset_name}.usda"
            asset_prim.GetReferences().AddReference(rel_asset_path)
            
        stage.GetRootLayer().Save()

    # Create master shot layer
    shot_path = os.path.join(base_dir, f"{shot_name}.usda")
    shot_stage = Usd.Stage.CreateNew(shot_path)
    root_layer = shot_stage.GetRootLayer()
    
    # Insert from weakest to strongest if using append, or insert at 0 for strongest
    # In Sdf, index 0 is strongest.
    # So we want lighting at 0, animation at 1, layout at 2.
    root_layer.subLayerPaths.append("lighting.usda")
    root_layer.subLayerPaths.append("animation.usda")
    root_layer.subLayerPaths.append("layout.usda")
    
    root_layer.Save()
