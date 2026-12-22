"""No other way to send: the check that garminconnect has no function that sends an API request outside the hook
the Garmin path guard wraps (Client._run_request). garmin_paths.check_path_guard_hook() runs it at every start and
at build time. Standard library only; garminconnect is imported by the check itself.
"""

from __future__ import annotations

import inspect
import weakref


# The functions of garminconnect that may touch the session API calls are sent on: the one that makes it and
# the one hook the guard wraps. check_path_guard_hook() fails when any other function under
# garminconnect.client or garminconnect.api does (a new transport path would leave the guard, the method
# allowlist and the one-request accounting behind without a failing import).
SESSION_USERS = frozenset(
    {
        ("garminconnect.client", "Client.__init__"),
        ("garminconnect.client.transport", "ApiTransportMixin._run_request"),
        ("garminconnect.client", "Client._run_request"),
    }
)  # 0.3.2's layout
# `<receiver>.request(...)` calls that are the library's own guarded API (Client.request, which goes through
# _run_request), by the receiver's source text.
_GUARDED_RECEIVERS = frozenset({"self", "self.client"})
PATH_BYPASS_ERROR = (
    "launch: garminconnect has a function that sends a request outside Client._run_request "
    "({where}); the Garmin path guard does not see it and needs a look"
)


# {function: (its code, what _read_session_uses found)}: a server start asks twice about some 650 functions, and
# reading their source is most of that time. A function that is new or replaced is another key, and one whose
# __code__ was changed in place no longer matches, so both are read. Weak: a function that is gone leaves.
_READ: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()


def _session_uses(function):
    """_read_session_uses(function), read once per function and code object. A read that raises is not kept."""
    code = getattr(function, "__code__", None)
    if code is None:
        return _read_session_uses(function)
    known = _READ.get(function)
    if known is None or known[0] is not code:
        known = _READ[function] = (code, _read_session_uses(function))
    return known[1]


def _read_session_uses(function):
    """What `function`'s source does with a session: "_api_session" when it names that attribute, and
    "<receiver>.request" for each call of a `request` method on anything but the guarded receivers. [] for a
    function without Python source of its own (a builtin, a slot wrapper)."""
    import ast
    import textwrap

    try:
        tree = ast.parse(textwrap.dedent(inspect.getsource(function)))
    except TypeError:
        return []
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr == "_api_session":
            found.append("_api_session")
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "request"
            and ast.unparse(node.func.value) not in _GUARDED_RECEIVERS
        ):
            found.append(ast.unparse(node.func.value) + ".request")
    return found


def _library_functions(garminconnect):
    """Every function of the installed garminconnect that could send an API request: the module-level
    functions and the methods (of each class and its bases) of garminconnect, garminconnect.client,
    garminconnect.api and their submodules, each once, under this repository's own wrappers."""
    import sys
    import types

    seen, out = set(), []
    prefixes = (garminconnect.__name__ + ".client", garminconnect.__name__ + ".api")
    modules = [garminconnect] + [
        module
        for name, module in sorted(sys.modules.items())
        if module is not None and (name in prefixes or name.startswith(tuple(prefix + "." for prefix in prefixes)))
    ]

    def add(function):
        function = inspect.unwrap(function)
        # The library's own code only: a function this repository (or a test) put on one of its classes is
        # not what a library upgrade brings.
        if (
            isinstance(function, types.FunctionType)
            and (function.__module__ or "").startswith(garminconnect.__name__)
            and id(function) not in seen
        ):
            seen.add(id(function))
            out.append(function)

    for module in modules:
        for value in list(vars(module).values()):
            if isinstance(value, type) and (value.__module__ or "").startswith(garminconnect.__name__):
                for klass in value.__mro__[:-1]:
                    for member in list(vars(klass).values()):
                        member = getattr(member, "__func__", member)  # staticmethod, classmethod
                        member = getattr(member, "fget", member) or member  # property
                        if callable(member):
                            add(member)
            elif isinstance(value, types.FunctionType):
                add(value)
    return out


def check_no_other_transport():
    """RuntimeError (PATH_BYPASS_ERROR, naming the function) when a function of the installed garminconnect
    other than SESSION_USERS names `_api_session` or calls a session's `request` itself."""
    import garminconnect

    for function in _library_functions(garminconnect):
        where = (function.__module__, function.__qualname__)
        if where in SESSION_USERS:
            continue
        uses = _session_uses(function)
        if uses:
            raise RuntimeError(PATH_BYPASS_ERROR.format(where=f"{where[0]}:{where[1]} uses {uses[0]}"))
