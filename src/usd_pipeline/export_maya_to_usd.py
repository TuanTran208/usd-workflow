import os
try:
    import maya.cmds as cmds
except ImportError:
    pass # Fallback for testing environments

def export_asset(namespace: str, target_layer_path: str):
    """
    Exports a namespaced asset from Maya into a specific USD layer.
    """
    if not cmds.pluginInfo("mayaUsdPlugin", query=True, loaded=True):
        cmds.loadPlugin("mayaUsdPlugin")
        
    # Remove trailing colon if user provided one
    ns = namespace.rstrip(":")
    
    # Find all root nodes belonging to this namespace
    nodes = cmds.ls(f"{ns}:*", assemblies=True)
    if not nodes:
        cmds.warning(f"No objects found for namespace '{ns}'")
        return
        
    # Select nodes for export
    cmds.select(nodes, replace=True)
    
    # Establish the Sdf path where this asset lives in the pipeline
    # E.g., /Shot/Characters/hero_01
    root_prim_path = f"/Shot/Characters/{ns}"
    
    # mayaUsdExport command arguments
    # - append allows us to write over an existing file (like the generated anim.usda)
    # - exportRoots dictates which Maya nodes go to which Sdf paths
    export_args = [
        f"file={target_layer_path}",
        "append=1",
        "selection=1",
        f"exportRoots={','.join(nodes)}",
        f"usdModelRootOverridePath={root_prim_path}"
    ]
    
    # Execute export
    # converting args list to kwargs dict for cmds.mayaUsdExport
    kwargs = {}
    for arg in export_args:
        key, val = arg.split('=', 1)
        kwargs[key] = int(val) if val.isdigit() else val
        
    cmds.mayaUsdExport(**kwargs)
    print(f"Exported {ns} to {target_layer_path} at {root_prim_path}")
