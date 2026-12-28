"""Fast Merge Layers 2.0 beta. Install this file alone in Maya's scripts directory."""

from array import array
from contextlib import ExitStack, contextmanager
from math import ceil, copysign, floor, isfinite, pi, remainder
from uuid import uuid4

from maya import cmds, mel
from maya.api import OpenMaya as om
from maya.api import OpenMayaAnim as oma

__version__ = "2.0.0b1"

ABS_TOL = 1e-4
CONTINUOUS = {"double", "doubleAngle", "doubleLinear", "float"}


def acceptable(a, b, kind):
    if not (isfinite(a) and isfinite(b)):
        return False
    return a == b or (kind in CONTINUOUS and abs(a - b) <= ABS_TOL)


def state():
    return (
        cmds.evaluationManager(q=True, mode=True)[0],
        bool(mel.eval("paneLayout -q -manage $gMainPane")),
        bool(mel.eval("isTimeSliderVisible()")),
    )


@contextmanager
def _drawing_paused():
    if cmds.about(batch=True):
        yield
        return
    mode, pane, slider = state()
    with ExitStack() as restore:
        if mode != "off":
            restore.callback(cmds.evaluationManager, mode=mode)
            cmds.evaluationManager(mode="off")
        if pane:
            restore.callback(mel.eval, "paneLayout -e -manage true $gMainPane")
            mel.eval("paneLayout -e -manage false $gMainPane")
        if slider:
            restore.callback(mel.eval, "setTimeSliderVisible 1")
            mel.eval("setTimeSliderVisible 0")
        restore.callback(cmds.refresh, suspend=False)
        cmds.refresh(suspend=True)
        yield


@contextmanager
def _without_ui_undo():
    enabled = cmds.undoInfo(q=True, state=True)
    if enabled:
        cmds.undoInfo(stateWithoutFlush=False)
    try:
        yield
    finally:
        if enabled:
            cmds.undoInfo(stateWithoutFlush=True)


@contextmanager
def pause():
    # Keep timeline/layout edits out of the animator's undo and redo queues.
    with ExitStack() as stack:
        try:
            with _without_ui_undo():
                stack.enter_context(_drawing_paused())
            yield
        finally:
            with _without_ui_undo():
                stack.close()


def plug(name):
    names = om.MSelectionList()
    names.add(name)
    return names.getPlug(0)


def _static_stack(cache):
    """Avoid per-frame contexts only when the entire stack has static controls."""
    flag = ("static_controls",)
    if flag not in cache:
        cache[flag] = not any(
            cmds.connectionInfo(layer + "." + field, isDestination=True)
            for layer in cmds.ls(type="animLayer")
            for field in ("weight", "mute", "solo", "override", "passthrough")
        )
    return cache[flag]


def scene_weights(node, times, cache):
    """Return weightA, weightB in frame order. Supply a fresh cache per capture."""

    def sample(path):
        source = cmds.connectionInfo(path, sourceFromDestination=True)
        key = source or path
        if key not in cache:
            read = plug(path).asDouble
            if not source or (
                source.endswith((".foregroundWeight", ".backgroundWeight"))
                and cmds.nodeType(source.rsplit(".", 1)[0]) == "animLayer"
                and _static_stack(cache)
            ):
                values = [read()] * len(times)
            else:
                values = [read(om.MDGContext(t)) for t in times]
            if not all(map(isfinite, values)):
                raise ValueError("Nonfinite weights on " + key)
            cache[key] = values
        return cache[key]

    return sample(node + ".weightA"), sample(node + ".weightB")


def _source(path):
    return cmds.connectionInfo(path, sourceFromDestination=True)


def _standard_stack():
    root = cmds.animLayer(q=True, root=True)
    for layer in cmds.ls(type="animLayer"):
        for field in ("mute", "solo", "override", "passthrough"):
            if _source(layer + "." + field):
                return None
        if cmds.getAttr(layer + ".mute") or cmds.getAttr(layer + ".solo"):
            return None
    if _source(root + ".weight") or cmds.getAttr(root + ".weight") != 1:
        return None
    return root


def _pair(layer, root, times, cache):
    key = ("pair", layer)
    if key in cache:
        return cache[key]
    parent = cmds.animLayer(layer, q=True, parent=True)
    if not parent:
        return None
    src = _source(layer + ".weight")
    if src:
        curve, output = src.rsplit(".", 1)
        if (
            output != "output"
            or cmds.nodeType(curve) != "animCurveTU"
            or _source(curve + ".input")
        ):
            return None
        fn = oma.MFnAnimCurve(plug(src).node())
        evaluate = fn.evaluate
        local = [evaluate(t) for t in times]
    else:
        local = [cmds.getAttr(layer + ".weight")] * len(times)
    if not all(0 <= x <= 1 for x in local):
        return None
    foreground = local
    if parent != root:
        inherited = _pair(parent, root, times, cache)
        if inherited is None:
            return None
        foreground = [p * c for p, c in zip(inherited[1], local)]
    if not cmds.getAttr(layer + ".override"):
        background = [1.0] * len(times)
    elif cmds.getAttr(layer + ".passthrough"):
        background = [1.0 - x for x in local]
    else:
        background = [0.0] * len(times)
    cache[key] = (background, foreground)
    return cache[key]


def weights(node, times, cache):
    """Compute effective weights once per layer, delegating unusual inputs to Maya."""
    key = ("standard_stack",)
    if key not in cache:
        cache[key] = _standard_stack()
    root = cache[key]
    if root:
        foreground = _source(node + ".weightB")
        if foreground.endswith(".foregroundWeight"):
            layer = foreground.rsplit(".", 1)[0]
            if (
                cmds.nodeType(layer) == "animLayer"
                and _source(node + ".weightA") == layer + ".backgroundWeight"
            ):
                pair = _pair(layer, root, times, cache)
                if pair is not None:
                    return pair
    return scene_weights(node, times, cache)


def native_blend(node, left, right, orders, wa, wb):
    scratch = cmds.createNode("animBlendNodeAdditiveRotation", skipSelect=True)
    try:
        cmds.setAttr(scratch + ".accumulationMode", 2)
        for field in ("rotationInterpolation", "byLayerAccLegacyMode"):
            cmds.setAttr(scratch + "." + field, cmds.getAttr(node + "." + field))
        set_order = plug(scratch + ".rotateOrder").setInt
        fields = ["input" + side + axis for side in "AB" for axis in "XYZ"]
        fields.extend(("weightA", "weightB"))
        setters = [plug(scratch + "." + f).setDouble for f in fields]
        reads = [plug(scratch + ".output" + axis).asDouble for axis in "XYZ"]
        result = [[], [], []]
        last = None
        for order, row in zip(orders, zip(*left, *right, wa, wb)):
            if last != order:
                set_order(int(order))
                last = order
            for put, value in zip(setters, row):
                put(value)
            for col, read in zip(result, reads):
                col.append(read())
        return result
    finally:
        cmds.delete(scratch)


def power(q, weight):
    if weight == 1:
        return q
    v = q.log()
    return om.MQuaternion(v.x * weight, v.y * weight, v.z * weight, 0).exp()


def rotation_blend(node, left, right, orders, wa, wb):
    if any(
        cmds.getAttr(node + "." + field)
        for field in ("rotationInterpolation", "byLayerAccLegacyMode")
    ):
        return native_blend(node, left, right, orders, wa, wb)
    cols = [[], [], []]
    euler = om.MEulerRotation
    slerp = om.MQuaternion.slerp
    ambiguous = []
    for i, (a, b, order, u, v) in enumerate(
        zip(zip(*left), zip(*right), orders, wa, wb)
    ):
        order = int(order)
        total = u + v
        if total == 0:
            for col in cols:
                col.append(0.0)
            continue
        # Exact turns and near-gimbal inputs can change quaternion signs
        # or the Euler branch chosen by the native node.
        if any(abs(x) > 1e-6 and abs(remainder(x, pi / 2)) < 1e-6 for x in a + b):
            ambiguous.append(i)
            for col in cols:
                col.append(0.0)
            continue
        # Scale both rotations before interpolating their relative contributions.
        qa = power(euler(*a, order).asQuaternion(), total)
        qb = power(euler(*b, order).asQuaternion(), total)
        r = slerp(qa, qb, v / total).asEulerRotation()
        if order:
            r = r.reorder(order)
        # At a half-turn, a wrap boundary, or a singularity, equivalent
        # orientations can give very different Euler keys. Ask Maya to choose.
        dot = qa.x * qb.x + qa.y * qb.y + qa.z * qb.z + qa.w * qb.w
        if abs(dot) < 1e-10 or any(
            abs(abs(x) - pi) < 1e-7 or abs(abs(x) - pi / 2) < 1e-7
            for x in (r.x, r.y, r.z)
        ):
            ambiguous.append(i)
        cols[0].append(r.x)
        cols[1].append(r.y)
        cols[2].append(r.z)
    if ambiguous:

        def subset(values):
            return [values[i] for i in ambiguous]

        resolved = native_blend(
            node,
            [subset(c) for c in left],
            [subset(c) for c in right],
            subset(orders),
            subset(wa),
            subset(wb),
        )
        for col, corrected in zip(cols, resolved):
            for index, value in zip(ambiguous, corrected):
                col[index] = value
    return cols


def _weighted_scale(value, weight):
    # Mirrored scales retain their sign even for fractional weights.
    # At exactly zero weight the factor is positive unity, including 0**0.
    if weight == 0:
        return 1.0
    if weight == 1:
        return value
    if value == 0 and weight < 0:
        raise ValueError("Negative weight on zero scale")
    return copysign(abs(value) ** weight, value)


def scale_blend(node, left, right, wa, wb):
    """Return one scale value per frame in the supplied four columns."""
    if not len(left) == len(right) == len(wa) == len(wb):
        raise ValueError("Mismatched scale sample counts")
    mode = cmds.getAttr(node + ".accumulationMode")
    columns = zip(left, right, wa, wb)
    if mode == 0:
        return [a * x + b * y for a, b, x, y in columns]
    if mode == 1:
        return [_weighted_scale(a, x) * _weighted_scale(b, y) for a, b, x, y in columns]
    raise ValueError("Unsupported scale accumulation mode on " + node)


def capture(attrs, frames):
    # Blend formulas require a fixed mode for the entire range.
    for layer in cmds.ls(type="animLayer"):
        for setting in (
            "rotationAccumulationMode",
            "scaleAccumulationMode",
            "override",
        ):
            if cmds.connectionInfo(layer + "." + setting, isDestination=True):
                raise ValueError("Driven layer mode: " + layer + "." + setting)
    unit = om.MTime.uiUnit()
    times = [om.MTime(f, unit) for f in frames]
    cache = {}
    weight_cache = {}

    def source(path):
        return cmds.connectionInfo(path, sourceFromDestination=True)

    def read(path):
        src = source(path)
        if not src:
            return [plug(path).asDouble()] * len(times)
        if src in cache:
            return cache[src]
        node, field = src.split(".", 1)
        kind = cmds.nodeType(node)
        if kind in ("animCurveTA", "animCurveTL", "animCurveTU"):
            if source(node + ".input"):
                raise ValueError("Driven time " + node)
            curve = oma.MFnAnimCurve(plug(src).node())
            evaluate = curve.evaluate
            result = [evaluate(t) for t in times]
        elif field == "rotateOrder":
            result = read(src)
        elif kind in (
            "animBlendNodeAdditiveDL",
            "animBlendNodeAdditiveRotation",
            "animBlendNodeAdditiveScale",
        ):
            wa, wb = weights(node, times, weight_cache)

            def weighted(x, y):
                return [a * u + b * v for a, b, u, v in zip(x, y, wa, wb)]

            if kind == "animBlendNodeAdditiveDL":
                result = weighted(read(node + ".inputA"), read(node + ".inputB"))
            elif kind == "animBlendNodeAdditiveScale":
                result = scale_blend(
                    node, read(node + ".inputA"), read(node + ".inputB"), wa, wb
                )
            else:
                mode = cmds.getAttr(node + ".accumulationMode")
                left, right = [
                    [read(node + ".input" + side + axis) for axis in "XYZ"]
                    for side in "AB"
                ]
                if mode == 2:
                    cols = rotation_blend(
                        node, left, right, read(node + ".rotateOrder"), wa, wb
                    )
                elif mode == 0:
                    cols = [weighted(x, y) for x, y in zip(left, right)]
                elif mode == 1:
                    orders = read(node + ".rotateOrder")
                    cols = [[], [], []]
                    euler = om.MEulerRotation
                    for a, b, order, u, v in zip(
                        zip(*left), zip(*right), orders, wa, wb
                    ):
                        order = int(order)
                        qa = euler(*a, order).asQuaternion()
                        qb = euler(*b, order).asQuaternion()
                        if u != 1:
                            raise ValueError("Unexpected additive weight")
                        q = power(qb, v) * qa
                        r = q.asEulerRotation()
                        if order:
                            r = r.reorder(order)
                        cols[0].append(r.x)
                        cols[1].append(r.y)
                        cols[2].append(r.z)
                else:
                    raise ValueError("Unsupported rotation mode or weight")
                for axis, col in zip("XYZ", cols):
                    cache[node + ".output" + axis] = col
                return cache[src]
        else:
            raise ValueError("Unsupported input " + src)
        cache[src] = result
        return result

    values = [read(attr) for attr in attrs]
    if not all(all(map(isfinite, col)) for col in values):
        raise ValueError("Nonfinite sample")
    return values


def verify(attrs, frames, columns):
    expected = list(frames)
    for attr, values in zip(attrs, columns):
        selection = om.MSelectionList()
        selection.add(attr)
        source = selection.getPlug(0).sourceWithConversion()
        if source.isNull or not source.node().hasFn(om.MFn.kAnimCurve):
            raise ValueError("Expected direct animation curve: " + attr)
        fn = oma.MFnAnimCurve(source.node())
        if not fn.isTimeInput or source.partialName(useLongNames=True) != "output":
            raise ValueError("Unexpected curve: " + attr)
        if cmds.listConnections(fn.name() + ".input", source=True, destination=False):
            raise ValueError("Driven curve time: " + attr)
        if cmds.keyframe(fn.name(), query=True, timeChange=True) != expected:
            raise ValueError("Wrong key times on " + attr)
        kind = cmds.getAttr(attr, type=True)
        read = fn.value
        for i, reference in enumerate(values):
            actual = read(i)
            if not acceptable(actual, reference, kind):
                raise ValueError(
                    f"{attr} frame {frames[i]}: {actual!r} != {reference!r}"
                )


def _readers(attrs):
    selection = om.MSelectionList()
    for attr in attrs:
        selection.add(attr)
    return [selection.getPlug(i).asDouble for i in range(len(attrs))]


def _capture(attrs, frames):
    readers = _readers(attrs)
    columns = [array("d") for _ in attrs]
    actions = [(col.append, read) for col, read in zip(columns, readers)]
    for frame in frames:
        cmds.currentTime(frame, update=True)
        for append, read in actions:
            append(read())
    if not all(all(map(isfinite, col)) for col in columns):
        raise ValueError("Non-finite source value")
    return columns


def _verify(attrs, frames, columns):
    readers = _readers(attrs)
    kinds = [cmds.getAttr(a, type=True) for a in attrs]
    for i, frame in enumerate(frames):
        cmds.currentTime(frame, update=True)
        for attr, read, col, kind in zip(attrs, readers, columns, kinds):
            value = read()
            if not acceptable(value, col[i], kind):
                raise ValueError(f"{attr} frame {frame}: {value!r} != {col[i]!r}")
    expected = list(frames)
    for attr in attrs:
        if cmds.keyframe(attr, query=True, timeChange=True) != expected:
            raise ValueError("Wrong key times on " + attr)


def _replace(root, sources, attrs, frames, columns, types):
    times = om.MTimeArray([om.MTime(f, om.MTime.uiUnit()) for f in frames])
    cmds.delete(sources)
    if set(cmds.ls(type="animLayer")) != {root}:
        raise RuntimeError("Unexpected layer stack")
    for attr, values, kind in zip(attrs, columns, types):
        source = cmds.connectionInfo(attr, sourceFromDestination=True)
        if source:
            node = source.rsplit(".", 1)[0]
            if (
                cmds.nodeType(node) != kind
                or len(cmds.listConnections(source, s=False, d=True, plugs=True) or [])
                != 1
                or cmds.referenceQuery(node, isNodeReferenced=True)
            ):
                raise RuntimeError("Unexpected input on " + attr)
            cmds.delete(node)
        name = cmds.createNode(kind, skipSelect=True)
        selection = om.MSelectionList()
        selection.add(name)
        curve = oma.MFnAnimCurve(selection.getDependNode(0))
        curve.addKeys(
            times, om.MDoubleArray(values), curve.kTangentLinear, curve.kTangentLinear
        )
        cmds.connectAttr(name + ".output", attr)
    with _without_ui_undo():
        verify(attrs, frames, columns)


class Unsupported(ValueError):
    """A valid selection that needs Maya's native merge."""


def _plan(layers, root):
    sources = [layer for layer in layers if layer != root]
    attrs = sorted(
        {
            a
            for layer in sources
            for a in (cmds.animLayer(layer, q=True, attribute=True) or [])
        }
    )
    if not attrs:
        raise ValueError("No animated layer attributes to merge")
    expected = {
        "translate": "animCurveTL",
        "rotate": "animCurveTA",
        "scale": "animCurveTU",
    }
    types = []
    spans = []
    visited = set()

    def inspect(path, auxiliary=False):
        src = _source(path)
        if not src:
            return
        if src in visited:
            return
        visited.add(src)
        node, field = src.split(".", 1)
        kind = cmds.nodeType(node)
        if kind in ("animCurveTA", "animCurveTL", "animCurveTU"):
            if _source(node + ".input"):
                raise Unsupported("Driven time on " + node)
            if not auxiliary:
                if (
                    cmds.referenceQuery(node, isNodeReferenced=True)
                    or cmds.lockNode(node, q=True, lock=True)[0]
                ):
                    raise ValueError("Protected curve " + node)
                if (
                    len(cmds.listConnections(src, s=False, d=True, plugs=True) or [])
                    != 1
                ):
                    raise ValueError("Shared animation curve " + node)
                if cmds.listConnections(node + ".message", s=False, d=True):
                    raise ValueError("Curve metadata connected to " + node)
                if any(
                    cmds.getAttr(node + "." + f)
                    for f in ("preInfinity", "postInfinity")
                ):
                    raise Unsupported("Nonconstant infinity on " + node)
            fn = oma.MFnAnimCurve(plug(src).node())
            if fn.numKeys:
                spans.extend(
                    fn.input(i).asUnits(om.MTime.uiUnit()) for i in (0, fn.numKeys - 1)
                )
        elif field == "rotateOrder":
            inspect(src, True)
        elif kind in (
            "animBlendNodeAdditiveDL",
            "animBlendNodeAdditiveScale",
            "animBlendNodeAdditiveRotation",
        ):
            if cmds.getAttr(node + ".nodeState") != 0:
                raise Unsupported("Nonstandard node state on " + node)
            rotation = kind == "animBlendNodeAdditiveRotation"
            if rotation:
                inspect(node + ".rotateOrder", True)
            for side in "AB":
                for axis in "XYZ" if rotation else [""]:
                    inspect(node + ".input" + side + axis)
        else:
            raise Unsupported("Unsupported input " + src)

    for layer in layers:
        for field in (
            "rotationAccumulationMode",
            "scaleAccumulationMode",
            "override",
            "passthrough",
            "mute",
            "solo",
        ):
            if _source(layer + "." + field):
                raise Unsupported("Driven layer setting " + layer + "." + field)
        inspect(layer + ".weight", True)
    for attr in attrs:
        obj, field = attr.split(".", 1)
        if cmds.getAttr(attr, lock=True):
            raise ValueError("Locked channel " + attr)
        if (
            field[:-1] not in expected
            or field[-1] not in "XYZ"
            or not cmds.objectType(obj, isAType="transform")
        ):
            raise Unsupported("Non-TRS attribute " + attr)
        types.append(expected[field[:-1]])
        inspect(attr)
    if not spans:
        raise Unsupported("No keyed span")
    return sources, attrs, types, range(floor(min(spans)), ceil(max(spans)) + 1)


def _legacy(layers, delete_baked, dense=False):
    with _transaction():
        return _native_command(layers, delete_baked, dense)


def _native_command(layers, delete_baked, dense):
    # The original Maya command honors the user's merge preferences on RMB.
    if not mel.eval('exists "animLayerMerge"'):
        mel.eval('source "performAnimLayerMerge.mel"')
    options = {"DeleteLayers": int(delete_baked)}
    if dense:
        options.update(SmartBake=0, ByTime=1.0, OversamplingRate=1, Childs=0)
    with ExitStack() as restore:
        for suffix, value in options.items():
            key = "animLayerMerge" + suffix
            flag = "floatValue" if isinstance(value, float) else "intValue"
            if cmds.optionVar(exists=key):
                restore.callback(cmds.optionVar, **{flag: (key, cmds.optionVar(q=key))})
            else:
                restore.callback(cmds.optionVar, remove=key)
            cmds.optionVar(**{flag: (key, value)})
        mel.eval('animLayerMerge {"' + '","'.join(layers) + '"}')
    return "legacy"


@contextmanager
def _transaction():
    """Undo only this operation if it recorded a write before failing."""
    name = "FastMerge_" + uuid4().hex
    cmds.undoInfo(openChunk=True, chunkName=name)
    try:
        try:
            yield
        finally:
            cmds.undoInfo(closeChunk=True)
    except BaseException:
        if cmds.undoInfo(q=True, undoName=True) == name:
            cmds.undo()
        raise


def _commit(root, sources, attrs, types, frames, columns, reference):
    with _transaction():
        _replace(root, sources, attrs, frames, columns, types)
        if reference is not None:
            with _without_ui_undo():
                _verify(attrs, frames, reference)
    return "optimized"


def merge_layers(layers, *, legacy=False, delete_baked=True, validate=False):
    """Merge an explicit list. validate=True also checks evaluated scene values."""
    root = cmds.animLayer(q=True, root=True)
    available = set(cmds.ls(type="animLayer") or [])
    if isinstance(layers, str):
        layers = [layers]
    layers = list(dict.fromkeys(layers or []))
    if not root or not layers or not set(layers) <= available or layers == [root]:
        raise ValueError("Select animation layers or objects with layered animation")
    if len(layers) == 1:
        layers.insert(0, root)
    if not cmds.undoInfo(q=True, state=True):
        raise RuntimeError("Enable Undo before merging animation layers")
    for layer in layers:
        if (
            cmds.getAttr(layer + ".lock")
            or cmds.lockNode(layer, q=True, lock=True)[0]
            or cmds.referenceQuery(layer, isNodeReferenced=True)
        ):
            raise ValueError("Locked or referenced layer " + layer)
    time = cmds.currentTime(q=True)
    selection = om.MGlobal.getActiveSelectionList()
    with pause():
        try:
            if legacy or not delete_baked:
                return _legacy(layers, delete_baked)
            try:
                if set(layers) != available:
                    raise Unsupported("Partial layer selection")
                sources, attrs, types, frames = _plan(layers, root)
                with _without_ui_undo():
                    columns = capture(attrs, frames)
                    if len(columns) != len(attrs) or any(
                        len(c) != len(frames) for c in columns
                    ):
                        raise RuntimeError("Incomplete capture")
                    reference = _capture(attrs, frames) if validate else None
            except Unsupported as exc:
                if validate:
                    raise Unsupported(
                        f"{exc}. Full validation requires an optimized full-stack merge."
                    ) from exc
                cmds.warning(str(exc) + ". Using Maya's native merge.")
                return _legacy(layers, True, dense=True)
            return _commit(root, sources, attrs, types, frames, columns, reference)
        finally:
            with _without_ui_undo():
                if cmds.currentTime(q=True) != time:
                    cmds.currentTime(time)
                om.MGlobal.setActiveSelectionList(selection)


def _selection():
    editor = "AnimLayerTabanimLayerEditor"
    if not cmds.about(batch=True) and cmds.treeView(editor, exists=True):
        layers = cmds.treeView(editor, q=True, selectItem=True)
        if layers:
            return layers
    nodes = cmds.ls(sl=True, objectsOnly=True, long=True)
    return cmds.animLayer(nodes, q=True, affectedLayers=True) if nodes else []


def run(delete_baked=True, *, validate=False):
    return merge_layers(_selection(), delete_baked=delete_baked, validate=validate)


def run_legacy(delete_baked=True):
    return merge_layers(_selection(), legacy=True, delete_baked=delete_baked)


def merge_animLayers(delete_baked=True):
    return run(delete_baked)


def run_cpp():
    """Load the optional C++ adapter only on explicit request."""
    if __package__:
        from . import fastMergeNative
    else:
        import fastMergeNative
    return fastMergeNative.run()


def install_shelf():
    """Install or update the button on the current Maya shelf."""
    top = mel.eval("$tmp=$gShelfTopLevel")
    shelf = cmds.tabLayout(top, q=True, selectTab=True)
    button = shelf + "|FastMergeLayersBeta"
    if cmds.shelfButton(button, exists=True):
        cmds.deleteUI(button)
    prefix = f"import {__name__} as fml; fml."
    button = cmds.shelfButton(
        "FastMergeLayersBeta",
        parent=shelf,
        label="Fast Merge",
        image="commandButton.png",
        imageOverlayLabel="Fast Merge",
        sourceType="python",
        annotation="Merge animation layers. Right-click for legacy and validation.",
        command=prefix + "run()",
    )
    popup = cmds.popupMenu(parent=button, button=3)
    items = [
        ("Legacy Fast Merge", "run_legacy()"),
        ("Merge and validate every frame", "run(validate=True)"),
    ]
    from pathlib import Path

    if (
        cmds.about(version=True) == "2025"
        and Path(__file__).with_name("fastMergeNative.py").is_file()
    ):
        items.append(("C++ Bake (Experimental)", "run_cpp()"))
    for label, command in items:
        cmds.menuItem(
            parent=popup, label=label, sourceType="python", command=prefix + command
        )
    return button
