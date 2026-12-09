import re

import gdb
import gdb.printing


class LegacyIterator:
    def __init__(self, children):
        self.children = iter(children)

    def __iter__(self):
        return self

    def next(self):
        return next(self.children)


class HiddenChildren:
    def __bool__(self):
        return False

    def __iter__(self):
        return iter([("should_stay_hidden", 45)])


class Printer:
    def __init__(self, value):
        self.value = value

    def to_string(self):
        return "selected legacy printer"

    def children(self):
        field = int(self.value["field"])
        if field == 44:
            return HiddenChildren()
        children = [("formatted", field + 1)]
        return LegacyIterator(children) if field == 43 else children


def register_legacy_printers(obj):
    if obj is None:
        obj = gdb
    obj.pretty_printers.append(lambda value: None)
    obj.pretty_printers.append(lookup)


def lookup(value):
    typ = value.type
    if typ.code == gdb.TYPE_CODE_REF:
        typ = typ.target()
    tag = typ.unqualified().strip_typedefs().tag
    if tag and re.match(r"^stlp_std::Sample<", tag) and int(value["field"]) >= 42:
        return Printer(value)


class ModernPrinter:
    def __init__(self, value):
        self.value = value

    def to_string(self):
        return "selected modern printer"

    def children(self):
        return HiddenChildren()


collection = gdb.printing.RegexpCollectionPrettyPrinter("ModernPrinter")
collection.add_printer("Modern", "^Modern$", ModernPrinter)
gdb.printing.register_pretty_printer(None, collection)
register_legacy_printers(gdb.current_objfile())
