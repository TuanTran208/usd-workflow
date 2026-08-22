# USD Pipeline Tools Design

## Purpose
To build a foundational proof-of-concept for an end-to-end USD pipeline, demonstrating how to transition from an FBX-based workflow to a USD-based workflow bridging Maya and Game Engines (e.g., Unreal Engine). The initial focus is on supporting concurrent workflows across Layout, Animation, and Lighting departments.

## Architecture

The pipeline consists of two primary Python tools:

### 1. Shot Scaffolding Tool (`scaffold_shot.py`)
A standalone Python script using the `pxr.Usd` API to generate a standard shot directory structure.

**Responsibilities:**
- Create a base shot directory.
- Generate a dummy asset: `assets/character/character.usda` to demonstrate referencing.
- Generate department-specific sublayers: `layout.usda`, `animation.usda`, and `lighting.usda`.
- Generate a master `shot.usda` file that composes the shot using sublayers in the correct order:
  1. `lighting.usda` (strongest)
  2. `animation.usda`
  3. `layout.usda` (weakest)
- Inside `layout.usda`, author references to the dummy assets (e.g., placing the character at `/Shot/Characters/Hero_01`), establishing the baseline scene graph hierarchy for the shot.

### 2. Maya Export Tool (`export_maya_to_usd.py`)
A Python script meant to be executed within Autodesk Maya, utilizing the official `mayaUsd` plugin (specifically `mayaUsdExport`).

**Responsibilities:**
- Export Maya scene data per-asset rather than relying on arbitrary Outliner groups.
- Identify assets via Maya references or namespaces (e.g., `Hero_01:`).
- Map these Maya namespaces to the established USD scene graph paths (e.g., mapping `Hero_01:` to `/Shot/Characters/Hero_01`).
- Export data directly into the appropriate department layer (e.g., Layout exports transforms to `layout.usda`; Animation exports time samples/curves to `animation.usda`).
- Ensure that by mapping namespaces to specific Sdf paths, the exported data perfectly composes as overrides across the pipeline layers.

## Success Criteria
- The scaffolding script successfully produces valid USD files that compose together.
- The Maya export script can write data for a specific asset namespace into a chosen USD layer file, matching the Sdf path established by the scaffolding script.
- The resulting USD scene correctly reflects the layered contributions of layout, animation, and lighting on the exact same asset paths.
