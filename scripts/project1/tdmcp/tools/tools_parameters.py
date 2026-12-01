"""Parameter tools — get/set parameters, pulse, custom parameters, get_help."""

import json
import re
from fnmatch import fnmatch

from constants import MUTATING, READ_ONLY, error_result
from registry import TOOL_REGISTRY

# ---------------------------------------------------------------------------
# Module-level state
# ---------------------------------------------------------------------------

_par_help_cache = None
_menu_values_cache = None

# Feature-config fallback notes (issue #23). Convention: when a *feature*
# config read degrades to a default, record it here — once per key — so
# project_info can surface it (configNotes) and the Configstatus display par
# shows it in the TD UI. Fail-closed security defaults stay silent.
_config_notes = {}


def note_config_fallback(key: str, msg: str, server=None) -> None:
    """Record a feature-config fallback once per key; mirror to Configstatus."""
    if key in _config_notes:
        return
    _config_notes[key] = msg
    if server is not None:
        try:
            par = getattr(server.ownerComp.par, 'Configstatus', None)
            if par is not None:
                par.val = '; '.join(_config_notes.values())
        except Exception:
            pass


def get_config_notes() -> dict:
    """Snapshot of recorded fallback notes ({} when everything loaded clean)."""
    return dict(_config_notes)

TUPLET_SUFFIXES = {
    'XY': ['x', 'y'],
    'XYZ': ['x', 'y', 'z'],
    'XYZW': ['x', 'y', 'z', 'w'],
    'UV': ['u', 'v'],
    'UVW': ['u', 'v', 'w'],
    'RGB': ['r', 'g', 'b'],
    'RGBA': ['r', 'g', 'b', 'a'],
}

_CUSTOM_TYPE_MAP = {
    'float': 'appendFloat', 'int': 'appendInt',
    'str': 'appendStr', 'toggle': 'appendToggle',
    'menu': 'appendMenu', 'pulse': 'appendPulse',
    'header': 'appendHeader',
    'op': 'appendOP', 'comp': 'appendCOMP',
    'top': 'appendTOP', 'chop': 'appendCHOP',
    'sop': 'appendSOP', 'dat': 'appendDAT',
    'mat': 'appendMAT', 'file': 'appendFile',
    'folder': 'appendFolder', 'xy': 'appendXY',
    'xyz': 'appendXYZ', 'xyzw': 'appendXYZW',
    'rgb': 'appendRGB', 'rgba': 'appendRGBA',
}

# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------

GET_PARAMETERS = {
    "name": "get_parameters",
    "description": "Get parameter values from one or more operators. Single-operator mode: provide `path`. Returns non-default params by default; use `names` for specific params, `pattern` for glob matching, `include_defaults` for all. Response includes `sequences` with current block counts. Batch mode: provide `parent_path` + `batch` dict of {opName: {names?, pattern?, include_defaults?, include_menus?}} to fetch from multiple operators in one call; per-op filters override top-level defaults. Search mode: use `search` dict to find parameters matching criteria across children of `path`.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "Full operator path (e.g., '/project1/noise1'). In search mode, this is the root to scan from. Not needed in batch mode.",
            },
            "names": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Specific parameter names to retrieve",
            },
            "pattern": {
                "type": "string",
                "description": "Glob pattern to filter parameter names (e.g., 'resolution*')",
            },
            "include_defaults": {
                "type": "boolean",
                "default": False,
                "description": "Include parameters at their default values",
            },
            "include_menus": {
                "type": "boolean",
                "default": False,
                "description": "Include menuNames and menuLabels for Menu-type parameters (live from operator)",
            },
            "parent_path": {
                "type": "string",
                "description": "Batch mode: parent COMP path. Operator names in `batch` are resolved as children of this path.",
            },
            "batch": {
                "type": "object",
                "description": "Batch mode: fetch parameters from multiple operators in one call. Keys are operator names (children of parent_path), values are filter dicts {names?, pattern?, include_defaults?, include_menus?}. Empty {} per op uses top-level filter args. Example: {'noise1': {}, 'level1': {'pattern': '*opacity*'}}",
            },
            "search": {
                "type": "object",
                "description": "Search mode: find parameters matching criteria across children of `path`. Returns matching params with operator paths.",
                "properties": {
                    "value": {
                        "type": "string",
                        "description": "Glob pattern matched against str(evaluated value). E.g. '*myOp*', '1920'",
                    },
                    "name": {
                        "type": "string",
                        "description": "Glob pattern for parameter names. E.g. 'res*', 'file'",
                    },
                    "expr": {
                        "type": "string",
                        "description": "Glob pattern for expressions. E.g. '*absTime*', '*/project1/*' to find absolute paths",
                    },
                    "op_type": {
                        "type": "string",
                        "description": "Only scan operators of this type. E.g. 'noiseTOP'",
                    },
                    "depth": {
                        "type": "integer",
                        "default": 1,
                        "description": "Max recursion depth for child scan (default 1)",
                    },
                    "limit": {
                        "type": "integer",
                        "default": 100,
                        "description": "Max results to return (default 100)",
                    },
                    "include_defaults": {
                        "type": "boolean",
                        "default": False,
                        "description": "Include parameters at their default values",
                    },
                },
            },
        },
    },
    "annotations": READ_ONLY,
}

SET_PARAMETERS = {
    "name": "set_parameters",
    "description": "Set parameter values on one or more operators. Call get_help first to verify parameter names — TD uses unpredictable abbreviations (e.g., resolutionw not width). Single-operator mode: provide `path` + `values` dict. Use {'expr': '...'} for expressions, {'reset': true} to restore a parameter's default, {'unbind': true} to freeze the current value and drop its expr/bind. Sequence parameters start with 1 block — setting a higher-index value (e.g., `const5name`) auto-expands numBlocks; set `sequences` explicitly to adjust block counts up front. Batch mode: provide `parent_path` + `batch` dict of {opName: {param: value}} to set parameters on multiple operators in one call.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "Full operator path (e.g., '/project1/noise1'). Not needed in batch mode.",
            },
            "values": {
                "type": "object",
                "description": "Parameter values to set. Use {'expr': '...'} for an expression, {'reset': true} to restore the default (clears any expr/bind), {'unbind': true} to drop an expr/bind while keeping the current value as a constant. Examples: {'resolutionw': 1920}, {'tx': {'expr': 'absTime.seconds'}}, {'tx': {'reset': true}}",
            },
            "sequences": {
                "type": "object",
                "description": "Set sequence numBlocks. Keys are sequence names, values are block counts. Example: {'createattribs': 3, 'vec4const': 2}",
            },
            "parent_path": {
                "type": "string",
                "description": "Batch mode: parent COMP path. Operator names in `batch` are resolved as children of this path.",
            },
            "batch": {
                "type": "object",
                "description": "Batch mode: set parameters on multiple operators in one call. Keys are operator names (children of parent_path), values are {param: value} dicts. Example: {'noise1': {'resolutionw': 1920}, 'level1': {'opacity': 0.5}}",
            },
        },
    },
    "annotations": MUTATING,
}

PULSE_PARAMETER = {
    "name": "pulse_parameter",
    "description": "Pulse a pulse-type parameter on an operator. Essential for triggering actions like reinitextensions, initializepulse, startpulse, cook, etc.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "Full operator path (e.g., '/project1/myComp')",
            },
            "parameter": {
                "type": "string",
                "description": "Parameter name to pulse (e.g., 'reinitextensions', 'initializepulse')",
            },
        },
        "required": ["path", "parameter"],
    },
    "annotations": MUTATING,
}

EDIT_CUSTOM_PARAMETERS = {
    "name": "edit_custom_parameters",
    "description": "Add, edit, delete, sort, and rename custom parameters on a COMP. All operations are optional \u2014 combine as needed in one call. Supports types: Float, Int, Str, Toggle, Menu, Pulse, Header, OP, COMP, TOP, CHOP, SOP, DAT, MAT, File, Folder, XY, XYZ, XYZW, RGB, RGBA.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "Full path to a COMP operator",
            },
            "page": {
                "type": "string",
                "description": "Custom parameter page name (found or created)",
            },
            "add": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string", "description": "Parameter name (e.g., 'Speed')"},
                        "type": {"type": "string", "description": "Parameter type: Float, Int, Str, Toggle, Menu, Pulse, Header, OP, COMP, TOP, CHOP, SOP, DAT, MAT, File, Folder, XY, XYZ, XYZW, RGB, RGBA"},
                        "label": {"type": "string", "description": "Display label (defaults to name)"},
                        "default": {"description": "Default value"},
                        "min": {"type": "number", "description": "Minimum value (Float/Int only)"},
                        "max": {"type": "number", "description": "Maximum value (Float/Int only)"},
                        "clampMin": {"type": "boolean", "description": "Clamp at minimum (default: true when min is set)"},
                        "clampMax": {"type": "boolean", "description": "Clamp at maximum (default: true when max is set)"},
                        "normMin": {"type": "number", "description": "Slider range minimum (Float/Int only)"},
                        "normMax": {"type": "number", "description": "Slider range maximum (Float/Int only)"},
                        "menuNames": {"type": "array", "items": {"type": "string"}, "description": "Menu option values (Menu type only)"},
                        "menuLabels": {"type": "array", "items": {"type": "string"}, "description": "Menu option labels (Menu type only)"},
                        "size": {"type": "integer", "description": "Number of values (Float/Int, default 1)"},
                        "section": {"type": "boolean", "description": "Start a new section before this parameter"},
                    },
                    "required": ["name", "type"],
                },
                "description": "Parameters to add to the page",
            },
            "edit": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string", "description": "Existing parameter name to modify"},
                        "label": {"type": "string", "description": "New display label"},
                        "default": {"description": "New default value"},
                        "min": {"type": "number"},
                        "max": {"type": "number"},
                        "clampMin": {"type": "boolean"},
                        "clampMax": {"type": "boolean"},
                        "normMin": {"type": "number"},
                        "normMax": {"type": "number"},
                        "menuNames": {"type": "array", "items": {"type": "string"}},
                        "menuLabels": {"type": "array", "items": {"type": "string"}},
                        "section": {"type": "boolean", "description": "Start a new section before this parameter"},
                    },
                    "required": ["name"],
                },
                "description": "Existing parameters to modify",
            },
            "delete": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Parameter names to delete (must be custom)",
            },
            "sort": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Parameter names in desired order (on the page)",
            },
            "rename": {
                "type": "string",
                "description": "Rename the page to this name",
            },
            "delete_page": {
                "type": "boolean",
                "description": "Delete the entire page and all its parameters",
            },
        },
        "required": ["path", "page"],
    },
    "annotations": MUTATING,
}

GET_HELP = {
    "name": "get_help",
    "description": "Look up parameter names, types, and menu options for operator types. IMPORTANT: Call this before setting parameters \u2014 TD abbreviates unpredictably and guessing causes silent failures. Batch multiple types per call. Use pattern to filter results. Also lists operator types by family. Only use verbose=true when you need descriptions.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "types": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Operator types to look up (e.g., ['noiseTOP', 'lfoCHOP'])",
            },
            "pattern": {
                "type": "string",
                "description": "Comma-separated filter for parameter names (e.g., 'tx,ty,resolution'). Supports wildcards (e.g., 't*,res*')",
            },
            "family": {
                "type": "string",
                "description": "List all operator types in a family (e.g., 'TOP', 'CHOP', 'SOP', 'DAT', 'COMP', 'MAT'). Use without 'types' to browse available operators",
            },
            "verbose": {
                "type": "boolean",
                "default": False,
                "description": "Include parameter descriptions. Default compact mode returns only names, types, labels, and menus.",
            },
        },
    },
    "annotations": READ_ONLY,
}

# ---------------------------------------------------------------------------
# Handlers
# ---------------------------------------------------------------------------


def handle_get_parameters(args: dict, server) -> dict:
    batch = args.get("batch")
    if batch:
        return _batch_get_parameters(
            args.get("parent_path", ""),
            batch,
            default_names=args.get("names"),
            default_pattern=args.get("pattern"),
            default_include_defaults=args.get("include_defaults", False),
            default_include_menus=args.get("include_menus", False),
        )
    search = args.get("search")
    if search:
        return _search_parameters(args.get("path", "/"), search)
    path = args.get("path")
    if not path:
        return error_result("Provide 'path', 'parent_path'+'batch', or 'search' to get parameters", code="invalid_argument")
    return _get_parameters(
        path,
        names=args.get("names"),
        pattern=args.get("pattern"),
        include_defaults=args.get("include_defaults", False),
        include_menus=args.get("include_menus", False),
    )


def handle_set_parameters(args: dict, server) -> dict:
    batch = args.get("batch")
    if batch:
        return _batch_set_parameters(
            args.get("parent_path", ""),
            batch,
        )
    values = args.get("values")
    sequences = args.get("sequences")
    if values or sequences:
        return _set_parameters(
            args.get("path", ""),
            values or {},
            sequences=sequences,
        )
    return error_result("Provide 'values', 'sequences', or 'parent_path'+'batch' to set parameters", code="invalid_argument")


def handle_pulse_parameter(args: dict, server) -> dict:
    return _pulse_parameter(
        args.get("path", ""),
        args.get("parameter", ""),
    )


def handle_edit_custom_parameters(args: dict, server) -> dict:
    return _edit_custom_parameters(
        args.get("path", ""),
        args.get("page", ""),
        add=args.get("add"),
        edit=args.get("edit"),
        delete=args.get("delete"),
        sort=args.get("sort"),
        rename=args.get("rename"),
        delete_page=args.get("delete_page", False),
    )


def handle_get_help(args: dict, server) -> dict:
    return _get_help(
        types=args.get("types"),
        pattern=args.get("pattern"),
        family=args.get("family"),
        verbose=args.get("verbose", False),
        server=server,
    )


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _get_parameters(path, names=None, pattern=None, include_defaults=False,
                     include_menus=False):
    try:
        target = op(path)
        if not target:
            return error_result(
                f"Operator not found: {path}",
                code="operator_not_found",
                path=path,
            )

        result = {}
        seen_seqs = {}
        for p in target.pars():
            if p.page is None:
                continue
            # Track sequences for block count reporting
            if p.sequence and p.sequence.owner == target:
                seq_name = p.sequence.name
                if seq_name not in seen_seqs:
                    seen_seqs[seq_name] = p.sequence.numBlocks
            if names and p.name not in names:
                continue
            if pattern and not fnmatch(p.name, pattern):
                continue
            if not include_defaults and p.val == p.default and not p.expr:
                continue
            par_info = {"value": p.eval(), "default": p.default, "page": p.page.name}
            if p.expr:
                par_info["expr"] = p.expr
            if str(p.mode) != "ParMode.CONSTANT":
                par_info["mode"] = str(p.mode)
            if not p.enable:
                par_info["enable"] = False
            if p.readOnly:
                par_info["readOnly"] = True
            if include_menus and hasattr(p, 'menuNames') and p.menuNames:
                par_info["menuNames"] = list(p.menuNames)
                if hasattr(p, 'menuLabels') and p.menuLabels:
                    par_info["menuLabels"] = list(p.menuLabels)
            result[p.name] = par_info
        resp = {"path": path, "parameters": result, "count": len(result)}
        if seen_seqs:
            resp["sequences"] = seen_seqs
        return resp
    except Exception as e:
        return error_result(str(e), code="internal_error")


def _search_parameters(root_path, search):
    """Search for parameters matching criteria across children of a COMP."""
    try:
        root = op(root_path)
        if not root:
            return error_result(f"Root not found: {root_path}", code="operator_not_found", path=root_path)

        depth = search.get("depth", 1)
        limit = search.get("limit", 100)
        include_defaults = search.get("include_defaults", False)
        val_pat = search.get("value")
        name_pat = search.get("name")
        expr_pat = search.get("expr")
        op_type = search.get("op_type")

        results = []
        scanned = 0
        for child in root.findChildren(maxDepth=depth):
            if op_type and child.OPType != op_type:
                continue
            scanned += 1
            for p in child.pars():
                if p.page is None:
                    continue
                if not include_defaults and p.val == p.default and not p.expr:
                    continue
                if name_pat and not fnmatch(p.name, name_pat):
                    continue
                if expr_pat:
                    if not p.expr or not fnmatch(p.expr, expr_pat):
                        continue
                if val_pat:
                    if not fnmatch(str(p.eval()), val_pat):
                        continue

                entry = {
                    "op": child.path,
                    "type": child.OPType,
                    "par": p.name,
                    "value": p.eval(),
                }
                if p.expr:
                    entry["expr"] = p.expr
                if not p.enable:
                    entry["enable"] = False
                if p.readOnly:
                    entry["readOnly"] = True
                results.append(entry)
                if len(results) >= limit:
                    break
            if len(results) >= limit:
                break

        resp = {
            "root": root_path,
            "results": results,
            "count": len(results),
            "scanned_ops": scanned,
        }
        if len(results) >= limit:
            resp["truncated"] = True
        return resp
    except Exception as e:
        return error_result(str(e), code="internal_error")


def _batch_get_parameters(parent_path, batch, default_names=None, default_pattern=None,
                           default_include_defaults=False, default_include_menus=False):
    """Get parameters from multiple operators under a parent COMP in one call."""
    try:
        parent_op = op(parent_path)
        if not parent_op:
            return error_result(
                f"Parent not found: {parent_path}",
                code="operator_not_found",
                path=parent_path,
            )

        if isinstance(batch, str):
            batch = json.loads(batch)

        results = {}
        for op_name, filters in batch.items():
            target = parent_op.op(op_name)
            if not target:
                results[op_name] = error_result("Not found", code="operator_not_found", path=op_name)
                continue

            filters = filters or {}
            results[op_name] = _get_parameters(
                target.path,
                names=filters.get("names", default_names),
                pattern=filters.get("pattern", default_pattern),
                include_defaults=filters.get("include_defaults", default_include_defaults),
                include_menus=filters.get("include_menus", default_include_menus),
            )

        return {"parent_path": parent_path, "results": results, "count": len(results)}
    except Exception as e:
        return error_result(str(e), code="internal_error")


def _batch_set_parameters(parent_path: str, batch) -> dict:
    """Set parameters on multiple operators under a parent COMP in one call."""
    try:
        parent_op = op(parent_path)
        if not parent_op:
            return error_result(
                f"Parent not found: {parent_path}",
                code="operator_not_found",
                path=parent_path,
            )

        if isinstance(batch, str):
            batch = json.loads(batch)

        results = []
        for op_name, params in batch.items():
            target = parent_op.op(op_name)
            if not target:
                results.append({"op": op_name, **error_result(
                    "Not found", code="operator_not_found", path=op_name)})
                continue

            set_params = []
            skipped = []
            failure = None
            for name, val in params.items():
                outcome = _apply_param(target, name, val)
                if "error" in outcome:
                    failure = outcome
                    break
                if "skip" in outcome:
                    skipped.append(outcome["skip"])
                else:
                    set_params.append(outcome["set"])

            entry = {"op": op_name}
            if set_params:
                entry["set"] = set_params
            if skipped:
                entry["skipped"] = skipped
            if failure:
                entry.update(failure)
            results.append(entry)

        # Any per-op error (op not found, or a failed parameter apply) makes the
        # batch a partial failure — don't report success over a broken result.
        success = not any("error" in entry for entry in results)
        return {"success": success, "parent_path": parent_path, "results": results, "count": len(results)}
    except Exception as e:
        return error_result(str(e), code="internal_error")


_SEQ_PAR_RE = re.compile(r'^([a-zA-Z]+?)(\d+)(.+)$')


def _ensure_seq_block(target, par_name: str) -> bool:
    """Auto-expand a sequence if par_name refers to a block that doesn't exist yet.

    Sequence parameters follow the pattern ``prefix<N>suffix`` (e.g. ``const3name``,
    ``vec4valuex``).  If block *N* doesn't exist but block 0 does, expand the
    sequence's ``numBlocks`` so block *N* becomes available.

    Returns True if the parameter exists (or was successfully created).
    """
    if hasattr(target.par, par_name):
        return True

    m = _SEQ_PAR_RE.match(par_name)
    if not m:
        return False

    prefix, idx_str, suffix = m.groups()
    idx = int(idx_str)

    # Block 0 must exist – it proves this is a real sequence
    base_name = prefix + '0' + suffix
    if not hasattr(target.par, base_name):
        return False

    base_par = getattr(target.par, base_name)
    seq = base_par.sequence
    if seq is None:
        return False

    if seq.numBlocks <= idx:
        seq.numBlocks = idx + 1

    return hasattr(target.par, par_name)


def _menu_value_error(par, val) -> "dict | None":
    """Return a structured error dict for an invalid strict-Menu selection, else None.

    TD silently coerces an unknown Menu value to index 0 (no exception raised),
    so an invalid value would otherwise be reported as a successful set. StrMenu
    parameters accept free-form strings, so only strict Menu pars are validated.
    The returned dict carries the valid values inline (issue #24) so the agent can
    correct itself without a round-trip through get_help.
    """
    if not isinstance(val, str) or par.style != 'Menu':
        return None
    names = par.menuNames
    if names and val not in names:
        valid = list(names)
        return error_result(
            f"invalid menu value '{val}' for '{par.name}' — valid: {valid}",
            code="invalid_menu_value",
            parameter=par.name,
            valid_values=valid,
        )
    return None


def _apply_param(target, name: str, val) -> dict:
    """Apply one parameter set. Returns exactly one of:
      {"set": {...}}                 — applied (record for the response)
      {"skip": {...}}                — read-only/disabled, intentionally not set
      {"error": "...", "details"?}   — parameter not found, or invalid menu value
    Shared by single + batch set so the two paths can't diverge.
    """
    if not hasattr(target.par, name) and not _ensure_seq_block(target, name):
        return error_result(
            f"Parameter not found: {name}",
            code="parameter_not_found",
            parameter=name,
        )
    par = getattr(target.par, name)
    if par.readOnly:
        return {"skip": {"name": name, "reason": "readOnly"}}
    if not par.enable:
        return {"skip": {"name": name, "reason": "disabled"}}
    if isinstance(val, dict):
        if val.get("reset"):
            # Restore default + clear any expr/bind/export (single native call).
            par.reset()
            return {"set": {"name": name, "reset": True, "value": par.eval()}}
        if val.get("unbind"):
            # Drop expr/bind but keep the current value: freeze eval, clear the
            # driving strings, then force CONSTANT last (setattr alone only clears
            # EXPRESSION, not BIND). type(par.mode) avoids importing ParMode.
            frozen = par.eval()
            par.expr = ""
            par.bindExpr = ""
            par.val = frozen
            par.mode = type(par.mode).CONSTANT
            return {"set": {"name": name, "unbind": True, "value": frozen}}
        if "expr" in val:
            par.expr = val["expr"]
            return {"set": {"name": name, "expr": val["expr"]}}
        if "value" in val:
            err = _menu_value_error(par, val["value"])
            if err:
                return err
            setattr(target.par, name, val["value"])
            return {"set": {"name": name, "value": val["value"]}}
        setattr(target.par, name, val)
        return {"set": {"name": name, "value": str(val)}}
    err = _menu_value_error(par, val)
    if err:
        return err
    setattr(target.par, name, val)
    return {"set": {"name": name, "value": val}}


def _set_parameters(path: str, parameters, sequences=None) -> dict:
    try:
        target = op(path)
        if not target:
            return error_result(
                f"Operator not found: {path}",
                code="operator_not_found",
                path=path,
            )

        if isinstance(parameters, str):
            parameters = json.loads(parameters)

        # Set sequence numBlocks first so blocks exist before setting values
        seq_results = []
        if sequences:
            for seq_name, num_blocks in sequences.items():
                # Find the sequence via its owner par (sequence proxy objects share id())
                seq_obj = None
                for p in target.pars():
                    if p.sequence and p.sequence.owner == target and p.sequence.name == seq_name:
                        seq_obj = p.sequence
                        break
                if seq_obj is None:
                    return error_result(f"Sequence not found: {seq_name} on {path}. Use get_help to check sequence parameter names.", code="not_found", sequence=seq_name, path=path)
                old_count = seq_obj.numBlocks
                seq_obj.numBlocks = num_blocks
                seq_results.append({"name": seq_name, "numBlocks": num_blocks, "was": old_count})

        set_params = []
        expanded = []
        skipped = []
        for name, val in parameters.items():
            existed = hasattr(target.par, name)
            outcome = _apply_param(target, name, val)
            if "error" in outcome:
                # The operator was already mutated by the params (and sequence
                # resizes) that landed before this one — keep that record in
                # the error response so the partial work stays inspectable.
                partial = {**outcome, "path": path}
                if set_params:
                    partial["set"] = set_params
                if skipped:
                    partial["skipped"] = skipped
                if seq_results:
                    partial["sequences"] = seq_results
                return partial
            if "skip" in outcome:
                skipped.append(outcome["skip"])
                continue
            set_params.append(outcome["set"])
            if not existed:
                expanded.append(name)
        result = {"success": True, "path": path, "set": set_params}
        if skipped:
            result["skipped"] = skipped
        if expanded:
            result["expanded_sequences"] = expanded
        if seq_results:
            result["sequences"] = seq_results
        return result
    except Exception as e:
        return error_result(str(e), code="internal_error")


def _par_help_path():
    """Full path to TDParameterHelp.json in the TD install's Config dir.

    Use app.configFolder — Config is directly under installFolder on Windows
    but inside the bundle on macOS (Contents/Resources/tfs/Config), so the
    hand-built join only worked on Windows. Fall back to the Windows shape
    for TD builds without the property.
    """
    import os
    config = getattr(app, 'configFolder', None)
    if not config:
        config = os.path.join(app.installFolder, 'Config')
    return os.path.join(config, 'TDParameterHelp.json')


def _load_par_help():
    """Load and cache TDParameterHelp.json from TD install directory."""
    global _par_help_cache
    if _par_help_cache is not None:
        return _par_help_cache
    import os
    path = _par_help_path()
    if not os.path.exists(path):
        return None
    with open(path) as f:
        _par_help_cache = json.load(f)
    return _par_help_cache


def _load_menu_values(server=None):
    """Load and cache the menu_values DAT (the menu_values.json catalog).

    Resolve the DAT relative to the server comp (e.g. .../tdmcp/menu_values),
    falling back to the legacy absolute /MCPServer/MenuValues. The hardcoded
    /MCPServer path returned {} on any comp not named that — which is every
    standard install — so the catalog (and menu enrichment) silently never loaded.
    """
    global _menu_values_cache
    if _menu_values_cache is not None:
        return _menu_values_cache
    dat = None
    if server is not None:
        try:
            dat = server.ownerComp.op('menu_values')
        except Exception:
            dat = None
    if dat is None:
        dat = op('/MCPServer/MenuValues')
    if dat is None or not dat.text:
        # The canonical silent-degrade case (issue #23): get_help still works,
        # menu enrichment just vanishes — so say what happened.
        note_config_fallback(
            'menu_values',
            'menu catalog missing/empty — get_help menu values disabled',
            server)
        return {}
    _menu_values_cache = json.loads(dat.text)
    return _menu_values_cache


def _par_matches_filter(par_name, pattern):
    """Check if parameter name matches comma-separated filter with wildcard support."""
    tokens = [t.strip() for t in pattern.split(',') if t.strip()]
    for token in tokens:
        if '*' in token or '?' in token:
            if fnmatch(par_name, token):
                return True
        elif token.lower() in par_name.lower():
            return True
    return False


def _tuplet_type(name: str, components: list, fallback: str) -> str:
    """The tuplet type whose suffixes are exactly these components' ('XYZ' for
    sizex/sizey/sizez), else `fallback`."""
    suffixes = [c[len(name):] if c.startswith(name) else None for c in components]
    for par_type, known in TUPLET_SUFFIXES.items():
        if suffixes == known:
            return par_type
    return fallback


def _build_par_help(name: str, par: dict, op_menus: dict, verbose: bool,
                    op_tuplets: "dict | None" = None, live: "list | None" = None) -> dict:
    """Help entry for one parameter: label/type, menu names, tuplet components.

    The bundled TDParameterHelp.json supplies labels and summaries. Menu
    entries and tuplet components come from the catalog extracted from the
    running build wherever it has them, because the JSON lags: it typed
    levelTOP's clampinput a Toggle after it became a three-entry menu, and
    types most vectors 'XYZW' whatever their size (TouchDesigner/TDMCP#13).
    `op_tuplets` is None when the catalog predates tuplet extraction; the
    components are then derived from the type, as before. `live` is the
    catalog's [style, label] for this parameter when the catalog was extracted
    from the running build: the style then replaces the JSON's type, which
    differed for 711 of 15,661 parameters on 2025.33230."""
    par = dict(par)
    if live:
        style = live[0]
        if style and style != 'None':
            par["parType"] = style
        if not par.get("label") and len(live) > 1:
            par["label"] = live[1]
    par_info = {"label": par.get("label", ""), "parType": par.get("parType", "")}
    if verbose:
        summary = par.get("summary", "")
        if summary:
            first_line = summary.split('\n')[0].strip()
            if len(first_line) > 120:
                first_line = first_line[:117] + '...'
            par_info["summary"] = first_line
    par_type = par.get("parType", "")
    is_menu = par_type in ("Menu", "StrMenu")
    menu_names = par.get("menuNames")
    if name in op_menus:
        # The extractor keeps only real menus (it drops sized parameters and
        # on/off toggles), so a name here is a menu in the running build
        # whatever the JSON calls it, and its entries are the current ones.
        par_info["menuNames"] = op_menus[name]
        if menu_names == op_menus[name] and par.get("menuLabels"):
            par_info["menuLabels"] = par["menuLabels"]
        if not is_menu:
            par_info["parType"] = "Menu"
        return par_info
    if menu_names:
        par_info["menuNames"] = menu_names
        menu_labels = par.get("menuLabels")
        if menu_labels:
            par_info["menuLabels"] = menu_labels
    if op_tuplets is not None:
        components = op_tuplets.get(name)
        if components:
            par_info["components"] = list(components)
            par_info["parType"] = _tuplet_type(name, components, par_type)
        return par_info
    suffixes = TUPLET_SUFFIXES.get(par_type)
    if suffixes:
        par_info["components"] = [name + s for s in suffixes]
        par_info["componentsDerived"] = True
    return par_info


# Present on every operator, set by nothing: the parameter dialog's page index.
_PSEUDO_PARS = {'pageindex'}


def _live_par_names(json_pars: dict, op_pars: dict) -> list:
    """The parameters to list when the catalog knows what the operator really
    has: the JSON's that exist, in its order, then those the JSON omits.
    A Common-page parameter the JSON omits stays out, as it always has."""
    names = [n for n in json_pars if n in op_pars]
    names += [n for n, v in op_pars.items()
              if n not in json_pars and n not in _PSEUDO_PARS and not (len(v) > 2 and v[2])]
    return names


def _help_for_type(op_type: str, help_data: dict, op_menus: dict, pattern, verbose: bool,
                   op_tuplets: "dict | None" = None, op_pars: "dict | None" = None) -> "dict | None":
    """Full help entry for one operator type, or None when the type is unknown.

    `op_pars` is the catalog's record of the operator's real parameters, given
    only when the catalog comes from the running build. With it, a parameter
    the JSON lists but the operator lacks is dropped, one it omits is added,
    and each type is the operator's own."""
    for family_name, family_ops in help_data.items():
        if op_type not in family_ops:
            continue
        entry = family_ops[op_type]
        json_pars = entry.get('parameters', {})
        names = _live_par_names(json_pars, op_pars) if op_pars else list(json_pars)
        filtered_pars = {
            name: _build_par_help(name, json_pars.get(name, {}), op_menus, verbose, op_tuplets,
                                  op_pars.get(name) if op_pars else None)
            for name in names
            if not pattern or _par_matches_filter(name, pattern)
        }
        op_result = {
            "opType": op_type,
            "family": family_name.rstrip('s'),
            "label": entry.get("label", ""),
            "parameters": filtered_pars,
            "count": len(filtered_pars),
        }
        if verbose:
            op_result["summary"] = entry.get("summary", "")
        return op_result
    return None


def _help_family_listing(help_data: dict, family: str) -> dict:
    """Family mode of get_help: list the operator types in one family."""
    family_key = family + 's' if not family.endswith('s') else family
    for key in help_data:
        if key.lower() == family_key.lower():
            op_types = sorted(help_data[key].keys())
            return {"family": family, "types": op_types, "count": len(op_types)}
    available = [k.rstrip('s') for k in help_data.keys()]
    return error_result(f"Family not found: {family}. Available: {', '.join(available)}", code="not_found", family=family)


def _get_help(types=None, pattern=None, family=None, verbose: bool = False, server=None) -> dict:
    """Look up parameter info from TDParameterHelp.json."""
    try:
        data = _load_par_help()
        if data is None:
            path = _par_help_path()
            note_config_fallback(
                'par_help', 'TDParameterHelp.json not found at ' + path, server)
            return error_result("TDParameterHelp.json not found at " + path, code="not_found", path=path)

        help_data = data.get('help', {})

        if family and not types:
            return _help_family_listing(help_data, family)

        if not types:
            families = {k.rstrip('s'): len(v) for k, v in help_data.items()}
            return {"families": families}

        # Type lookup mode
        menu_values = _load_menu_values(server)
        results = []
        op_menus = {}
        # None when the catalog has no tuplet section (extracted before 1.1.58):
        # components then fall back to being derived from the type.
        all_tuplets = menu_values.get("_tuplets")
        # The catalog's parameter list is the operator's own, but only for the
        # build it was extracted from. On any other build the JSON, which is
        # the running install's, stays the list and the catalog only enriches.
        running = str(getattr(app, "build", "") or "")
        stamp = (menu_values.get("_metadata") or {}).get("extractedFrom", "")
        all_pars = menu_values.get("_pars") if (running and running in stamp) else None
        derived = False
        for op_type in types:
            op_menus = menu_values.get(op_type, {})
            op_tuplets = None if all_tuplets is None else all_tuplets.get(op_type, {})
            op_pars = all_pars.get(op_type) if all_pars else None
            op_result = _help_for_type(op_type, help_data, op_menus, pattern, verbose,
                                       op_tuplets, op_pars)
            derived = derived or (op_result is not None and any(
                p.get("componentsDerived") for p in op_result["parameters"].values()))
            if op_result is None:
                results.append({"opType": op_type, **error_result(
                    "Not found", code="unknown_operator_type", op_type=op_type)})
            else:
                results.append(op_result)

        # Add menu value note if any Menu params lack menuNames
        has_blind_menus = any(
            p.get("parType") in ("Menu", "StrMenu") and "menuNames" not in p
            for r in results if "parameters" in r
            for p in r["parameters"].values()
        )
        response = {"results": results}
        if derived:
            response["componentsNote"] = (
                "Parameters marked componentsDerived list component names guessed from the "
                "parameter type; some may not exist. Check with get_parameters on a real operator.")
        if has_blind_menus:
            response["menuNote"] = "Some Menu parameters lack known values. Use get_parameters(path, include_menus=true) on an existing operator to fetch live menuNames."
        # Include menu_values.json version if menus were used; warn when the
        # catalog was extracted from a different TD build than the one running —
        # menu values may have drifted (re-extract via the menu_extraction comp).
        meta = menu_values.get("_metadata")
        if meta and op_menus:
            extracted_from = meta.get("extractedFrom", "unknown")
            response["menuDataVersion"] = extracted_from
            running = getattr(app, "build", "") or ""
            if running and running not in extracted_from:
                response["menuDataStale"] = (
                    f"Menu catalog extracted from {extracted_from}, but TD is running "
                    f"build {running} — menu values may be outdated."
                )
        return response
    except Exception as e:
        return error_result(str(e), code="internal_error")


def _pulse_parameter(path: str, parameter: str) -> dict:
    """Pulse a pulse-type parameter."""
    try:
        target = op(path)
        if not target:
            return error_result(
                f"Operator not found: {path}",
                code="operator_not_found",
                path=path,
            )

        par = getattr(target.par, parameter, None)
        if par is None:
            return error_result(f"Parameter not found: {parameter} on {path}", code="parameter_not_found", parameter=parameter, path=path)

        par.pulse()
        return {"success": True, "path": path, "parameter": parameter}
    except Exception as e:
        return error_result(str(e), code="internal_error")


def _validate_menu_fields(name: str, par_def: dict) -> "str | None":
    """Validate menuNames/menuLabels shape. Returns error string or None."""
    mn = par_def.get('menuNames') if 'menuNames' in par_def else None
    ml = par_def.get('menuLabels') if 'menuLabels' in par_def else None
    if 'menuNames' in par_def:
        if not isinstance(mn, list) or not all(isinstance(x, str) for x in mn):
            return f"{name}: menuNames must be a list of strings"
    if 'menuLabels' in par_def:
        if not isinstance(ml, list) or not all(isinstance(x, str) for x in ml):
            return f"{name}: menuLabels must be a list of strings"
    if isinstance(mn, list) and isinstance(ml, list) and len(mn) != len(ml):
        return f"{name}: menuNames and menuLabels length mismatch ({len(mn)} vs {len(ml)})"
    return None


def _validate_add_def(par_def) -> "str | None":
    """Pre-validate one add item. Returns error string or None."""
    if not isinstance(par_def, dict):
        return f"<unnamed>: add item must be an object"
    name = par_def.get('name', '')
    if not name:
        return "<unnamed>: name required"
    par_type_raw = par_def.get('type')
    if not par_type_raw:
        return f"{name}: type required"
    par_type = par_type_raw.lower()
    if par_type not in _CUSTOM_TYPE_MAP:
        supported = ', '.join(t.title() for t in _CUSTOM_TYPE_MAP)
        return f"{name}: unknown parameter type {par_type_raw!r} (supported: {supported})"
    if par_type == 'menu':
        err = _validate_menu_fields(name, par_def)
        if err:
            return err
    return None


def _par_on_page(par, page) -> bool:
    """True when the parameter's owning custom page is the requested one."""
    pg = getattr(par, 'page', None)
    return pg is not None and pg.name == page.name


def _validate_edit_def(par_def, target, page) -> "str | None":
    """Pre-validate one edit item against current target state."""
    if not isinstance(par_def, dict):
        return f"<unnamed>: edit item must be an object"
    name = par_def.get('name', '')
    if not name:
        return "<unnamed>: name required"
    par = getattr(target.par, name, None)
    if par is None:
        return f"{name}: parameter not found"
    if not par.isCustom:
        return f"{name}: cannot edit built-in parameter"
    if not _par_on_page(par, page):
        # Scope edits to the requested page — silently editing a par that
        # lives elsewhere hides a caller mistake (#33).
        return f"{name}: not on page {page.name!r} (on {getattr(par.page, 'name', '?')!r})"
    return _validate_menu_fields(name, par_def)


def _validate_delete_name(par_name, target, page) -> "str | None":
    """Pre-validate one delete name against current target state."""
    if not isinstance(par_name, str) or not par_name:
        return "<unnamed>: delete entry must be a non-empty string"
    par = getattr(target.par, par_name, None)
    if par is None:
        return f"{par_name}: parameter not found"
    if not par.isCustom:
        return f"{par_name}: cannot delete built-in parameter"
    if not _par_on_page(par, page):
        # A wrong/nonexistent page must never destroy a par on another page (#33).
        return f"{par_name}: not on page {page.name!r} (on {getattr(par.page, 'name', '?')!r})"
    return None


def _validate_sort_names(sort, page, add, delete) -> "list[str]":
    """Sort targets must live on the requested page after this call: an
    existing tuplet/par on the page, or a par the same call adds (#33)."""
    errors = []
    add_names = {d.get('name') for d in (add or [])
                 if isinstance(d, dict) and d.get('name')}
    doomed = set(delete or []) - add_names
    allowed = set(add_names)
    if page:
        for p in page.pars:
            allowed.add(p.name)
            tuplet = getattr(p, 'tupletName', None)
            if tuplet:
                allowed.add(tuplet)
    for nm in sort:
        if not isinstance(nm, str) or not nm:
            errors.append("<sort>: sort entries must be non-empty strings")
        elif nm in doomed:
            errors.append(f"{nm}: cannot sort a parameter this call deletes")
        elif nm not in allowed:
            errors.append(f"{nm}: sort target not found on page")
    return errors


def _validate_custom_edits(target, page, page_name: str, add, edit, delete, sort, rename) -> "list[str]":
    """Pre-validation pass for _edit_custom_parameters — collect every shape/
    state error before any TD mutation, so a bad batch rejects atomically.
    edit/delete/sort are scoped to the requested page (#33): the page must
    exist (or, for sort, be created by add in the same call) and every named
    parameter must belong to it."""
    errors = []
    if add:
        for par_def in add:
            err = _validate_add_def(par_def)
            if err:
                errors.append(err)
    if edit:
        if not page:
            errors.append(f"<page>: custom page not found: {page_name}")
        else:
            for par_def in edit:
                err = _validate_edit_def(par_def, target, page)
                if err:
                    errors.append(err)
    if delete:
        if not page:
            errors.append(f"<page>: custom page not found: {page_name}")
        else:
            for par_name in delete:
                err = _validate_delete_name(par_name, target, page)
                if err:
                    errors.append(err)
    # sort/rename require page to exist (or to be created via add)
    if (sort or rename) and not page and not add:
        errors.append(f"<page>: custom page not found: {page_name}")
    elif sort:
        errors.extend(_validate_sort_names(sort, page, add, delete))
    return errors


def _delete_custom_pars(target, names, failed: list) -> "list[str]":
    """Delete stage: destroy each named custom par; TD surprises go to failed."""
    deleted = []
    for par_name in names or []:
        try:
            par = getattr(target.par, par_name, None)
            if par is None:
                raise AttributeError(f"parameter {par_name!r} no longer exists")
            par.destroy()
            deleted.append(par_name)
        except Exception as e:
            failed.append({"name": par_name, "op": "delete", "error": str(e)})
    return deleted


def _add_one_custom_par(page, par_def: dict) -> dict:
    """Create one custom parameter (tuplet) on the page and configure it.
    Raises on TD-level failure — the add-stage loop records it in failed."""
    name = par_def.get('name', '')
    par_type_raw = par_def.get('type', 'Float')
    par_type = par_type_raw.lower()
    label = par_def.get('label', name)
    method = getattr(page, _CUSTOM_TYPE_MAP[par_type])
    kwargs = {'label': label}
    if par_type in ('float', 'int') and 'size' in par_def:
        kwargs['size'] = par_def['size']
    new_pars = method(name, **kwargs)
    for p in new_pars:
        if 'default' in par_def and par_type not in ('pulse', 'header'):
            p.default = par_def['default']
            p.val = par_def['default']
        if 'min' in par_def:
            p.min = par_def['min']
            p.clampMin = par_def.get('clampMin', True)
        if 'max' in par_def:
            p.max = par_def['max']
            p.clampMax = par_def.get('clampMax', True)
        if 'normMin' in par_def:
            p.normMin = par_def['normMin']
        if 'normMax' in par_def:
            p.normMax = par_def['normMax']
    if par_type == 'menu':
        if 'menuNames' in par_def:
            new_pars[0].menuNames = par_def['menuNames']
        if 'menuLabels' in par_def:
            new_pars[0].menuLabels = par_def['menuLabels']
    if par_def.get('section'):
        new_pars[0].startSection = True
    return {"name": name, "type": par_type_raw, "label": label}


def _add_custom_pars(page, add, failed: list) -> "list[dict]":
    """Add stage: create each par def on the page; failures don't abort the rest."""
    added = []
    for par_def in add or []:
        try:
            added.append(_add_one_custom_par(page, par_def))
        except Exception as e:
            failed.append({"name": par_def.get('name', ''), "op": "add", "error": str(e)})
    return added


# request key -> td.Par attribute, applied in this order when present
_EDITABLE_PAR_FIELDS = (
    ('label', 'label'), ('default', 'default'), ('value', 'val'),
    ('min', 'min'), ('max', 'max'), ('clampMin', 'clampMin'),
    ('clampMax', 'clampMax'), ('normMin', 'normMin'), ('normMax', 'normMax'),
    ('menuNames', 'menuNames'), ('menuLabels', 'menuLabels'),
    ('section', 'startSection'),
)


def _edit_custom_pars(target, edit, failed: list) -> "list[str]":
    """Edit stage: apply present fields per the _EDITABLE_PAR_FIELDS table."""
    edited = []
    for par_def in edit or []:
        par_name = par_def.get('name', '')
        try:
            par = getattr(target.par, par_name, None)
            if par is None:
                raise AttributeError(f"parameter {par_name!r} no longer exists")
            for key, attr in _EDITABLE_PAR_FIELDS:
                if key in par_def:
                    setattr(par, attr, par_def[key])
            edited.append(par_name)
        except Exception as e:
            failed.append({"name": par_name, "op": "edit", "error": str(e)})
    return edited


def _edit_custom_parameters(path: str, page_name: str, add=None, edit=None,
                            delete=None, sort=None, rename=None,
                            delete_page: bool = False) -> dict:
    """Add, edit, delete, sort, and rename custom parameters on a COMP.

    Atomicity model: a pre-validation pass walks `add`/`edit`/`delete` and
    rejects the whole call (with no TD mutations) if any item is malformed
    or references a missing/built-in parameter. Per-item try/except in the
    execution stages handles any TD-level surprises that slip past validation,
    reporting them in `failed` without aborting the rest of the batch.
    """
    try:
        target = op(path)
        if not target:
            return error_result(
                f"Operator not found: {path}",
                code="operator_not_found",
                path=path,
            )
        if target.family != "COMP":
            return error_result(f"Not a COMP operator: {path} (family={target.family})", code="wrong_operator_type", path=path, expected="COMP", actual=target.family)

        page = None
        for p in target.customPages:
            if p.name == page_name:
                page = p
                break

        if delete_page:
            if not page:
                return error_result(f"Custom page not found: {page_name}", code="not_found", page=page_name)
            page.destroy()
            return {
                "success": True, "path": path, "page": page_name,
                "deleted_page": True,
                "added": [], "edited": [], "deleted": [],
                "failed": [], "validation_errors": [],
            }

        validation_errors = _validate_custom_edits(
            target, page, page_name, add, edit, delete, sort, rename)
        if validation_errors:
            return {
                "success": False,
                "path": path,
                "page": page_name,
                "validation_errors": validation_errors,
                "added": [], "edited": [], "deleted": [], "failed": [],
            }

        failed = []
        # Delete first so names can be reused by add
        deleted = _delete_custom_pars(target, delete, failed)
        if add and not page:
            page = target.appendCustomPage(page_name)
        added = _add_custom_pars(page, add, failed)
        edited = _edit_custom_pars(target, edit, failed)

        result = {
            "path": path,
            "page": page_name,
            "added": added,
            "edited": edited,
            "deleted": deleted,
            "validation_errors": [],
        }

        if sort:
            try:
                page.sort(*sort)
                result["sorted"] = True
            except Exception as e:
                failed.append({"name": "<sort>", "op": "sort", "error": str(e)})

        if rename:
            try:
                page.name = rename
                result["page"] = rename
                result["renamed"] = rename
            except Exception as e:
                failed.append({"name": "<rename>", "op": "rename", "error": str(e)})

        result["failed"] = failed
        result["success"] = len(failed) == 0
        return result
    except Exception as e:
        return error_result(f"unexpected: {str(e)}", code="internal_error")


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------

TOOL_REGISTRY.register(GET_PARAMETERS, handle_get_parameters)
TOOL_REGISTRY.register(SET_PARAMETERS, handle_set_parameters)
TOOL_REGISTRY.register(PULSE_PARAMETER, handle_pulse_parameter)
TOOL_REGISTRY.register(EDIT_CUSTOM_PARAMETERS, handle_edit_custom_parameters)
TOOL_REGISTRY.register(GET_HELP, handle_get_help)
