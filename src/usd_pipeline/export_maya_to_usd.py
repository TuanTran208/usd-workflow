import os
try:
    import maya.cmds as cmds
except ImportError:
    pass # Fallback for testing environments

def get_asset_type(namespace: str, nodes: list) -> str:
    """
    Classify the asset based on reference path or parent group name.
    """
    # 1. Try to check the reference file path for clues
    try:
        ref_node = cmds.referenceQuery(f"{namespace}:*", referenceNode=True)
        if ref_node:
            file_path = cmds.referenceQuery(ref_node, filename=True).lower()
            if "/characters/" in file_path:
                return "Character"
            elif "/environments/" in file_path or "/env/" in file_path:
                return "Environment"
            elif "/props/" in file_path:
                return "Prop"
    except Exception:
        pass # Not referenced or error querying

    # 2. Fallback to checking if it's a child of a specific group
    for node in nodes:
        parents = cmds.listRelatives(node, allParents=True) or []
        for p in parents:
            p_upper = p.upper()
            if "CHR" in p_upper:
                return "Character"
            elif "ENV" in p_upper:
                return "Environment"
            elif "PRP" in p_upper:
                return "Prop"

    return "Prop" # Default fallback

def get_export_flags_for_type(asset_type: str, pipeline_step: str) -> dict:
    """
    Returns specific mayaUsdExport kwargs based on asset type and pipeline step.
    """
    flags = {
        "selection": 1,
        "append": 1,
        "filterTypes": ["nurbsCurve"] 
    }
    
    if asset_type == "Character":
        flags["exportSkels"] = "auto"
        flags["exportSkin"] = "auto"
        flags["exportBlendShapes"] = 1
    elif asset_type == "Prop":
        flags["exportSkels"] = "auto"
        flags["exportSkin"] = "auto"
    elif asset_type == "Environment":
        flags["exportInstances"] = 1
        flags["exportSkels"] = "none"
        
    return flags

def export_asset(namespace: str, target_layer_path: str, pipeline_step: str = "layout"):
    """
    Exports a namespaced asset from Maya into a specific USD layer.
    """
    if not cmds.pluginInfo("mayaUsdPlugin", query=True, loaded=True):
        cmds.loadPlugin("mayaUsdPlugin")
        
    ns = namespace.rstrip(":")
    
    nodes = cmds.ls(f"{ns}:*", assemblies=True)
    if not nodes:
        cmds.warning(f"No objects found for namespace '{ns}'")
        return
        
    cmds.select(nodes, replace=True)
    
    asset_type = get_asset_type(ns, nodes)
    root_prim_path = f"/Shot/{asset_type}s/{ns}"
    
    kwargs = get_export_flags_for_type(asset_type, pipeline_step)
    kwargs["file"] = target_layer_path
    kwargs["exportRoots"] = ",".join(nodes)
    kwargs["usdModelRootOverridePath"] = root_prim_path
    
    # NEW LOGIC: Add frame range if exporting animation
    if pipeline_step == "animation":
        # Get the current playback range in Maya
        start_frame = cmds.playbackOptions(query=True, minTime=True)
        end_frame = cmds.playbackOptions(query=True, maxTime=True)
        kwargs["startTime"] = start_frame
        kwargs["endTime"] = end_frame
        print(f"Baking animation from frame {start_frame} to {end_frame}")
    
    # Execute export
    cmds.mayaUsdExport(**kwargs)
    print(f"Exported {asset_type} '{ns}' to {target_layer_path} at {root_prim_path}")
