// Only quaternion math runs on workers. Scene and curve API calls stay on the Maya thread.
#include <cmath>
#include <deque>
#include <maya/MArgList.h>
#include <maya/MDoubleArray.h>
#include <maya/MEulerRotation.h>
#include <maya/MFnAnimCurve.h>
#include <maya/MFnPlugin.h>
#include <maya/MGlobal.h>
#include <maya/MPxCommand.h>
#include <maya/MQuaternion.h>
#include <maya/MSelectionList.h>
#include <maya/MTimeArray.h>
#include <stdexcept>
#include <string>
#include <vector>

using Column = std::vector<double>;
static std::deque<Column> columns;
static MTimeArray times;
static int n = 0, threads = 1;
// Maya still owns all interpolation. Avoid an exported MTimeArray indexing
// call per sample by sharing a contiguous time grid across every input curve.
static std::vector<MTime> frames;
static void require(bool ok)
{
    if (!ok)
        throw std::runtime_error("Invalid Fast Merge operation or curve");
}
static void sample(MFnAnimCurve &fn, Column &out)
{
    for (int i = 0; i < n; ++i)
        require(fn.evaluate(frames[i], out[i]) == MS::kSuccess);
}
static MObject lookup(const MString &name)
{
    MSelectionList s;
    MObject obj;
    require(s.add(name) == MS::kSuccess && s.length() == 1 && s.getDependNode(0, obj) == MS::kSuccess);
    require(obj.hasFn(MFn::kAnimCurve));
    return obj;
}
static MQuaternion power(const MQuaternion &q, double v)
{
    if (v == 1)
        return q;
    auto l = q.log();
    return MQuaternion(v * l.x, v * l.y, v * l.z, 0).exp();
}
static double factor(double a, double w)
{
    return w == 0 ? 1. : std::copysign(std::pow(std::abs(a), w), a);
}
static void fillCurve(MFnAnimCurve &fn, const Column &c)
{
    require(fn.numKeys() == 0);
    for (double x : c)
        require(std::isfinite(x));
    MDoubleArray values(c.data(), n);
    require(fn.addKeys(&times, &values, MFnAnimCurve::kTangentLinear, MFnAnimCurve::kTangentLinear) == MS::kSuccess);
}
#include <maya/MDGModifier.h>
#include <maya/MFnDependencyNode.h>
#include <maya/MPlugArray.h>
#include <maya/MStringArray.h>

// This command retains the nodes in Maya's undo queue. No sampled columns
// are needed by redo after the enclosing merge has released its buffers.
class Replace : public MPxCommand
{
    MDGModifier swap, discard;
    bool swapped = false, removed = false;

  public:
    static void *creator()
    {
        return new Replace;
    }
    bool isUndoable() const override
    {
        return true;
    }
    MStatus undoIt() override
    {
        if (removed)
        {
            if (!discard.undoIt())
                return MS::kFailure;
            removed = false;
        }
        if (swapped)
        {
            if (!swap.undoIt())
                return MS::kFailure;
            swapped = false;
        }
        return MS::kSuccess;
    }
    MStatus redoIt() override
    {
        swapped = true;
        if (swap.doIt())
        {
            removed = true;
            if (discard.doIt())
                return MS::kSuccess;
        }
        if (!undoIt())
            MGlobal::displayError("Graph rollback failed");
        return MS::kFailure;
    }
    MStatus doIt(const MArgList &args) override
    {
        try
        {
            require(n > 0 && args.length() > 0 && args.length() % 3 == 0);
            std::vector<MObject> created, old;
            for (unsigned i = 0; i < args.length(); i += 3)
            {
                MSelectionList list;
                MPlug dst;
                require(list.add(args.asString(i)) && list.length() == 1 && list.getPlug(0, dst));
                require(!dst.isLocked());
                auto kind = args.asString(i + 1);
                require(kind == "animCurveTA" || kind == "animCurveTL" || kind == "animCurveTU");
                auto src = dst.sourceWithConversion();
                if (!src.isNull())
                {
                    MFnDependencyNode prev(src.node());
                    MPlugArray outputs;
                    require(prev.typeName() == kind && !prev.isFromReferencedFile() && !prev.isLocked());
                    require(src == prev.findPlug("output", false) && src.destinationsWithConversions(outputs) &&
                            outputs.length() == 1);
                    require(swap.disconnect(src, dst));
                    old.push_back(src.node());
                }
                MStatus status;
                auto obj = swap.createNode(kind, &status);
                require(status);
                created.push_back(obj);
                MFnAnimCurve fn(obj, &status);
                require(status);
                fillCurve(fn, columns.at(args.asInt(i + 2)));
                require(swap.connect(fn.findPlug("output", false), dst));
            }
            swapped = true;
            require(swap.doIt());
            for (auto obj : old)
                require(discard.deleteNode(obj));
            removed = true;
            require(discard.doIt());
            MStringArray names;
            for (auto obj : created)
                names.append(MFnDependencyNode(obj).name());
            setResult(names);
            return MS::kSuccess;
        }
        catch (const std::exception &e)
        {
            if (!undoIt())
                MGlobal::displayError("Graph rollback failed");
            MGlobal::displayError(e.what());
            return MS::kFailure;
        }
    }
};

class Sample : public MPxCommand
{
  public:
    static void *creator()
    {
        return new Sample;
    }
    MStatus doIt(const MArgList &args) override
    {
        try
        {
            require(args.length() > 0);
            std::string op = args.asString(0).asChar();
            auto id = [&](int i) {
                require(i < int(args.length()));
                return args.asInt(i);
            };
            auto get = [&](int i) -> const Column & { return columns.at(id(i)); };
            if (op == "end" || op == "begin")
            {
                if (op == "begin" && n)
                    throw std::runtime_error("Another native bake is active");
                columns.clear();
                times.clear();
                frames.clear();
                n = 0;
                if (op == "end")
                    return MS::kSuccess;
                require(args.length() == 4);
                int first = id(1), count = id(2), workers = id(3);
                require(count > 0 && count <= 1000000 && workers > 0 && workers <= 32);
                threads = workers;
                auto unit = MTime::uiUnit();
                frames.reserve(count);
                for (int i = 0; i < count; i++)
                {
                    MTime t(double(first) + i, unit);
                    require(times.append(t) == MS::kSuccess);
                    frames.push_back(t);
                }
                n = count;
                return MS::kSuccess;
            }
            require(n > 0);
            if (op == "check")
            {
                require(args.length() == 3);
                auto obj = lookup(args.asString(1));
                MFnAnimCurve fn(obj);
                const auto &c = get(2);
                require(fn.numKeys() == unsigned(n));
                for (int i = 0; i < n; i++)
                    require(fn.time(i) == times[i] && std::abs(fn.value(i) - c[i]) <= 1e-4);
                return MS::kSuccess;
            }
            const int index = int(columns.size());
            setResult(index);
            if (op == "const")
            {
                require(args.length() == 2);
                columns.emplace_back(n, args.asDouble(1));
            }
            else if (op == "curve")
            {
                require(args.length() == 2);
                auto obj = lookup(args.asString(1));
                MFnAnimCurve fn(obj);
                require(fn.isTimeInput());
                auto &out = columns.emplace_back(n);
                sample(fn, out);
            }
            else if (op == "weight")
            {
                const auto &values = get(1);
                for (double v : values)
                    if (!(v >= 0 && v <= 1))
                        throw std::runtime_error("C++ bake needs layer weights between 0 and 1");
            }
            else if (op == "rot")
            {
                require(args.length() == 11);
                int mode = id(1);
                require(mode == 1 || mode == 2);
                const auto &ax = get(2), &ay = get(3), &az = get(4), &bx = get(5), &by = get(6), &bz = get(7);
                const auto &u = get(8), &v = get(9), &order = get(10);
                for (double x : order)
                    require(x >= 0 && x <= 5 && x == int(x));
                auto &x = columns.emplace_back(n), &y = columns.emplace_back(n), &z = columns.emplace_back(n);
                int ambiguous = 0;
#pragma omp parallel for schedule(static) num_threads(threads) if (threads > 1) reduction(| : ambiguous)
                for (int i = 0; i < n; i++)
                {
                    auto ord = MEulerRotation::RotationOrder(int(order[i]));
                    auto a = MEulerRotation(ax[i], ay[i], az[i], ord).asQuaternion();
                    auto b = MEulerRotation(bx[i], by[i], bz[i], ord).asQuaternion();
                    double w = u[i] + v[i];
                    if (w == 0)
                        continue;
                    auto q = mode == 1 ? power(b, v[i]) * a : slerp(power(a, w), power(b, w), v[i] / w);
                    auto r = q.asEulerRotation();
                    if (order[i] != 0)
                        r = r.reorder(ord);
                    constexpr double pi = 3.141592653589793;
                    const double dot = a.x * b.x + a.y * b.y + a.z * b.z + a.w * b.w;
                    if (std::abs(dot) < 1e-10)
                        ambiguous = 1;
                    for (double v : {r.x, r.y, r.z})
                        if (std::abs(std::abs(v) - pi) < 1e-7 || std::abs(std::abs(v) - pi / 2) < 1e-7)
                            ambiguous = 1;
                    x[i] = r.x;
                    y[i] = r.y;
                    z[i] = r.z;
                }
                if (ambiguous)
                    throw std::runtime_error("Ambiguous Euler rotation. Use Python Fast Merge.");
            }
            else
            {
                const auto &a = get(1), &b = get(2);
                if (op == "mul" || op == "sub")
                {
                    require(args.length() == 3);
                    auto &c = columns.emplace_back(n);
                    if (op == "mul")
                        for (int i = 0; i < n; i++)
                            c[i] = a[i] * b[i];
                    else
                        for (int i = 0; i < n; i++)
                            c[i] = a[i] - b[i];
                }
                else
                {
                    require(args.length() == 5);
                    const auto &u = get(3), &v = get(4);
                    auto &c = columns.emplace_back(n);
                    if (op == "sum")
                        for (int i = 0; i < n; i++)
                            c[i] = a[i] * u[i] + b[i] * v[i];
                    else if (op == "scale")
                        for (int i = 0; i < n; i++)
                            c[i] = factor(a[i], u[i]) * factor(b[i], v[i]);
                    else
                        require(false);
                }
            }
            return MS::kSuccess;
        }
        catch (const std::exception &e)
        {
            MGlobal::displayError(e.what());
            return MS::kFailure;
        }
    }
};
constexpr auto sampleCommand = "fastMergeSample";
constexpr auto replaceCommand = "fastMergeReplace";
MStatus initializePlugin(MObject obj)
{
    MFnPlugin plugin(obj, "FastMergeLayers", "0.1", "Any");
    MStatus status = plugin.registerCommand(sampleCommand, Sample::creator);
    if (!status)
        return status;
    status = plugin.registerCommand(replaceCommand, Replace::creator);
    if (!status)
        plugin.deregisterCommand(sampleCommand);
    return status;
}
MStatus uninitializePlugin(MObject obj)
{
    MFnPlugin plugin(obj);
    MStatus status = plugin.deregisterCommand(replaceCommand);
    if (!status)
        return status;
    return plugin.deregisterCommand(sampleCommand);
}
