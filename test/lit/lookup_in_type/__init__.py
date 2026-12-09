import gala_compatibility
import gdb
import lldb


def test(name, f):
    try:
        print("%s: %s\n" % (name, f()))
    except RuntimeError as e:
        print("%s: %s\n" % (name, e))


Foo = gdb.lookup_type("Foo")
test("Foo::Bar", lambda: gala_compatibility.get_nested_type(Foo, "Bar").name)
test("Foo::Baz", lambda: gala_compatibility.get_nested_type(Foo, "Baz").name)
test(
    "Foo::bar",
    lambda: gala_compatibility.get_static_constexpr_value_from_type(Foo, "bar"),
)
test(
    "Foo::baz",
    lambda: gala_compatibility.get_static_constexpr_value_from_type(Foo, "baz"),
)
test(
    "Foo::mutable_bar",
    lambda: gala_compatibility.get_static_constexpr_value_from_type(Foo, "mutable_bar"),
)

target = gdb.gala_get_current_target()
foo = gdb.Value(target.FindFirstGlobalVariable("foo"))
test("foo[bar]", lambda: foo["bar"])
test("foo[missing]", lambda: foo["missing"])

period = gdb.Value(target.FindFirstGlobalVariable("period"))
test("period type argument", lambda: period.type.template_argument(0))
test("period numerator", lambda: period.type.template_argument(1))
test("period denominator", lambda: period.type.template_argument(2))
test("period out-of-range argument", lambda: period.type.template_argument(3))


def describe_abs(value):
    result = abs(value)
    return "%s (%s)" % (result, result.type)


test("absolute period count", lambda: describe_abs(period["count"]))
for name in ("largest_count", "smallest_count", "fractional_count"):
    value = gdb.Value(target.FindFirstGlobalVariable(name))
    test("absolute " + name, lambda: describe_abs(value))

precise_count = target.FindFirstGlobalVariable("precise_count")
precise_count.SetFormat(lldb.eFormatHex)
test("long double count", lambda: float(gdb.Value(precise_count)))
test("preserved hex display", lambda: precise_count.GetFormat() == lldb.eFormatHex)
