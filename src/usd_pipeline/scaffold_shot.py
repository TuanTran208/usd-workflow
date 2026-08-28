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


def create_shot_structure(base_path, shot_name):
    # 1. Define file paths
    root_path = f"{base_path}/{shot_name}_root.usda"
    light_path = f"{base_path}/{shot_name}_lighting.usda"
    anim_path = f"{base_path}/{shot_name}_animation.usda"
    layout_path = f"{base_path}/{shot_name}_layout.usda"

    # 2. Create the raw layer files
    Sdf.Layer.CreateNew(light_path)
    Sdf.Layer.CreateNew(anim_path)
    layout_layer = Sdf.Layer.CreateNew(layout_path)

    # 3. Create the Master Stage and inject the SubLayers
    stage = Usd.Stage.CreateNew(root_path)
    root_layer = stage.GetRootLayer()

    # Insert order matters: Index 0 is the top (Lighting), down to Layout at the bottom
    root_layer.subLayerPaths.insert(0, light_path)
    root_layer.subLayerPaths.insert(1, anim_path)
    root_layer.subLayerPaths.insert(2, layout_path)

    # 4. Set the Edit Target to Layout to load our assets
    stage.SetEditTarget(layout_layer)

    # 5. Build the Stage Hierarchy and add a Payload
    UsdGeom.Xform.Define(stage, "/Shot")
    char_prim = UsdGeom.Xform.Define(stage, "/Shot/Characters/Hero")

    # Add a Payload to the character prim (pointing to a hypothetical asset)
    # Payloads keep the scene lightweight until explicitly loaded
    char_prim.GetPrim().GetPayloads().AddPayload("/path/to/assets/hero_base.usda")

    # Save all layers to disk
    stage.Save()
    print(f"Successfully generated USD structure for {shot_name}")

# Example usage:
create_shot_structure("C:/my_project/shots/010", "shot_010")