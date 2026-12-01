"""execute_code tool — run Python code in TouchDesigner."""

import io
import json
import sys
import traceback

from constants import DANGEROUS
from registry import TOOL_REGISTRY

# -- Schema --

EXECUTE_CODE = {
    "name": "execute_code",
    "description": "Execute Python code in TouchDesigner. Supports multi-line code blocks. Globals: op(), ops(), td, project, root, parent, absTime, setattr, getattr, hasattr. Prefer dedicated tools when one fits — edit_operator (rename/copy/reposition/flags/color), delete_operator, reposition_operators (batch moves), edit_custom_parameters (custom pars), annotation (network boxes). Use execute_code only when no dedicated tool covers the action.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "code": {
                "type": "string",
                "description": "Python code to execute in TouchDesigner",
            }
        },
        "required": ["code"],
    },
    "annotations": DANGEROUS,
}

# -- Handler --


def _json_safe(v):
    """Coerce a value to something json-serializable, never raising.

    exec'd code can leave operator/Par objects bound at top level (and, after a
    destroy(), invalid ones whose str() itself raises), which would otherwise
    crash the server's json.dumps of the response. Fall back to repr.
    """
    try:
        json.dumps(v)
        return v
    except (TypeError, ValueError):
        pass
    try:
        return repr(v)
    except Exception:
        return "<unserializable>"


MAX_ECHO_VARS = 24
MAX_ECHO_CHARS = 200


def _echo_value(v):
    """Bound one echoed binding: json-safe, then truncated (#48).

    print() is the intentional return channel; the echo exists only so a
    forgotten binding is still discoverable, so it never needs to be complete.
    """
    safe = _json_safe(v)
    try:
        serialized = safe if isinstance(safe, str) else json.dumps(safe)
    except Exception:
        serialized = repr(safe)
    if len(serialized) > MAX_ECHO_CHARS:
        return serialized[:MAX_ECHO_CHARS] + "...<truncated>"
    return safe


def handle_execute_code(args: dict, server) -> dict:
    code = args.get("code") or args.get("command", "")
    buffer = io.StringIO()
    try:
        exec_ns = {
            'op': op, 'ops': ops, 'td': td, 'project': project,
            'root': root, 'parent': parent, 'me': server.ownerComp,
            'absTime': absTime, 'setattr': setattr, 'getattr': getattr,
            'hasattr': hasattr, '__builtins__': __builtins__,
        }
        builtin_keys = set(exec_ns.keys())

        # Parse before running, so a runtime failure can't chain the abandoned
        # eval probe's SyntaxError into its traceback (#47). A genuine syntax
        # error surfaces from the exec-mode compile, unchained.
        mode = "eval"
        try:
            codeobj = compile(code, "<execute_code>", "eval")
        except SyntaxError:
            mode = "exec"
        if mode == "exec":
            # Compiled outside the except block so a genuine syntax error
            # isn't chained onto the eval probe's ("During handling of...").
            codeobj = compile(code, "<execute_code>", "exec")

        old_stdout = sys.stdout
        sys.stdout = buffer
        try:
            if mode == "eval":
                result = eval(codeobj, exec_ns)
                resp = {"success": True, "result": _json_safe(result)}
            else:
                exec(codeobj, exec_ns)
                new_vars = {
                    k: v for k, v in exec_ns.items()
                    if k not in builtin_keys and not k.startswith('_')
                }
                resp = {
                    "success": True,
                    "variables": {
                        k: _echo_value(v)
                        for k, v in list(new_vars.items())[:MAX_ECHO_VARS]
                    },
                }
                if len(new_vars) > MAX_ECHO_VARS:
                    resp["variables_omitted"] = len(new_vars) - MAX_ECHO_VARS
            printed = buffer.getvalue()
            if printed:
                resp["output"] = printed
            return resp
        finally:
            sys.stdout = old_stdout

    except Exception as e:
        resp = {"success": False, "error": str(e), "traceback": traceback.format_exc()}
        printed = buffer.getvalue()
        if printed:
            resp["output"] = printed
        return resp


# -- Registration --

TOOL_REGISTRY.register(EXECUTE_CODE, handle_execute_code)
