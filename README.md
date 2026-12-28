# FastMergeLayers 2.0 beta

A single Python file for merging Maya animation layers. No compiled plug-in or third-party package is required. The stable version remains on [main](https://github.com/RedForty/FastMergeLayers/tree/main).

## Install

1. Save [fastMergeLayers.py](https://raw.githubusercontent.com/RedForty/FastMergeLayers/develop/fastMergeLayers.py) in your Maya scripts folder. Keep the filename. Run the following in a Python tab in Maya to locate your user scripts folder if needed.

   ~~~python
   import maya.cmds as cmds
   print(cmds.internalVar(userScriptDir=True))
   ~~~

2. Restart Maya, select a shelf, then run this once in a Python tab.

   ~~~python
   import fastMergeLayers
   fastMergeLayers.install_shelf()
   ~~~

If you cloned the repository into your scripts folder as `FastMergeLayers`, use `from FastMergeLayers import fastMergeLayers` in place of the standalone import. Reinstall existing shelf buttons after upgrading to the renamed file.

The installer adds a **Fast Merge** button to the current shelf. Running it again replaces that button on the same shelf. For a custom shelf the Python command is simply `fastMergeLayers.run()` after importing the module.

## First run on a rig

Work on a copy. Select BaseAnimation and all detail layers in Maya's Animation Layer Editor. Right-click **Fast Merge** and choose **Merge and validate every frame**. This slower check compares the evaluated channel values before and after merging at each whole frame. It attempts to undo the merge if any difference exceeds 0.0001 in Maya internal units (centimeters, radians, or unitless scale). Check the result on your rig before adopting the beta. Validation covers the affected channels, not downstream constraints or mesh positions.

- **Left-click** runs the optimized merge when eligible. It verifies output connections, key times and key values against the computed samples. This faster check cannot catch an error in the blend math itself.
- **Right-click → Legacy Fast Merge** runs Maya's original layer merge with your merge preferences and source-layer deletion enabled.
- **Right-click → Merge and validate every frame** requires an eligible full stack and stops if the optimized path is unavailable.

Select layers directly, or clear layer selection and select animated objects. Layer selection takes priority. Object selection identifies affected layers. Merging a layer includes all its members, even unselected objects. A single selected non-base layer includes the base automatically. When selecting multiple layers, include the base explicitly to flatten the whole stack.

## Behavior and limits

The optimized path merges the entire stack to the base. It covers the earliest through latest relevant key, rounded outward to whole frames, including weight and rotation-order animation. Playback limits and highlighted time ranges do not trim the bake. It writes one key per integer frame with linear tangents. Original curve nodes, tangents, breakdowns, and subframe interpolation are not preserved. Use Undo to restore the original layers. Keep Undo enabled and invoke the tool as a top-level command.

The fast path handles transform translation, rotation and scale. It supports additive and override layers, animated weights, nested layers, component and layer rotation, pass-through, and additive and multiplicative scale. Ambiguous quaternion poses use a temporary Maya blend node.

Partial stacks and recognized unsupported inputs such as custom attributes, driven time or nonconstant infinity use Maya's native merge with a warning. The automatic fallback requests one-frame sampling with smart bake off. Native merge behavior, including key extent, follows Maya's implementation. Detected locked layers, protected or shared curves and locked channels can stop the operation. Treat unusual graphs, time warps, proprietary rig nodes, large key extents, and referenced animation data as unqualified. The tool does not save or submit files.

## Python API

~~~python
import fastMergeLayers as fml

fml.run()                         # Current selection
fml.run_legacy()                  # Original Maya merge
fml.run(validate=True)            # Independent scene validation
# Or supply actual layer names from your scene
fml.merge_layers(["BaseAnimation", "Body", "Polish"])
~~~

Each call is a separate operation. Successful merges return "optimized" or "legacy".

## Testing

Run `mayapy tests/run_maya.py` from the repository root. It creates isolated preferences and synthetic scenes. Tests cover full stacks, negative frames, keys beyond playback, unaffected animation, native subset selection, locks, failure rollback, Undo, Redo and validation. Tested with Maya 2024, 2025 and 2026 standalone on Windows and with the Maya 2025 desktop application. The beta is intended for evaluation on additional rigs.
