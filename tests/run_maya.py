"""Run from the repository root with mayapy tests/run_maya.py.

Only disposable standalone sessions are supported. Each case creates a new
scene in memory. No input scenes, installed scripts or third-party packages
are required.
"""

import math
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

FRAMES = range(-10, 21)
TOLERANCE = 1e-4


def fixture(override, nested, passthrough):
    cmds.file(new=True, force=True)
    cmds.currentUnit(time="film", angle="deg", linear="cm")
    cmds.playbackOptions(minTime=0, maxTime=8, animationStartTime=0, animationEndTime=8)
    cmds.currentTime(3)
    controls = []
    plugs = []
    for order in range(6):
        node = cmds.createNode("transform", name=f"control{order}")
        controls.append(node)
        cmds.setAttr(node + ".rotateOrder", order)
        for channel in ("translate", "rotate", "scale"):
            for axis in "XYZ":
                plugs.append(f"{node}.{channel}{axis}")

    # Independent sparse inputs span negative frames and exceed both playback
    # bounds. Layer-only keys extend past the keys on the base.
    for index, plug in enumerate(plugs):
        amplitude = 2.0 if ".translate" in plug else 75.0 if ".rotate" in plug else 0.2
        offset = 1.0 if ".scale" in plug else 0.0
        for frame in (-10, 0, 12):
            value = offset + amplitude * math.sin(index + frame / 7.0)
            cmds.setKeyframe(plug, time=frame, value=value)

    layers = []
    for index in range(2):
        layer = cmds.animLayer(f"detail{index}", override=bool(index and override))
        if index and nested:
            cmds.animLayer(layer, edit=True, parent=layers[0])
        if index and override:
            cmds.setAttr(layer + ".passthrough", passthrough)
        layers.append(layer)
        cmds.setAttr(layer + ".rotationAccumulationMode", index)
        cmds.setAttr(layer + ".scaleAccumulationMode", index)
        for plug in plugs:
            cmds.animLayer(layer, edit=True, attribute=plug)
        for j, plug in enumerate(plugs):
            amplitude = 45.0 if ".rotate" in plug else 0.15
            offset = 1.0 if ".scale" in plug else 0.0
            for frame in (-6, 6, 20):
                value = offset + amplitude * math.cos(index + j * 0.31 + frame / 5.0)
                cmds.setKeyframe(
                    plug, animLayer=layer, time=frame, value=value, noResolve=True
                )
        for frame, value in [(-8, 0.25), (2, 0.85), (18, 0.5)]:
            cmds.setKeyframe(layer + ".weight", time=frame, value=value)
    other = cmds.createNode("transform", name="unrelated") + ".translateX"
    for frame in (-40, 42):
        cmds.setKeyframe(other, time=frame, value=frame)
    cmds.select(controls[:2], replace=True)
    return [cmds.animLayer(query=True, root=True)] + layers, plugs, other


def sample(plugs):
    """Use real time updates and evaluated plugs, in Maya internal units."""
    selection = om.MSelectionList()
    for plug in plugs:
        selection.add(plug)
    read = [selection.getPlug(i).asDouble for i in range(len(plugs))]
    values = {}
    original = cmds.currentTime(query=True)
    undo = cmds.undoInfo(query=True, state=True)
    cmds.undoInfo(stateWithoutFlush=False)
    try:
        for frame in FRAMES:
            cmds.currentTime(frame, update=True)
            values[frame] = [fn() for fn in read]
    finally:
        cmds.currentTime(original)
        cmds.undoInfo(stateWithoutFlush=undo)
    return values


class MergeTests(unittest.TestCase):
    def check_values(self, plugs, reference):
        actual = sample(plugs)
        for frame in FRAMES:
            for plug, before, after in zip(plugs, reference[frame], actual[frame]):
                self.assertTrue(math.isfinite(before) and math.isfinite(after))
                self.assertAlmostEqual(
                    before, after, delta=TOLERANCE, msg=f"{plug} frame {frame}"
                )

    def check_stack(
        self,
        override=False,
        nested=False,
        passthrough=True,
        validate=False,
        native=False,
    ):
        layers, plugs, other = fixture(override, nested, passthrough)
        before = sample(plugs)
        selection = cmds.ls(selection=True, long=True)
        mode = cmds.evaluationManager(query=True, mode=True)
        cmds.undoInfo(state=True)
        cmds.flushUndo()
        if native:
            fastMergeNative.merge_layers(layers)
        else:
            self.assertEqual(merge_layers(list(layers), validate=validate), "optimized")
        self.assertEqual(cmds.currentTime(query=True), 3)
        self.assertEqual(cmds.ls(selection=True, long=True), selection)
        self.assertEqual(cmds.evaluationManager(query=True, mode=True), mode)
        self.assertEqual(cmds.undoInfo(query=True), 1)
        self.check_result(layers, plugs, other, before)
        cmds.undo()
        self.assertCountEqual(cmds.ls(type="animLayer"), layers)
        self.check_values(plugs, before)
        cmds.redo()
        self.check_result(layers, plugs, other, before)

    def check_result(self, layers, plugs, other, before):
        self.assertEqual(cmds.ls(type="animLayer"), [layers[0]])
        for plug in plugs:
            self.assertEqual(
                cmds.keyframe(plug, query=True, timeChange=True), list(FRAMES), plug
            )
        self.assertEqual(cmds.keyframe(other, query=True, timeChange=True), [-40, 42])
        self.assertEqual(cmds.keyframe(other, query=True, valueChange=True), [-40, 42])
        self.check_values(plugs, before)

    def test_validation(self):
        self.check_stack(override=True, nested=True, validate=True)

    def test_rollback(self):
        layers, plugs, _ = fixture(True, True, True)
        before = sample(plugs)
        cmds.undoInfo(state=True)
        cmds.flushUndo()
        failure = patch("fastMergeLayers.verify", side_effect=ValueError("injected"))
        with failure, self.assertRaisesRegex(ValueError, "injected"):
            merge_layers(layers)
        self.assertCountEqual(cmds.ls(type="animLayer"), layers)
        self.assertEqual(cmds.currentTime(query=True), 3)
        self.check_values(plugs, before)

    def test_locked_layer(self):
        layers, plugs, _ = fixture(False, False, True)
        cmds.setAttr(layers[1] + ".lock", True)
        before = sample(plugs)
        with self.assertRaises(ValueError):
            merge_layers(layers)
        self.assertCountEqual(cmds.ls(type="animLayer"), layers)
        self.check_values(plugs, before)

    def test_base_subset(self):
        cmds.file(new=True, force=True)
        node = cmds.createNode("transform")
        plug = node + ".translateX"
        for frame in (1, 8):
            cmds.setKeyframe(plug, time=frame, value=frame)
        layers = []
        for index in range(2):
            layer = cmds.animLayer("subset", attribute=plug)
            layers.append(layer)
            for frame in (1, 8):
                cmds.setKeyframe(
                    plug, animLayer=layer, time=frame, value=index + 1, noResolve=True
                )
        root = cmds.animLayer(q=True, root=True)
        original = set(cmds.ls(type="animLayer"))
        cmds.undoInfo(state=True)
        cmds.flushUndo()
        cmds.optionVar(floatValue=("animLayerMergeByTime", 2.0))
        self.assertEqual(merge_layers([root, layers[0]], validate=True), "selective")
        self.assertTrue(cmds.objExists(layers[1]))
        self.assertFalse(cmds.objExists(layers[0]))
        self.assertEqual(cmds.optionVar(q="animLayerMergeByTime"), 2.0)
        cmds.undo()
        self.assertEqual(set(cmds.ls(type="animLayer")), original)

    def test_additive(self):
        self.check_stack()

    def test_override(self):
        self.check_stack(override=True)

    def test_nested_override(self):
        self.check_stack(override=True, nested=True)

    def test_nested_opaque_override(self):
        self.check_stack(override=True, nested=True, passthrough=False)


def partial_fixture(case):
    layers, plugs, other = fixture(False, False, True)
    for i in (3, 4):
        layer = cmds.animLayer("detail" + str(i))
        layers.append(layer)
        if case != "simple":
            cmds.setAttr(layer + ".rotationAccumulationMode", 1)
            cmds.setAttr(layer + ".scaleAccumulationMode", 1)
            for t, w in [(-10, 0.35), (20, 0.72)]:
                cmds.setKeyframe(layer + ".weight", time=t, value=w)
        for index, attr in enumerate(plugs):
            if case == "sparse" and i == 3 and attr.endswith("translateX"):
                continue
            cmds.animLayer(layer, e=True, attribute=attr)
            for t in (-10, 20):
                value = 0.02 * (index % 4 + 1) * i
                if ".rotate" in attr:
                    value *= 10
                if ".scale" in attr:
                    value += 1
                cmds.setKeyframe(
                    attr, animLayer=layer, time=t, value=value, noResolve=True
                )
    chosen = [layers[3], layers[4]]
    if case in ("mixed", "gap_override", "opaque"):
        cmds.setAttr(layers[3] + ".override", True)
    if case.startswith("gap") or case == "opaque":
        chosen = [layers[2], layers[4]]
    if case == "opaque":
        cmds.setAttr(layers[3] + ".passthrough", False)
    if case == "siblings":
        for layer in chosen:
            cmds.animLayer(layer, e=True, parent=layers[2])
    if case == "parent":
        cmds.animLayer(layers[4], e=True, parent=layers[3])
    if case == "unique":
        extra = cmds.createNode("transform", name="extra") + ".translateY"
        cmds.setAttr(extra, 7)
        cmds.animLayer(layers[4], e=True, attribute=extra)
        cmds.setKeyframe(extra, time=3, value=5, animLayer=layers[4], noResolve=True)
        plugs.append(extra)
    if case == "keep_child":
        cmds.animLayer(layers[4], e=True, parent=layers[2])
        chosen = [layers[2], layers[4]]
        cmds.animLayer(layers[3], e=True, parent=layers[2])
    if case == "middle":
        chosen = [layers[1], layers[2]]
    cmds.undoInfo(state=True)
    cmds.flushUndo()
    return layers, chosen, plugs


class SelectiveTests(unittest.TestCase):
    check_values = MergeTests.check_values

    def exercise(self, case, merge):
        layers, chosen, plugs = partial_fixture(case)
        before = sample(plugs)

        def untouched():
            return {
                l: [
                    (
                        curve,
                        cmds.keyframe(curve, q=True, valueChange=True),
                        cmds.keyframe(curve, q=True, timeChange=True),
                    )
                    for curve in sorted(
                        cmds.animLayer(l, q=True, animCurves=True) or []
                    )
                ]
                for l in layers
                if l not in chosen
            }

        saved = untouched()

        def check():
            self.assertCountEqual(cmds.ls(type="animLayer"), set(layers) - {chosen[1]})
            self.assertEqual(saved, untouched())
            for attr in plugs:
                curve = cmds.animLayer(chosen[0], q=True, findCurveForPlug=attr)[0]
                self.assertEqual(
                    cmds.keyframe(curve, q=True, timeChange=True), list(FRAMES)
                )
            self.check_values(plugs, before)

        self.assertEqual(merge(chosen[::-1]), "selective")
        self.assertEqual(cmds.undoInfo(q=True), 1)
        check()
        cmds.undo()
        self.assertCountEqual(cmds.ls(type="animLayer"), layers)
        self.check_values(plugs, before)
        cmds.redo()
        check()

    def test_partial(self):
        for case in (
            "simple",
            "middle",
            "mixed",
            "gap",
            "gap_override",
            "parent",
            "siblings",
            "sparse",
            "unique",
            "keep_child",
        ):
            with self.subTest(case=case):
                self.exercise(case, merge_layers)

    def test_selective_rollback(self):
        layers, chosen, plugs = partial_fixture("mixed")
        before = sample(plugs)
        with (
            patch("fastMergeLayers._verify_values", side_effect=ValueError("injected")),
            self.assertRaisesRegex(ValueError, "injected"),
        ):
            merge_layers(chosen, validate=True)
        self.assertCountEqual(cmds.ls(type="animLayer"), layers)
        self.check_values(plugs, before)

    def test_occluded(self):
        layers, chosen, plugs = partial_fixture("opaque")
        before = sample(plugs)
        with self.assertRaises(ValueError):
            merge_layers(chosen)
        self.assertCountEqual(cmds.ls(type="animLayer"), layers)
        self.check_values(plugs, before)


class NativeTests(unittest.TestCase):
    check_stack = MergeTests.check_stack
    check_result = MergeTests.check_result
    check_values = MergeTests.check_values

    exercise = SelectiveTests.exercise

    def test_partial(self):
        for case in ("simple", "mixed", "parent", "gap", "siblings", "unique"):
            with self.subTest(case=case):
                self.exercise(case, fastMergeNative.merge_layers)

    def test_stacks(self):
        for override, nested, passthrough in [
            (False, False, True),
            (True, False, True),
            (True, True, True),
            (True, True, False),
        ]:
            with self.subTest(
                override=override, nested=nested, passthrough=passthrough
            ):
                self.check_stack(override, nested, passthrough, native=True)

    def test_rejected_stack(self):
        layers, plugs, _ = fixture(False, False, True)
        with self.assertRaises(ValueError):
            fastMergeNative.merge_layers([layers[0]])
        for field in ("mute", "solo"):
            cmds.setAttr(layers[-1] + "." + field, True)
            with self.assertRaises(ValueError):
                fastMergeNative.merge_layers(layers)
            cmds.setAttr(layers[-1] + "." + field, False)
        self.assertCountEqual(cmds.ls(type="animLayer"), layers)

    def test_native_rollback(self):
        layers, plugs, _ = fixture(True, True, True)
        before = sample(plugs)
        cmds.undoInfo(state=True)
        cmds.flushUndo()
        fastMergeNative.load()
        sample_command = cmds.fastMergeSample

        def fail_check(op, *args):
            if op == "check":
                raise ValueError("injected")
            return sample_command(op, *args)

        with (
            patch.object(cmds, "fastMergeSample", fail_check),
            self.assertRaisesRegex(ValueError, "injected"),
        ):
            fastMergeNative.merge_layers(layers)
        self.assertCountEqual(cmds.ls(type="animLayer"), layers)
        self.check_values(plugs, before)


if __name__ == "__main__":
    if Path(sys.executable).stem.lower() != "mayapy":
        raise SystemExit("Run in a separate mayapy process")
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    # Maya can hold mayaLog open until process exit on Windows. Let a
    # separate mayapy process finish before removing the temporary directory.
    if "--worker" not in sys.argv:
        with tempfile.TemporaryDirectory(prefix="fast_merge_tests_") as prefs:
            env = dict(os.environ, MAYA_APP_DIR=prefs)
            raise SystemExit(
                subprocess.call(
                    [sys.executable, __file__, "--worker", *sys.argv[1:]], env=env
                )
            )

    import maya.standalone

    maya.standalone.initialize(name="python")
    try:
        from maya import cmds
        from maya.api import OpenMaya as om

        from fastMergeLayers import merge_layers

        if not cmds.about(batch=True):
            raise RuntimeError("Standalone session required")
        cmds.evaluationManager(mode="off")
        print("Testing Maya", cmds.about(version=True), flush=True)
        suite = unittest.defaultTestLoader.loadTestsFromTestCase(MergeTests)
        suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(SelectiveTests))
        if "--native" in sys.argv:
            import fastMergeNative

            suite.addTests(
                unittest.defaultTestLoader.loadTestsFromTestCase(NativeTests)
            )
        result = unittest.TextTestRunner(verbosity=2).run(suite)
    finally:
        maya.standalone.uninitialize()
    raise SystemExit(not result.wasSuccessful())
