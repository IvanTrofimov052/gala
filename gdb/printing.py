############################################################################
## Copyright 2015-2021 Google LLC
##
## Licensed under the Apache License, Version 2.0 (the "License");
## you may not use this file except in compliance with the License.
## You may obtain a copy of the License at
##
##   http://www.apache.org/licenses/LICENSE-2.0
##
## Unless required by applicable law or agreed to in writing, software
## distributed under the License is distributed on an "AS IS" BASIS,
## WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
## See the License for the specific language governing permissions and
## limitations under the License.
############################################################################

import gdb
import gdb.types
import lldb

import functools
import re
import sys
import traceback
from collections import defaultdict
from typing import Any, Callable, Dict, List, Optional, Union

# If true, add some output for debugging
DEBUG_ENABLED = False

# Type aliases for different lldb and gdb callable types.
GdbMakePrinterFunc = Callable[[gdb.Value], 'PrettyPrinter']
LldbSummaryFunc = Callable[[lldb.SBValue, Dict], str]
GdbTypeCallback = Callable[[gdb.Type], bool]
LldbTypeCallback = Callable[[lldb.SBType, Dict], bool]
# lldb doesn't document what's in an internal_dict, and it's internal, so we
# treat the actual types in the dict as an opaque implementation detail.
LldbInternalDict = Dict
# TODO: Find a better definition for these.
LldbChildProvider = Any
GdbObjectFile = Any

_TYPE_OPTIONS = lldb.eTypeOptionCascade | lldb.eTypeOptionHideEmptyAggregates
_native_printers: Dict[int, GdbMakePrinterFunc] = {}

def _object_name(obj: Any) -> Optional[str]:
    """Returns a user-readable name for an object."""
    if hasattr(obj, 'name'):
        return obj.name
    elif hasattr(obj, '__name__'):
        return obj.__name__
    elif hasattr(obj, '__class__'):
        # class instances don't have a __name__, but we can get their class.
        return obj.__class__.__name__
    else:
        return None


_name_count : Dict[str, int] = defaultdict(int)


def _add_attribute_to_current_module(prefix: str, value: Any) -> str:
    """Adds `value` as an attribute of the current module.

    Args:
      prefix: A prefix that will be added to the value name. The final returned
              name can also gave a suffix appended to it for uniqueness.
      value: the value of the new attribute.

    Returns:
      The qualified name of the attribute that was added, so the caller can
      pass it to lldb by name later.
    """
    global _name_count
    current_module = sys.modules[__name__]
    object_name = _object_name(value) or 'unnamed_callback'
    name = f'{prefix}_{object_name}'
    suffix = _name_count[name]
    _name_count[name] += 1
    if suffix > 0:
        name = f'{name}_{suffix}'
    setattr(current_module, name, value)
    return 'gdb.printing.' + name


def _make_lldb_type_callback(f: GdbTypeCallback) -> LldbTypeCallback:
    """Wraps a gdb type predicate into a formatter matching callback in lldb."""
    @functools.wraps(f)
    def wrapped_function(
            sbtype: lldb.SBType, internal_dict: LldbInternalDict) -> bool:
        return f(gdb.Type(sbtype))
    return wrapped_function

def _make_lldb_summary_function(
    make_printer_func: GdbMakePrinterFunc,
    allow_unmatched: bool = False) -> LldbSummaryFunc:
    """Returns an lldb summary function for a given gdb prettyprinter.

    make_printer_func can be a function, or also a class where the constructor
    takes a gdb.Value and returns a prettyprinter object.
    """
    @functools.wraps(make_printer_func)
    def wrapper(sbvalue: lldb.SBValue, internal_dict: LldbInternalDict) -> str:
        old_target = gdb.gala_set_current_target(sbvalue.GetTarget())
        try:
            # LLDB "helpfully" dereferences pointers when trying to get the
            # children of a value, so lldb-vscode users need GALA printers to
            # follow pointers. However, existing gdb prettyprinters won't
            # necessarily work when getting a T* instead of a T, so we need
            # to dereference pointers before calling the prettyprinter.
            if not allow_unmatched and sbvalue.GetType().IsPointerType():
                sbvalue = sbvalue.Dereference()
            pp = make_printer_func(gdb.Value(sbvalue.GetNonSyntheticValue()))
            if pp is not None:
                if allow_unmatched and not hasattr(pp, 'to_string'):
                    return ''
                try:
                    result = pp.to_string()
                    summary = '' if allow_unmatched and result is None else str(result)
                except Exception as e:
                    summary = 'Error generating summary string: %s\n' % e
                    if DEBUG_ENABLED:
                      summary += traceback.format_exc()
                if (hasattr(pp, 'display_hint') and
                    pp.display_hint() == 'string'):
                    summary = '"%s"' % summary
                return summary
            if allow_unmatched:
                return ''
            raise RuntimeError('Prettyprinter does not match given value.')
        finally:
            gdb.gala_set_current_target(old_target)
    return wrapper


def _set_current_target(method: Callable) -> Callable:
    """Decorator that sets the current target for the SBValue being printed.

    lldb supports multiple debuggers and multiple targets, so we need to get
    the right ones from the value we're trying to print.
    """
    @functools.wraps(method)
    def wrapper(self, *args):
        # Keep the old target so that decorated functions can call other
        # decorated functions and still reset the current target at the end.
        old_target = gdb.gala_set_current_target(self._sbvalue.GetTarget())
        try:
            return method(self, *args)
        finally:
            gdb.gala_set_current_target(old_target)
    return wrapper


def _named_sbvalue(
        parent: lldb.SBValue, name: str, v: Union[gdb.Value, int, str]
) -> lldb.SBValue:
    """Creates an SBValue equivalent to `v`, but with name `name`.

    For a child provider we want to create children with the appropriate name,
    because these value names are shown as keys. However, the SB API doesn't
    provide a way to clone an existing SBValue with a different name. So we use
    CreateValueFromAddress if possible (so that we can call AddressOf() on the
    children values, for example), and fall back to CreateValueFromData if not.

    We also support `int` and `str` values because prettyprinter scripts
    sometimes return values computed in Python rather than returned from gdb.
    """
    if isinstance(v, gdb.Value):
        sbv = v.sbvalue()
        if sbv.GetLoadAddress() != lldb.LLDB_INVALID_ADDRESS:
            return sbv.CreateValueFromAddress(
                    name, sbv.GetLoadAddress(), sbv.GetType())
        else:
            return sbv.CreateValueFromData(name, sbv.GetData(), sbv.GetType())
    elif isinstance(v, int):
        data = lldb.SBData()
        data.SetDataFromUInt64Array([v])
        return parent.CreateValueFromData(
                name, data, gdb.gala_get_current_target().GetBasicType(
                        lldb.eBasicTypeInt))
    else:
        # Convert to str as a last resort.
        s = str(v)
        data = lldb.SBData()
        data.SetDataFromCString(s)
        return parent.CreateValueFromData(
                name, data, gdb.gala_get_current_target().GetBasicType(
                        lldb.eBasicTypeChar).GetArrayType(len(s)))

def _make_child_provider_class(
    make_printer_func: GdbMakePrinterFunc,
    allow_unmatched: bool = False) -> LldbChildProvider:
    """Returns an lldb child provider class for a given gdb prettyprinter.

    make_printer_func can be a function, or also a class where the constructor
    takes a gdb.Value and returns a prettyprinter object.
    """

    class Provider:
        def __init__(
                self, sbvalue: lldb.SBValue, internal_dict: LldbInternalDict):
            if allow_unmatched:
                sbvalue = sbvalue.GetNonSyntheticValue()
            elif sbvalue.GetType().IsPointerType():
                sbvalue = sbvalue.Dereference()
            self._sbvalue = sbvalue
            self._pp = None
            self._children = []
            self._children_iterator = None
            self._iter_count = 0
            self._captured_errors = []
            self._child_coeff = 1
            self.find_pretty_printer()

        @_set_current_target
        def find_pretty_printer(self):
            try:
                self._pp = make_printer_func(gdb.Value(self._sbvalue))
                if self._get_display_hint() == 'map':
                    # For maps two gdb children count as one lldb child
                    self._child_coeff = 2
            except:
                self._captured_errors.append(
                    'Error calling into GDB printer "%s".\n%s'
                    % (make_printer_func, traceback.format_exc()))
                return
            if self._pp is None and not allow_unmatched:
                raise RuntimeError('Prettyprinter does not match given value.')

        @_set_current_target
        def _get_children(self, max_count: int) -> None:
            if len(self._children) >= max_count:
                return
            if not hasattr(self._pp, 'children'):
                return
            if not self._children_iterator:
                try:
                    children = self._pp.children()
                    if not children:
                        return
                    # Older printer scripts can return a Python 2 iterator.
                    if hasattr(children, 'next') and not hasattr(children, '__next__'):
                        self._children_iterator = iter(children.next, object())
                    else:
                        self._children_iterator = iter(children)
                except:
                    self._captured_errors.append(
                        'Error calling "children" on the GDB pretty printer.\n%s'
                        % (traceback.format_exc()))
                    return

            try:
                while self._iter_count < max_count:
                    try:
                        if not self._children_iterator:
                            # Might not have a child iter because we got an
                            # error previously.
                            break;
                        else:
                            next_child = next(self._children_iterator)
                    except StopIteration:
                        break
                    self._children.append(next_child)
                    self._iter_count += 1
            except:
                # If an error happens while generating children, we put all the
                # information about the error in a synthetic child instead of
                # dumping the error to the console. We do this because IDEs like
                # to display uninitialized variables and console spam gets
                # confusing for users. This way, each error appears next to the
                # value that caused it and users don't think their debugger
                # session has crashed.
                #
                self._captured_errors.append(
                    'Error retrieving children.\n%s' % traceback.format_exc())
                # Append the real non-synthetic children. This way the user can
                # still inspect the underlying members in cases of memory
                # corruption, similar to not having a prettyprinter at all.
                self._children = [
                    (c.GetName(), gdb.Value(c))
                    for c in self._sbvalue.GetNonSyntheticValue()]
            # Prepend errors (as synthetic children) to the list of children.
            byte_order = self._sbvalue.GetTarget().GetByteOrder()
            address_byte_size = self._sbvalue.GetTarget().GetAddressByteSize()
            for error_str in self._captured_errors:
                data = lldb.SBData.CreateDataFromCString(
                    byte_order, address_byte_size, error_str)
                data_type = self._sbvalue.GetTarget().GetBasicType(
                    lldb.eBasicTypeChar).GetArrayType(len(error_str))
                self._children.insert(
                    0,
                    (
                        'LLDB ERROR',
                        # In order for the error to appear as a synthetic child,
                        # we need to create a value from it.
                        gdb.Value(
                            self._sbvalue.CreateValueFromData(
                                'err', data, data_type)
                        )
                    ),
                )
            self._captured_errors.clear()

        @_set_current_target
        def _get_display_hint(self) -> str:
            if hasattr(self._pp, 'display_hint'):
                return self._pp.display_hint()

        @_set_current_target
        def num_children(self, max_count: int) -> int:
            if allow_unmatched and self._pp is None:
                return self._sbvalue.GetNumChildren(max_count)
            # See if the prettyprinter supports our num_children extension.
            if hasattr(self._pp, 'num_children'):
                return self._pp.num_children(max_count * self._child_coeff) // self._child_coeff

            # gdb prettyprinters don't directly compute the number of children.
            # They expose a `children` iterator function instead, and it will
            # be called at most as many times as specified by `set print
            # elements`.
            #
            # This is a problem because if we want to determine the actual
            # number of children we might end up calling the iterator an
            # arbitrarily large number of times. In the worst case, we try to
            # print an uninitialized value, the printer reads a garbage "size"
            # value, and it tries to generate billions of children.
            #
            # So we "lie" to lldb. We'll give it at most
            # (target.max-children-count + 1) children. This way lldb still
            # knows when it's truncating the output and prints the "..." at the
            # end, but we don't get stuck calling `children` forever.
            #
            # Note this only affects the number of children shown by lldb, but
            # the summary string can and should still print the real size.
            print_elements = gdb.parameter("print elements")
            if print_elements is not None:
              max_count = min(max_count, print_elements + 1)

            self._get_children(max_count * self._child_coeff)
            return len(self._children) // self._child_coeff

        @_set_current_target
        def get_child_index(self, name: str) -> int:
            if allow_unmatched and self._pp is None:
                index = self._sbvalue.GetIndexOfChildWithName(name)
                return -1 if index == lldb.LLDB_INVALID_INDEX32 else index
            if self._get_display_hint() == 'array':
                try:
                    return int(name.lstrip('[').rstrip(']'))
                except:
                    raise NameError(
                        'Value does not have a child with name "%s".' % name)

        @_set_current_target
        def get_child_at_index(self, index: int) -> Optional[lldb.SBValue]:
            if allow_unmatched and self._pp is None:
                return self._sbvalue.GetChildAtIndex(index)
            self._get_children((index + 1) * self._child_coeff)
            # lldb-vscode currently relies on the fact that passing an invalid
            # index to SBValue.GetChildAtIndex "works" (it returns a non-valid
            # SBValue). Asserting here causes scary error messages in the log,
            # so just return None for compatibility.
            if index < (len(self._children) // self._child_coeff):
                if self._get_display_hint() == 'map':
                    key = self._children[index * 2][1]
                    val = self._children[index * 2 + 1][1]
                    if isinstance(key, gdb.Value):
                        key_str = key.sbvalue().GetSummary()
                        if not key_str:
                            key_str = key.sbvalue().GetValue()
                        if not key_str:
                            key_str = str(key)
                    else:
                        key_str = str(key)
                    return _named_sbvalue(self._sbvalue, '[%s]' % key_str, val)
                else:
                    c = self._children[index]
                    return _named_sbvalue(self._sbvalue, c[0], c[1])
            return None

        @_set_current_target
        def update(self) -> None:
            if allow_unmatched:
                self._pp = None
                self._child_coeff = 1
                self.find_pretty_printer()
            self._children = []
            self._children_iterator = None
            self._iter_count = 0

        @_set_current_target
        def has_children(self) -> bool:
            if allow_unmatched and self._pp is None:
                return self._sbvalue.MightHaveChildren()
            return hasattr(self._pp, 'children')

        @_set_current_target
        def get_value(self) -> Optional[lldb.SBValue]:
            if allow_unmatched and self._pp is None:
                return None
            return self._sbvalue

    # Make __name__ the closest possible to the original gdb class name, so we
    # can have an informative display name in the output of `type synth list`.
    Provider.__name__ = _object_name(make_printer_func)
    return Provider


def _legacy_printers():
    for printer in gdb.pretty_printers:
        if callable(printer) and id(printer) not in _native_printers:
            yield printer


def _match_legacy_printers(sbtype: lldb.SBType,
                          internal_dict: LldbInternalDict) -> bool:
    return True


def _match_legacy_children(sbtype: lldb.SBType,
                          internal_dict: LldbInternalDict) -> bool:
    # Native string summaries inspect raw storage and have no synthetic
    # provider of their own. Keep the synthetic fallback away from them.
    if sbtype.IsReferenceType():
        sbtype = sbtype.GetDereferencedType()
    while sbtype.IsPointerType():
        sbtype = sbtype.GetPointeeType()
    name = sbtype.GetCanonicalType().GetName() or ''
    return not re.match(
        r'^std::(?:__[a-zA-Z0-9_]+::)?basic_string(?:_view)?<', name)


def _lookup_legacy_printer(value: gdb.Value):
    result = _lookup_legacy_printer_for_value(value)
    if result is not None:
        return result
    # Match the pointer forwarding used by the type-based GALA formatters.
    if value.type.sbtype().IsPointerType():
        pointee = value.dereference()
        if pointee.sbvalue().IsValid() and pointee.sbvalue().GetError().Success():
            return _lookup_legacy_printer_for_value(pointee)


def _lookup_legacy_printer_for_value(value: gdb.Value):
    for printer in _legacy_printers():
        if getattr(printer, 'enabled', True):
            result = printer(value)
            if result is not None:
                return result


_legacy_summary = _make_lldb_summary_function(
    _lookup_legacy_printer, allow_unmatched=True)
_LegacyChildProvider = _make_child_provider_class(
    _lookup_legacy_printer, allow_unmatched=True)


def _update_legacy_formatters(debugger: lldb.SBDebugger) -> None:
    # The C++ language category is searched after user categories, and LLDB
    # tries its built-in exact and regex formatters before scripted matchers.
    # This lets value-based lookup run only as a fallback for C/C++ values.
    if not debugger or not hasattr(lldb, 'eFormatterMatchCallback'):
        return
    category = debugger.GetCategory(lldb.eLanguageTypeC_plus_plus)
    if not category.IsValid():
        return
    specifier = lldb.SBTypeNameSpecifier(
        'gdb.printing._match_legacy_printers', lldb.eFormatterMatchCallback)
    child_specifier = lldb.SBTypeNameSpecifier(
        'gdb.printing._match_legacy_children', lldb.eFormatterMatchCallback)
    if next(_legacy_printers(), None) is not None:
        category.AddTypeSummary(
            specifier, lldb.SBTypeSummary.CreateWithFunctionName(
                'gdb.printing._legacy_summary', _TYPE_OPTIONS))
        category.AddTypeSynthetic(
            child_specifier, lldb.SBTypeSynthetic.CreateWithClassName(
                'gdb.printing._LegacyChildProvider', _TYPE_OPTIONS))
    elif category.GetSummaryForType(specifier).IsValid():
        category.DeleteTypeSummary(specifier)
        category.DeleteTypeSynthetic(child_specifier)


class PrettyPrinter:
    """A base prettyprinter class.

    gdb doesn't require prettyprinter classes to derive from this, but gives
    script authors the option to do so, so we implement it as well.
    """
    def __init__(self, name: str, subprinters : Optional[List] = None):
        self.enabled = True
        self.name = name
        self.subprinters = subprinters

    def __call__(self, val: gdb.Value):
        raise NotImplementedError(
                '__call__ must be defined in the PrettyPrinter subclass')


class SubPrettyPrinter:
    """A base sub-prettyprinter class

    gdb doesn't require prettyprinter classes to derive from this, but gives
    script authors the option to do so, so we implement it as well.
    """
    def __init__(self, name):
        self.name = name
        self.enabled = True


class RegexpCollectionPrettyPrinter(PrettyPrinter):
    """Implements a collection of prettyprinters with regexp matching.

    LLDB uses native regex matching for registered subprinters. Python calls
    such as gdb.default_visualizer still use the collection as a lookup.
    """

    # The Subprinter class doesn't have logic of its own. It just stores what's
    # given so that gdb.register_pretty_printer() has the info it needs.
    class Subprinter:
        def __init__(self, name: str, regexp: str,
                     make_printer_func: GdbMakePrinterFunc):
            self.enabled = True
            self.name = name
            self.regexp = regexp
            self.compiled_regexp = re.compile(regexp)
            self.gala_make_printer_function = make_printer_func

    def __init__(self, name: str):
        super(RegexpCollectionPrettyPrinter, self).__init__(name, [])

    def add_printer(self, name: str, regexp: str,
                    make_printer_func: GdbMakePrinterFunc):
        # prepend so lldb precedence order when matching regexes matches gdb.
        self.subprinters.insert(0, self.Subprinter(name, regexp,
                                                   make_printer_func))

    def __call__(self, value: gdb.Value):
        type_name = gdb.types.get_basic_type(value.type).unqualified().tag
        if type_name is not None:
            for subprinter in reversed(self.subprinters):
                if (subprinter.enabled and
                        subprinter.compiled_regexp.search(type_name)):
                    return subprinter.gala_make_printer_function(value)


# Formatter matching in lldb is less flexible than gdb.
# - gdb has a list of (gdb.Value -> printer) functions. The first
#   function that returns a printer wins.
#
# - lldb matches formatters by type name, regular expression, or type callback.
#
# Printers with subprinters use LLDB's native matching. Other callables use
# the value-based fallback registered by _update_legacy_formatters.
#
# 1. The printer object must have a `subprinters` attribute.
#
# 2. The objects in `subprinters` must have one of the following attributes,
#    listed in precedence order.
#
#   - `gala_matching_function`: a function that takes a `gdb.Type` and returns
#     True iff the prettyprinter should be used for that type.
#
#   - `regexp`: we'll pass the regexp as-is to lldb.
#
#   - `name`: as a last resort fallback, if there is a `name` attribute we'll
#     create a regexp based on it (see code below) and use that.
#
# Using existing helper classes like gdb.printing.RegexpCollectionPrettyprinter
# is the easiest way to meet these requirements.
#
# As an optimization, we also look for a `gala_make_printer_func` subprinter
# attribute. For example, the gdb version of RegexpCollectionPrettyPrinter does
# the regex matching in the python lookup function. But in lldb, by the time we
# reach python code we know we already have a regex match, so we can hook up
# the subprinter callback directly to lldb.
def register_pretty_printer(obj: Optional[GdbObjectFile],
                            printer: GdbMakePrinterFunc,
                            replace: bool = False) -> None:
    """Registers a prettyprinter.

    Args:
        obj: ignored. We always register prettyprinters globally.
        printer: something that takes an argument and returns a printer object.
        replace: If True, replace an existing registered printer. If False,
            duplicate printer registration throws an exception.

    Returns:
        Nothing.
    """

    printer_name = _object_name(printer)
    if not printer_name:
        raise TypeError('Prettyprinter must have a name.')

    debugger = gdb.gala_get_current_debugger()
    subprinters = getattr(printer, 'subprinters', None)
    existing = [p for p in gdb.pretty_printers if _object_name(p) == printer_name]
    has_category = debugger.GetCategory(printer_name).IsValid()
    if existing or has_category:
        if replace:
            if has_category:
                debugger.DeleteCategory(printer_name)
            for registered in existing:
                _native_printers.pop(id(registered), None)
            gdb.pretty_printers[:] = [
                p for p in gdb.pretty_printers if _object_name(p) != printer_name]
        else:
            raise RuntimeError(
                'WARNING: A type category with name "%s" already exists.' %
                printer_name)
    if subprinters is not None:
        _native_printers[id(printer)] = printer
    gdb.pretty_printers.append(printer)
    if subprinters is None:
        return

    cat = debugger.CreateCategory(printer_name)
    cat.SetEnabled(True)

    # Add a pair of (summary, synthetic child provider) for each subprinter.
    for sp in subprinters:
        # First, find the right matching strategy.
        if hasattr(sp, 'gala_matching_function'):
            callback_name = _add_attribute_to_current_module('gala_type_cb',
                    _make_lldb_type_callback(sp.gala_matching_function))
            type_name_specifier = lldb.SBTypeNameSpecifier(
                    callback_name, lldb.eFormatterMatchCallback)
        elif hasattr(sp, 'regexp'):
            type_name_specifier = lldb.SBTypeNameSpecifier(sp.regexp, True)
        else:
            regexp = '^%s(<.+>)?(( )?&)?$' % sp.name
            type_name_specifier = lldb.SBTypeNameSpecifier(regexp, True)

        # Then get the right gdb callable for lldb to call.
        if hasattr(sp, 'gala_make_printer_function'):
          make_printer_function = sp.gala_make_printer_function
        else:
          make_printer_function = printer

        # And register everything with lldb, creating the actual summary
        # provider function and child provider class as wrappers around the
        # gdb prettyprinter object.
        summary_provider = lldb.SBTypeSummary.CreateWithFunctionName(
                _add_attribute_to_current_module('gala_summary',
                        _make_lldb_summary_function(make_printer_function)),
                _TYPE_OPTIONS)
        synth_provider = lldb.SBTypeSynthetic.CreateWithClassName(
                _add_attribute_to_current_module('gala_synth',
                        _make_child_provider_class(make_printer_function)),
                _TYPE_OPTIONS)
        cat.AddTypeSummary(type_name_specifier, summary_provider)
        cat.AddTypeSynthetic(type_name_specifier, synth_provider)
