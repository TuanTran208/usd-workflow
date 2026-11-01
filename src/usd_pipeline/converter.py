import requests

# The FastAPI endpoint URL from your Swagger UI
url = "http://localhost:8011/convert/asset/process"

# The paths defined in your local script

input_path = r"E:\Manju\Manju\export\Characters\Baron\SK_Baron.fbx"
output_path = r"E:\Manju\Manju\export\Characters\Baron\SK_Baron.usd"

# Alternative FBX path you provided:
# input_path = "E:/MyProject/USD_Pipeline/usd_files/Assets/Animation/SK_Baron.fbx"
# output_path = "E:/MyProject/USD_Pipeline/usd_files/Assets/Animation/SK_Baron.usda"

# Mapping the AssetConverterContext variables to the JSON request body
payload = {
    "import_path": input_path,
    "output_path": output_path,
    "converter_settings": {
        "ignore_materials": False,          # Don't import/export materials
        "ignore_animations": False,         # Don't import/export animations
        "ignore_camera": False,             # Don't import/export cameras
        "ignore_light": False,              # Don't import/export lights
        "single_mesh": False,               # Export instanced props as single USD for reference
        "export_preview_surface": False,    # Imports material as UsdPreviewSurface instead of MDL
        "embed_mdl_in_usd": True,           # Deprecated, but set to True in context
        "create_world_as_default_root_prim": True, # Creates /World as the root prim
        "embed_textures": True,             # Embedding textures into output
        "convert_fbx_to_y_up": False,       # Always use Y-up for fbx import
        "convert_fbx_to_z_up": False,       # Always use Z-up for fbx import
        "keep_all_materials": False,        # Remove non-referenced materials
        "merge_all_meshes": False,          # Merges all meshes to single one if possible
        "ignore_pivots": False,             # Don't export pivots
        "disabling_instancing": False,      # Don't export instancing assets with instanceable flag
        "export_hidden_props": False,       # Only visible props exported
        "baking_scales": False,             # Bake scales into meshes (FBX only)
        "ignore_flip_rotations": False,     # Don't ignore animation's flip rotation value
        "ignore_unbound_bones": False,      # Don't ignore unbound bones (FBX only)
        "bake_mdl_material": False,         # Bake mdl material when export
        "export_separate_gltf": False,      # Export gltf with separate bin file
        "export_mdl_gltf_extension": False  # Export materials as NV_materials_mdl extension
    }
}

try:
    print(f"Sending conversion request for: {input_path}")
    response = requests.post(url, json=payload)
    
    # Check if the request was successful
    response.raise_for_status() 
    
    print("Job submitted successfully!")
    print("Response payload:", response.json())
    
except requests.exceptions.RequestException as e:
    print(f"Failed to call the conversion API: {e}")
    if e.response is not None:
        print("Details:", e.response.text)