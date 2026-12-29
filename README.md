# FastMergeLayers 2.0 beta

The default Maya animation layer merger runs from one Python file. An optional [experimental C++ bake](#experimental-c-bake) is available for Windows Maya 2025. The stable version remains on [main](https://github.com/RedForty/FastMergeLayers/tree/main).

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

## Experimental C++ bake

Clone the complete `develop` branch as `FastMergeLayers` inside your Maya scripts directory. The repository includes source code. Build the plug-in once on Windows x64 with Visual Studio 2022 (Desktop development with C++), CMake 3.21 or newer, and the Maya 2025 developer kit. From the checkout root in PowerShell run

~~~powershell
.\native\build.cmd
& "C:\Program Files\Autodesk\Maya2025\bin\mayapy.exe" tests/run_maya.py --native
~~~

The default SDK root is `C:/Program Files/Autodesk/Maya2025`. If your developer kit is elsewhere, run `.\native\build.cmd "-DMAYA_SDK=D:/path/to/devkit"` with the folder containing `include/maya` and `lib`. The build installs `native/plug-ins/2025/FastMergeNative.mll` inside the checkout. For a workstation without build tools, copy the two Python files and that binary together, preserving their relative paths. Close Maya before replacing a loaded plug-in.

In Maya 2025, select a shelf and run

~~~python
from FastMergeLayers import fastMergeLayers
fastMergeLayers.install_shelf()
~~~

Right-click **Fast Merge** and select **C++ Bake (Experimental)**, or call `fastMergeLayers.run_cpp()`. Left-click continues to run Python. Maya loads the plug-in on first use. Leave it loaded while its commands are in the undo queue.

Use a copy of your scene. Select the layers you want to merge. C++ supports a full bake to BaseAnimation or a selective bake on adjacent layers. The C++ menu uses the verified Python solver for separated layers and destinations that inherit animated weights. It preserves the evaluation mode and timeline layout while suspending drawing. It rejects muted or soloed layers, unsupported graphs, out-of-range weights and detected ambiguous rotations. Use the Python path for ambiguous rotations.

The command checks connections, key times and values against computed samples. The optional test suite also compares Maya's evaluated animation before and after merging, including Undo and Redo. Selective merges perform additional checks as described below. The plug-in is experimental and has only been tested on Windows Maya 2025.

## First run on a rig

Work on a copy. Select BaseAnimation and all detail layers in Maya's Animation Layer Editor. Right-click **Fast Merge** and choose **Merge and validate every frame**. This slower check compares the evaluated channel values before and after merging at each whole frame. It attempts to undo the merge if any difference exceeds 0.0001 in Maya internal units (centimeters, radians, or unitless scale). Check the result on your rig before adopting the beta. Validation covers the affected channels, not downstream constraints or mesh positions.

- **Left-click** runs the optimized merge when eligible. It verifies output connections, key times and key values against the computed samples. This faster check cannot catch an error in the blend math itself.
- **Right-click → Legacy Fast Merge** runs Maya's original layer merge with your merge preferences and source-layer deletion enabled.
- **Right-click → Merge and validate every frame** supports full and selective merges and stops if the optimized path is unavailable.

Select layers directly, or clear layer selection and select animated objects. Layer selection takes priority. Object selection identifies affected layers. Merging a layer includes all its members, even unselected objects. A single selected non-base layer includes the base automatically. When selecting multiple layers, include the base explicitly to flatten the whole stack.

## Selective merging

Select two or more layers in the Animation Layer Editor. Fast Merge uses stack order, regardless of click order. For example, with BaseAnimation and four additive layers numbered bottom to top, selecting Layer4 and Layer3 bakes onto Layer3 and removes Layer4. Layers 1 and 2 and BaseAnimation remain editable. Include BaseAnimation to bake the selection down to the base.

The solver reads the result at the top of the selection and subtracts the lower animation for additive results. If any selected layer overrides, the destination normally becomes an override. It bakes animated weights into the keys and sets destination weight to one, except when unselected children need the existing parent weight. In that case it solves an additive result using the retained weight. The result uses component rotation and additive scale accumulation. Whole-frame poses are the target. Changing underlying animation later can behave differently from the original layered quaternion, scale or weighted override blend.

For separated selections, the solver works backwards through intervening animation, including quaternion rotations and multiplicative scales. It compares evaluated poses at every whole frame for separated selections, inherited weights and override destinations. Choose **Merge and validate every frame** to request that check for any Python merge. A failed comparison triggers Undo. These checks take additional time.

Some selections cannot be represented on the lowest selected layer. For example, a fully opaque unselected override between two selected layers can prevent any change below it from reaching the result. The tool stops or rolls back if it cannot solve the pose. Include the blocking layer or choose a different selection. A removed parent must include its children in the selection. Muted or soloed stacks and unsupported selective graphs stop without switching to Maya's legacy merge.

## Behavior and limits

A full-stack selection merges to the base. It covers the earliest through latest relevant key, rounded outward to whole frames, including weight and rotation-order animation. Playback limits and highlighted time ranges do not trim the bake. It writes one key per integer frame with linear tangents. Original curve nodes, tangents, breakdowns, and subframe interpolation are not preserved. Use Undo to restore the original layers. Keep Undo enabled and invoke the tool as a top-level command.

The fast path handles transform translation, rotation and scale. It supports additive and override layers, animated weights, nested layers, component and layer rotation, pass-through, and additive and multiplicative scale. Ambiguous quaternion poses use a temporary Maya blend node.

For full-stack selections, recognized unsupported inputs such as custom attributes, driven time or nonconstant infinity use Maya's native merge with a warning. The automatic fallback requests one-frame sampling with smart bake off. Native merge behavior, including key extent, follows Maya's implementation. Detected locked layers, protected or shared curves and locked channels can stop the operation. Treat unusual graphs, time warps, proprietary rig nodes, large key extents, and referenced animation data as unqualified. The tool does not save or submit files.

## Python API

~~~python
import fastMergeLayers as fml

fml.run()                         # Current selection
fml.run_legacy()                  # Original Maya merge
fml.run(validate=True)            # Independent scene validation
# Or supply actual layer names from your scene
fml.merge_layers(["BaseAnimation", "Body", "Polish"])
~~~

Each call is a separate operation. Successful Python merges return "selective", "optimized" or "legacy".

## Testing

Run `mayapy tests/run_maya.py` from the repository root. It creates isolated preferences and synthetic scenes. Tests cover full stacks, negative frames, keys beyond playback, unaffected animation, selective merges, separated and nested selections, opaque blockers, locks, failure rollback, Undo, Redo and validation. Tested with Maya 2024, 2025 and 2026 standalone on Windows and with the Maya 2025 desktop application. The beta is intended for evaluation on additional rigs.
