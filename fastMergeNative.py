"""Optional C++ whole-stack bake for Windows Maya 2025."""

from contextlib import contextmanager
from pathlib import Path
from maya import cmds
from maya.api import OpenMaya as om

if __package__:
    from . import fastMergeLayers as fml
else:
    import fastMergeLayers as fml

_source = fml._source
_standard_stack = fml._standard_stack
plug = fml.plug
PLUGIN = (
    Path(__file__).resolve().parent
    / "native"
    / "plug-ins"
    / "2025"
    / "FastMergeNative.mll"
)
_active = False


def load():
    if cmds.about(version=True) != "2025" or not PLUGIN.is_file():
        raise RuntimeError(
            "C++ bake requires Windows Maya 2025. Build the plug-in using native/build.cmd."
        )
    if not cmds.pluginInfo(PLUGIN.stem, q=True, loaded=True):
        cmds.loadPlugin(PLUGIN.as_posix(), quiet=True)
    if Path(cmds.pluginInfo(PLUGIN.stem, q=True, path=True)).resolve() != PLUGIN:
        raise RuntimeError("Another FastMergeNative plug-in is loaded.")


def capture(attrs):
    op = cmds.fastMergeSample
    root = _standard_stack()
    if not root:
        raise ValueError(
            "C++ bake requires unmuted, unsoloed layers and a full-weight base."
        )
    cache = {}
    one = op("const", 1.0)
    zero = op("const", 0.0)

    def weights(node):
        layer = _source(node + ".weightB").rsplit(".", 1)[0]
        if _source(node + ".weightA") != layer + ".backgroundWeight":
            raise ValueError(node)
        return pair(layer)

    def pair(layer):
        if layer not in cache:
            parent = cmds.animLayer(layer, q=True, parent=True)
            local = read(layer + ".weight")
            op("weight", local)
            fg = local if parent == root else op("mul", local, pair(parent)[1])
            bg = one
            if cmds.getAttr(layer + ".override"):
                bg = (
                    op("sub", one, local)
                    if cmds.getAttr(layer + ".passthrough")
                    else zero
                )
            cache[layer] = (bg, fg)
        return cache[layer]

    def read(attr):
        src = _source(attr)
        if not src:
            return op("const", plug(attr).asDouble())
        if src in cache:
            return cache[src]
        node, field = src.split(".", 1)
        kind = cmds.nodeType(node)
        if kind in ("animCurveTA", "animCurveTL", "animCurveTU") and not _source(
            node + ".input"
        ):
            result = op("curve", node)
        elif field == "rotateOrder":
            result = read(src)
        elif kind in (
            "animBlendNodeAdditiveDL",
            "animBlendNodeAdditiveScale",
            "animBlendNodeAdditiveRotation",
        ):
            u, v = weights(node)
            if kind == "animBlendNodeAdditiveRotation":
                mode = cmds.getAttr(node + ".accumulationMode")
                a, b = [
                    [read(node + ".input" + side + axis) for axis in "XYZ"]
                    for side in "AB"
                ]
                if mode:
                    first = op("rot", mode, *a, *b, u, v, read(node + ".rotateOrder"))
                    cols = range(first, first + 3)
                else:
                    cols = [op("sum", x, y, u, v) for x, y in zip(a, b)]
                for axis, c in zip("XYZ", cols):
                    cache[node + ".output" + axis] = c
                return cache[src]
            scale = kind.endswith("Scale") and cmds.getAttr(node + ".accumulationMode")
            result = op(
                "scale" if scale else "sum",
                read(node + ".inputA"),
                read(node + ".inputB"),
                u,
                v,
            )
        else:
            raise ValueError(src)
        cache[src] = result
        return result

    return [read(a) for a in attrs]


@contextmanager
def _drawing():
    if cmds.about(batch=True):
        yield
        return
    with fml._without_ui_undo():
        cmds.refresh(suspend=True)
    try:
        yield
    finally:
        with fml._without_ui_undo():
            cmds.refresh(suspend=False)
            cmds.refresh(force=True)


def _write(attrs, types, cols):
    args = [v for triple in zip(attrs, types, cols) for v in triple]
    created = cmds.fastMergeReplace(*args)
    if len(created) != len(attrs):
        raise RuntimeError("Incomplete replacement")
    with fml._without_ui_undo():
        for node, attr, col in zip(created, attrs, cols):
            if _source(attr) != node + ".output" or _source(node + ".input"):
                raise RuntimeError("Unexpected connection on " + attr)
            cmds.fastMergeSample("check", node, col)


def _bake(layers):
    root = cmds.animLayer(q=True, root=True)
    available = set(cmds.ls(type="animLayer") or [])
    if isinstance(layers, str):
        layers = [layers]
    layers = list(dict.fromkeys(layers or []))
    if not root or not layers or layers == [root]:
        raise ValueError("Select the animation layers or objects to bake.")
    if len(layers) == 1:
        layers.insert(0, root)
    if not set(layers) <= available:
        raise ValueError("Unknown animation layer")
    if not cmds.undoInfo(q=True, state=True):
        raise RuntimeError("Enable Undo before baking.")
    for layer in layers:
        if (
            cmds.getAttr(layer + ".lock")
            or cmds.lockNode(layer, q=True, lock=True)[0]
            or cmds.referenceQuery(layer, isNodeReferenced=True)
        ):
            raise ValueError("Protected layer: " + layer)
    if set(layers) != available:
        import sys

        return fml.merge_layers(layers, _native=sys.modules[__name__])
    sources, attrs, types, frames = fml._plan(layers, root)
    if not _standard_stack():
        raise ValueError(
            "C++ bake needs unmuted, unsoloed layers and a full-weight base."
        )
    load()
    selection = om.MGlobal.getActiveSelectionList()
    frame = cmds.currentTime(q=True)
    with _drawing():
        cmds.fastMergeSample("begin", frames.start, len(frames), 4)
        try:
            cols = capture(attrs)
            with fml._transaction():
                cmds.delete(sources)
                if set(cmds.ls(type="animLayer") or []) != {root}:
                    raise RuntimeError("Unexpected layer stack")
                _write(attrs, types, cols)
        finally:
            cmds.fastMergeSample("end")
            with fml._without_ui_undo():
                if cmds.currentTime(q=True) != frame:
                    cmds.currentTime(frame)
                om.MGlobal.setActiveSelectionList(selection)
    print(
        f"C++ Fast Merge baked {len(attrs)} channels from {frames.start} to {frames.stop - 1}."
    )


def merge_layers(layers):
    """Bake a full stack or solve the selected part of the layer graph."""
    global _active
    if _active:
        raise RuntimeError("C++ Fast Merge is already running.")
    _active = True
    try:
        return _bake(layers)
    finally:
        _active = False


def run():
    return merge_layers(fml._selection())
