# Asset Type Export Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Upgrade the `export_maya_to_usd.py` tool to intelligently classify and export Characters, Props, and Environments, using specific `mayaUsdExport` flags tailored to each asset type's data.

**Architecture:** 
- Introduce a classification function to determine the asset type by checking the Maya reference file path or seeing if the asset is grouped under `CHR`, `PRP`, or `ENV`.
- Define a factory pattern mapping asset types to their specific `mayaUsdExport` arguments.
- Filter out rig controllers (NURBS curves) automatically so they don't bloat the USD.

## Task 1: Asset Classification & Filtering Setup

**Files:**
- Modify: `src/usd_pipeline/export_maya_to_usd.py`

**Interfaces:**
- Produces: `get_asset_type(namespace: str, nodes: list) -> str`
- Produces: `get_export_flags_for_type(asset_type: str, pipeline_step: str) -> dict`

- [ ] **Step 1: Implement Classification Logic**

```python
# src/usd_pipeline/export_maya_to_usd.py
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
```

- [ ] **Step 2: Implement Export Flag Logic**

```python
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
```

- [ ] **Step 3: Commit**

```bash
git add src/usd_pipeline/export_maya_to_usd.py
git commit -m "feat: add asset classification via reference/groups and type-specific export flags"
```

## Task 2: Integrate Classification into Export Function

**Files:**
- Modify: `src/usd_pipeline/export_maya_to_usd.py`

**Interfaces:**
- Modifies `export_asset` to utilize the new helper functions.

- [ ] **Step 1: Update `export_asset`**

```python
def export_asset(namespace: str, target_layer_path: str, pipeline_step: str = "layout"):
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
    
    cmds.mayaUsdExport(**kwargs)
    print(f"Exported {asset_type} '{ns}' to {target_layer_path} at {root_prim_path}")
```

- [ ] **Step 2: Commit**

```bash
git add src/usd_pipeline/export_maya_to_usd.py
git commit -m "feat: integrate robust asset type logic into main export function"
```
