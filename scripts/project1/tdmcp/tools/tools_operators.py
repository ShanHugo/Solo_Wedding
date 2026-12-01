"""Operator tools — list, info, connections, create, wire, search, build, edit, reposition."""

import json
from fnmatch import fnmatch

from constants import CREATING, DANGEROUS, MUTATING, READ_ONLY, error_result
from registry import TOOL_REGISTRY
from tools_parameters import _apply_param

# -- Schemas --

LIST_OPERATORS = {
    "name": "list_operators",
    "description": "List child operators at a path. Use depth=1 for immediate children, higher for recursive listing. Returns operator names, paths, types (noiseTOP, baseCOMP, etc.), family (TOP, CHOP, SOP, DAT, COMP, MAT), position (nodeX, nodeY), size (nodeWidth, nodeHeight), and connection counts.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "default": "/project1",
                "description": "Operator path to list (e.g., '/project1' or '/project1/myComp')",
            },
            "depth": {
                "type": "integer",
                "default": 1,
                "description": "How deep to recurse (1=immediate children only)",
            },
        },
    },
    "annotations": READ_ONLY,
}

GET_OPERATOR_INFO = {
    "name": "get_operator_info",
    "description": "Get detailed information about a specific operator including its type, position (nodeX, nodeY), size (nodeWidth, nodeHeight), non-default parameters, connections, flags, and errors. For COMPs also returns child count. Set include_extensions=true to also get extension classes with method signatures, clone source, and config COMP info.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "Full operator path (e.g., '/project1/noise1')",
            },
            "include_extensions": {
                "type": "boolean",
                "default": False,
                "description": "COMPs: include extension classes with method signatures, clone source, and config COMP children",
            },
        },
        "required": ["path"],
    },
    "annotations": READ_ONLY,
}

GET_CONNECTIONS = {
    "name": "get_connections",
    "description": "Get input and output connections for an operator, showing the full wiring topology. Set graph=true to get a topological sort of all signal flow within a COMP — returns all children in execution order with full adjacency info and cycle detection.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "Full operator path. For graph mode, this should be a COMP path.",
            },
            "graph": {
                "type": "boolean",
                "default": False,
                "description": "Graph mode: treat path as a COMP and return topological sort of all children's signal flow with execution order, adjacency, and cycle detection",
            },
        },
        "required": ["path"],
    },
    "annotations": READ_ONLY,
}

CREATE_OPERATOR = {
    "name": "create_operator",
    "description": "Create a new operator with optional positioning and initial parameters in one call. Leave viewer=true (the default) so the operator viewer renders in the network — only pass false for headless utility ops. Call get_help first to verify parameter names for unfamiliar operator types. If a same-type operator with the requested name already exists it is reused and the requested parameters are re-applied (`already_existed: true`); a different-type name collision is an `operator_type_mismatch` error. `success` is false when any parameter fails to apply — see `param_errors`.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "parent_path": {
                "type": "string",
                "description": "Path of parent operator (e.g., '/project1')",
            },
            "type": {
                "type": "string",
                "description": "Operator type (e.g., 'noiseTOP', 'blurTOP', 'baseCOMP')",
            },
            "name": {
                "type": "string",
                "description": "Name for the new operator (auto-generated if omitted)",
            },
            "nodeX": {
                "type": "integer",
                "default": 0,
                "description": "Horizontal position",
            },
            "nodeY": {
                "type": "integer",
                "default": 0,
                "description": "Vertical position",
            },
            "parameters": {
                "type": "object",
                "description": "Initial parameter values to set (e.g., {'resolutionw': 1920})",
            },
            "viewer": {
                "type": "boolean",
                "default": True,
                "description": "Show operator viewer (default: true)",
            },
        },
        "required": ["parent_path", "type"],
    },
    "annotations": CREATING,
}

WIRING = {
    "name": "wiring",
    "description": "Connect or disconnect operators. Provide `from_path` and `to_path` to connect. Set `disconnect=true` with `to_path` to disconnect an input instead.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "from_path": {
                "type": "string",
                "description": "Path of source operator output (connect mode)",
            },
            "to_path": {
                "type": "string",
                "description": "Path of destination operator input (connect and disconnect)",
            },
            "from_index": {
                "type": "integer",
                "default": 0,
                "description": "Output connector index on source",
            },
            "to_index": {
                "type": "integer",
                "default": 0,
                "description": "Input connector index on destination",
            },
            "disconnect": {
                "type": "boolean",
                "default": False,
                "description": "Disconnect to_path's input at to_index instead of connecting",
            },
        },
        "required": ["to_path"],
    },
    "annotations": MUTATING,
}

SEARCH_OPERATORS = {
    "name": "search_operators",
    "description": "Find operators matching criteria across the project. Filter by type, family, or name pattern.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "root_path": {
                "type": "string",
                "default": "/",
                "description": "Root path to search from",
            },
            "type": {
                "type": "string",
                "description": "Filter by operator type (e.g., 'glslTOP', 'noiseTOP')",
            },
            "family": {
                "type": "string",
                "description": "Filter by family (TOP, CHOP, SOP, DAT, COMP, MAT)",
            },
            "name_pattern": {
                "type": "string",
                "description": "Glob pattern for operator name (e.g., 'noise*')",
            },
            "depth": {
                "type": "integer",
                "default": 10,
                "description": "How deep to search",
            },
        },
    },
    "annotations": READ_ONLY,
}

BUILD_NETWORK = {
    "name": "build_network",
    "description": "Create multiple operators and wire them in a single call. Provide a list of operators (each with type, name, position, and optional parameters) and a list of connections. Much more efficient than individual create_operator + wiring calls. Leave viewer=true (default) per operator so viewers render. Call get_help first to verify parameter names for operator types you haven't looked up yet. `success` is false when ANY suboperation failed: a failed connection (`failed` array with from/to/from_index/to_index/error context), a failed or type-mismatched operator (`failed_ops`, with structured `details` on type conflicts), or a per-operator parameter error (`param_errors` on `created` entries) — successful work still lands, so inspect those fields rather than assuming a connection failed. Operators created before any error persist; retry is safe: same-name same-type operators are reused and their requested parameters re-applied (a different-type name collision is refused, and connections to refused names are not wired). Pass auto_layout=true to auto-position nodes by dependency instead of supplying nodeX/nodeY.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "parent_path": {
                "type": "string",
                "description": "Path of parent operator (e.g., '/project1')",
            },
            "operators": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "type": {"type": "string", "description": "Operator type (e.g., 'noiseTOP')"},
                        "name": {"type": "string", "description": "Operator name"},
                        "nodeX": {"type": "integer", "default": 0},
                        "nodeY": {"type": "integer", "default": 0},
                        "parameters": {"type": "object", "description": "Initial parameter values"},
                        "viewer": {"type": "boolean", "description": "Show in viewer"},
                    },
                    "required": ["type", "name"],
                },
                "description": "List of operators to create",
            },
            "connections": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "from": {"type": "string", "description": "Source operator name (as defined in operators list)"},
                        "to": {"type": "string", "description": "Destination operator name"},
                        "from_index": {"type": "integer", "default": 0},
                        "to_index": {"type": "integer", "default": 0},
                    },
                    "required": ["from", "to"],
                },
                "description": "List of connections to make (using operator names from the operators list)",
            },
            "auto_layout": {
                "type": "boolean",
                "default": False,
                "description": "Auto-position all operators left-to-right by dependency (X=col*175, Y=row*125), overriding any per-operator nodeX/nodeY. Use instead of hand-placing nodes. Already-existing operators are not moved.",
            },
        },
        "required": ["parent_path", "operators"],
    },
    "annotations": CREATING,
}

EDIT_OPERATOR = {
    "name": "edit_operator",
    "description": "Edit operator properties: rename, copy, move, change type, reposition, set flags, or change color. Covers all operator-level changes that aren't parameter values. Use delete_operator to remove operators.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "Full operator path (e.g., '/project1/geo1')",
            },
            "copy_to": {
                "type": "string",
                "description": "Copy operator to this parent path. Other properties (nodeX, nodeY, name, flags) apply to the copy.",
            },
            "move_to": {
                "type": "string",
                "description": "Move operator to this parent path (copy + delete source). Other properties apply to the moved op at its new location.",
            },
            "change_type": {
                "type": "string",
                "description": "Change operator to a different type (e.g., 'containerCOMP'). TD only allows conversion within compatible families.",
            },
            "name": {
                "type": "string",
                "description": "Rename the operator (or the copy/moved op if copy_to/move_to is set).",
            },
            "nodeX": {
                "type": "integer",
                "description": "Horizontal position",
            },
            "nodeY": {
                "type": "integer",
                "description": "Vertical position",
            },
            "color": {
                "type": "array",
                "items": {"type": "number"},
                "description": "Operator color as [r, g, b] with values 0-1",
            },
            "display": {
                "type": "boolean",
                "description": "Display flag",
            },
            "render": {
                "type": "boolean",
                "description": "Render flag",
            },
            "viewer": {
                "type": "boolean",
                "description": "Viewer flag",
            },
            "bypass": {
                "type": "boolean",
                "description": "Bypass flag — operator passes input through unchanged",
            },
            "lock": {
                "type": "boolean",
                "description": "Lock flag — prevents cooking (output frozen at current state)",
            },
            "cloneImmune": {
                "type": "boolean",
                "description": "Clone immune flag — operator ignores clone master updates",
            },
            "allowCooking": {
                "type": "boolean",
                "description": "Allow cooking flag (COMPs only) — when false, COMP's internal network is suspended",
            },
        },
        "required": ["path"],
    },
    "annotations": MUTATING,
}

DELETE_OPERATOR = {
    "name": "delete_operator",
    "description": "Delete an operator. Shows a confirmation dialog with options to delete, bypass instead, or keep unchanged. Dialog is skipped when Yolo mode is enabled.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "Full operator path to delete (e.g., '/project1/noise1')",
            },
        },
        "required": ["path"],
    },
    "annotations": DANGEROUS,
}

REPOSITION_OPERATORS = {
    "name": "reposition_operators",
    "description": "Batch reposition multiple operators in one call. More efficient than individual edit_operator calls for layout operations. Docked companion operators (a glslTOP's *_pixel/_info/_compute DATs, a scriptTOP's *_callbacks, etc.) follow their host by the same delta — matching TouchDesigner's interactive drag — so move only the host, not its docks. Set include_docked=false to move only the named operators.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "parent_path": {
                "type": "string",
                "description": "Parent COMP path (e.g., '/project1/myComp')",
            },
            "positions": {
                "type": "object",
                "description": "Dict mapping operator names to [nodeX, nodeY] arrays. E.g. {'box1': [0, 0], 'null1': [175, 0]}",
            },
            "include_docked": {
                "type": "boolean",
                "description": "Move each operator's docked companion DATs (e.g. *_pixel/_info/_compute, *_callbacks) along with it by the same delta, matching interactive dragging. Default true. Set false to move only the named operators.",
                "default": True,
            },
        },
        "required": ["parent_path", "positions"],
    },
    "annotations": CREATING,
}

# -- Helpers --


def _add_extension_info(target, info):
    """Add extension introspection data to a COMP's info dict."""
    import inspect as _inspect

    # Clone source
    clone_par = target.par['clone']
    if clone_par is not None:
        cv = clone_par.eval()
        if cv is not None and cv != '' and hasattr(cv, 'path'):
            info['clone'] = cv.path

    # Extensions with method signatures
    extensions = []
    ext_objects = target.extensions if hasattr(target, 'extensions') else []
    for i in range(4):
        ext_par = target.par[f'ext{i}object']
        if ext_par is None:
            continue
        ext_str = ext_par.val
        if not ext_str:
            continue
        prom_par = target.par[f'ext{i}promote']
        promote = bool(prom_par.val) if prom_par is not None else False
        ext_info = {'index': i, 'object': ext_str, 'promote': promote, 'methods': []}
        try:
            ext_obj = ext_objects[i] if i < len(ext_objects) else None
            if ext_obj is not None:
                cls = type(ext_obj)
                ext_info['className'] = cls.__name__
                for name in sorted(dir(cls)):
                    if name.startswith('_') or not name[0].isupper():
                        continue
                    attr = getattr(cls, name, None)
                    if attr is None:
                        continue
                    if isinstance(attr, property):
                        ext_info['methods'].append({'name': name, 'signature': ' [property]'})
                    elif callable(attr):
                        try:
                            sig = _inspect.signature(attr)
                            params = []
                            for pname, param in sig.parameters.items():
                                if pname == 'self':
                                    continue
                                p_str = pname
                                if param.default is not _inspect.Parameter.empty:
                                    p_str += f'={param.default!r}'
                                params.append(p_str)
                            ext_info['methods'].append({'name': name, 'signature': f"({', '.join(params)})"})
                        except (ValueError, TypeError):
                            ext_info['methods'].append({'name': name, 'signature': '(...)'})
        except Exception:
            pass
        extensions.append(ext_info)
    if extensions:
        info['extensions'] = extensions

    # Config COMP
    cc_par = target.par['Configcomp']
    if cc_par is not None:
        try:
            cc = cc_par.eval()
            if cc is not None and hasattr(cc, 'path'):
                config_info = {'path': cc.path, 'children': []}
                for child in cc.children:
                    c_info = {'name': child.name, 'type': child.opType}
                    if child.family == 'DAT':
                        c_info['rows'] = child.numRows
                        c_info['cols'] = child.numCols
                    elif child.family == 'COMP':
                        c_info['numChildren'] = len(child.children)
                    config_info['children'].append(c_info)
                info['configComp'] = config_info
        except Exception:
            pass


def _get_connection_graph(target):
    """Kahn's algorithm topological sort of all children in a COMP."""
    children = list(target.children)
    child_names = {c.name for c in children}

    # Build adjacency
    node_outputs = {c.name: [] for c in children}
    node_inputs = {c.name: [] for c in children}
    total_connections = 0

    for c in children:
        for out_idx, connector in enumerate(c.outputConnectors):
            for conn in connector.connections:
                t = conn.owner
                if t.parent() == target and t.name in child_names:
                    in_idx = conn.index
                    node_outputs[c.name].append({'target': t.name, 'inputIndex': in_idx})
                    node_inputs[t.name].append({'source': c.name, 'outputIndex': out_idx})
                    total_connections += 1

    # Kahn's algorithm for topological sort
    in_degree = {c.name: 0 for c in children}
    for c in children:
        for out in node_outputs[c.name]:
            in_degree[out['target']] += 1

    queue = sorted([n for n, d in in_degree.items() if d == 0])
    order = []
    while queue:
        node = queue.pop(0)
        order.append(node)
        for out in node_outputs[node]:
            t = out['target']
            in_degree[t] -= 1
            if in_degree[t] == 0:
                inserted = False
                for i, q in enumerate(queue):
                    if t < q:
                        queue.insert(i, t)
                        inserted = True
                        break
                if not inserted:
                    queue.append(t)

    # Remaining nodes are in cycles
    remaining = sorted(set(c.name for c in children) - set(order))
    has_cycles = len(remaining) > 0
    order.extend(remaining)

    type_map = {c.name: c.OPType for c in children}
    nodes = []
    for name in order:
        nodes.append({
            'name': name,
            'type': type_map[name],
            'outputs': node_outputs[name],
            'inputs': node_inputs[name],
        })

    return {
        'path': target.path,
        'nodeCount': len(children),
        'connectionCount': total_connections,
        'hasCycles': has_cycles,
        'order': nodes,
    }


# -- Handlers --


def handle_list_operators(args: dict, server) -> dict:
    try:
        path = args.get("path") or "/project1"
        depth = args.get("depth") or 1
        target = op(path)
        if not target:
            return error_result(f"Path not found: {path}", code="operator_not_found", path=path)

        operators = []
        direct = []
        for child in target.findChildren(maxDepth=depth):
            entry = {
                "name": child.name,
                "path": child.path,
                "type": child.OPType,
                "family": child.family,
                "nodeX": child.nodeX,
                "nodeY": child.nodeY,
            }
            # Only include size when non-default (130x90)
            if child.nodeWidth != 130 or child.nodeHeight != 90:
                entry["nodeWidth"] = child.nodeWidth
                entry["nodeHeight"] = child.nodeHeight
            # Count connections
            num_inputs = sum(len(c.connections) for c in child.inputConnectors)
            num_outputs = sum(len(c.connections) for c in child.outputConnectors)
            if num_inputs > 0 or num_outputs > 0:
                entry["inputs"] = num_inputs
                entry["outputs"] = num_outputs
            operators.append(entry)
            # Track direct non-annotation children for overlap detection
            if child.parent() == target and child.OPType != 'annotateCOMP':
                direct.append(entry)

        result = {"path": path, "operators": operators, "count": len(operators)}
        overlapping = set()
        for i in range(len(direct)):
            a = direct[i]
            aw = a.get("nodeWidth", 130)
            ah = a.get("nodeHeight", 90)
            for j in range(i + 1, len(direct)):
                b = direct[j]
                bw = b.get("nodeWidth", 130)
                bh = b.get("nodeHeight", 90)
                if (a["nodeX"] < b["nodeX"] + bw and
                    a["nodeX"] + aw > b["nodeX"] and
                    a["nodeY"] < b["nodeY"] + bh and
                    a["nodeY"] + ah > b["nodeY"]):
                    overlapping.add(a["name"])
                    overlapping.add(b["name"])
        if overlapping:
            result["overlaps"] = sorted(overlapping)

        # Annotation info (compact — no enclosed list)
        annotations = []
        try:
            for ann in target.findChildren(includeUtility=True, maxDepth=1, type=annotateCOMP):
                annotations.append({
                    "name": ann.name,
                    "title": ann.par.Titletext.eval() if hasattr(ann.par, 'Titletext') else '',
                    "nodeX": ann.nodeX, "nodeY": ann.nodeY,
                    "nodeWidth": ann.nodeWidth, "nodeHeight": ann.nodeHeight,
                })
        except Exception:
            pass
        if annotations:
            result["annotations"] = annotations

        return result
    except Exception as e:
        return error_result(str(e), code="internal_error")


def handle_get_operator_info(args: dict, server) -> dict:
    try:
        path = args.get("path", "")
        include_extensions = args.get("include_extensions", False)
        target = op(path)
        if not target:
            return error_result(f"Operator not found: {path}", code="operator_not_found", path=path)

        info = {
            "name": target.name, "path": target.path,
            "type": target.OPType, "family": target.family,
            "nodeX": target.nodeX, "nodeY": target.nodeY,
            "nodeWidth": target.nodeWidth, "nodeHeight": target.nodeHeight,
        }

        # Parameters: custom pages + non-default built-in
        parameters = {}
        for p in target.pars():
            if p.page is None:
                continue
            is_custom = any(
                p in page.pars for page in target.customPages
            )
            is_modified = p.val != p.default
            has_expr = bool(p.expr)
            if is_custom or is_modified or has_expr:
                par_info = {"value": p.eval(), "page": p.page.name}
                if p.expr:
                    par_info["expr"] = p.expr
                if str(p.mode) != "ParMode.CONSTANT":
                    par_info["mode"] = str(p.mode)
                parameters[p.name] = par_info
        info["parameters"] = parameters

        # Connections
        inputs = []
        for i, conn in enumerate(target.inputConnectors):
            for c in conn.connections:
                inputs.append({"index": i, "path": c.owner.path, "type": c.owner.OPType})
        outputs = []
        for i, conn in enumerate(target.outputConnectors):
            for c in conn.connections:
                outputs.append({"index": i, "path": c.owner.path, "type": c.owner.OPType})
        if inputs:
            info["inputs"] = inputs
        if outputs:
            info["outputs"] = outputs

        # Flags
        flags = {}
        for flag_name in ('display', 'render', 'viewer', 'bypass', 'lock',
                          'cloneImmune', 'allowCooking', 'cooking'):
            try:
                flags[flag_name] = getattr(target, flag_name)
            except Exception:
                pass
        if flags:
            info["flags"] = flags

        # COMP child count
        if target.family == "COMP":
            info["childCount"] = len(target.children)

        # Errors/warnings
        errs = target.errors()
        warns = target.warnings()
        if errs:
            info["errors"] = errs
        if warns:
            info["warnings"] = warns

        # Extension introspection (opt-in, COMPs only)
        if include_extensions and target.family == "COMP":
            _add_extension_info(target, info)

        return info
    except Exception as e:
        return error_result(str(e), code="internal_error")


def handle_get_connections(args: dict, server) -> dict:
    try:
        path = args.get("path", "")
        graph = args.get("graph", False)
        target = op(path)
        if not target:
            return error_result(f"Operator not found: {path}", code="operator_not_found", path=path)

        # Graph mode: topological sort of all children in a COMP
        if graph:
            if target.family != "COMP":
                return error_result(f"Graph mode requires a COMP, got {target.family}", code="wrong_operator_type", path=path, expected="COMP", actual=target.family)
            return _get_connection_graph(target)

        # Default: single-operator connections
        inputs = []
        for i, conn in enumerate(target.inputConnectors):
            for c in conn.connections:
                inputs.append({"index": i, "path": c.owner.path, "type": c.owner.OPType})
        outputs = []
        for i, conn in enumerate(target.outputConnectors):
            for c in conn.connections:
                outputs.append({"index": i, "path": c.owner.path, "type": c.owner.OPType})
        return {
            "path": path,
            "inputs": inputs,
            "outputs": outputs,
            "numInputConnectors": len(target.inputConnectors),
            "numOutputConnectors": len(target.outputConnectors),
        }
    except Exception as e:
        return error_result(str(e), code="internal_error")


def _apply_params_to_op(target, params: "dict | None") -> "tuple[list[str], list[str]]":
    """Apply a params dict through the shared _apply_param validator, so the
    creation paths get the same menu validation, sequence auto-expansion, and
    readOnly/disabled skips as set_parameters (they previously bypassed all
    three via raw setattr — invalid menu values silently coerced to index 0).
    Returns (param_errors, skipped) as lists of strings."""
    param_errors = []
    skipped = []
    for k, v in (params or {}).items():
        outcome = _apply_param(target, k, v)
        if "error" in outcome:
            param_errors.append(f"{k}: {outcome['error']}")
        elif "skip" in outcome:
            skipped.append(f"{k}: {outcome['skip']['reason']}")
    return param_errors, skipped


def _type_mismatch_error(existing, td_type: type) -> dict:
    """Structured error for a name collision with a different operator type.
    Shared by create_operator and build_network so both report the same
    code/details for the identical conflict."""
    return error_result(
        f"Operator '{existing.name}' already exists at {existing.path} as "
        f"{existing.OPType}, not the requested {td_type.__name__}",
        code="operator_type_mismatch",
        path=existing.path,
        existing_type=existing.OPType,
        requested_type=td_type.__name__,
    )


def handle_create_operator(args: dict, server) -> dict:
    try:
        parent_path = args.get("parent_path", "")
        op_type = args.get("type", "")
        name = args.get("name")
        nodeX = args.get("nodeX", 0)
        nodeY = args.get("nodeY", 0)
        params = args.get("parameters")

        parent_op = op(parent_path)
        if not parent_op:
            return error_result(f"Parent not found: {parent_path}", code="operator_not_found", path=parent_path)

        # Resolve type string to TD type object (e.g., "noiseTOP" -> noiseTOP)
        td_type = _resolve_td_type(op_type)
        if td_type is None:
            return error_result(f"Unknown operator type: {op_type}", code="unknown_operator_type", op_type=op_type)

        # Duplicate detection — reuse the existing op instead of recreating,
        # but only when it's the SAME type: a name collision with a different
        # type is a real conflict, not an idempotent no-op. On reuse the
        # requested parameters are RE-APPLIED (converge, don't skip): the
        # natural recovery from a param failure is to fix the value and
        # re-issue the same call, which lands here — silently dropping the
        # correction would report success over a parameter that never landed.
        # Position/viewer follow only when explicitly passed.
        if name:
            existing = parent_op.op(name)
            if existing:
                if existing.OPType != td_type.__name__:
                    return _type_mismatch_error(existing, td_type)
                if "nodeX" in args:
                    existing.nodeX = args["nodeX"]
                if "nodeY" in args:
                    existing.nodeY = args["nodeY"]
                if "viewer" in args:
                    existing.viewer = args["viewer"]
                param_errors, skipped = _apply_params_to_op(existing, params)
                result = {
                    "success": not param_errors,
                    "path": existing.path,
                    "name": existing.name,
                    "type": existing.OPType,
                    "already_existed": True,
                    "message": (
                        f"Operator '{name}' already exists at {existing.path}; "
                        + ("re-applied requested parameters" if params else "skipped creation")
                    ),
                }
                if param_errors:
                    result["param_errors"] = param_errors
                if skipped:
                    result["skipped"] = skipped
                return result

        if name:
            new_op = parent_op.create(td_type, name)
        else:
            new_op = parent_op.create(td_type)

        new_op.nodeX = nodeX
        new_op.nodeY = nodeY
        new_op.viewer = args.get("viewer", True)

        param_errors, skipped = _apply_params_to_op(new_op, params)

        result = {
            "success": not param_errors,
            "path": new_op.path,
            "name": new_op.name,
            "type": new_op.OPType,
        }
        if param_errors:
            result["param_errors"] = param_errors
        if skipped:
            result["skipped"] = skipped
        return result
    except Exception as e:
        return error_result(str(e), code="internal_error")


def handle_wiring(args: dict, server) -> dict:
    if args.get("disconnect", False):
        # Disconnect mode
        try:
            to_path = args.get("to_path", "")
            input_index = args.get("to_index", 0)
            target = op(to_path)
            if not target:
                return error_result(f"Operator not found: {to_path}", code="operator_not_found", path=to_path)

            idx = int(input_index)
            conns = target.inputConnectors
            if idx < 0 or idx >= len(conns):
                return error_result(f"{target.name} has {len(conns)} input(s), to_index={idx} out of range", code="index_out_of_range", index=idx, count=len(conns))
            conns[idx].disconnect()
            return {"success": True, "path": to_path, "input_index": idx}
        except Exception as e:
            return error_result(str(e), code="internal_error")
    else:
        # Connect mode
        try:
            from_path = args.get("from_path", "")
            to_path = args.get("to_path", "")
            from_index = args.get("from_index", 0)
            to_index = args.get("to_index", 0)

            from_op = op(from_path)
            if not from_op:
                return error_result(f"Source not found: {from_path}", code="operator_not_found", path=from_path)
            to_op = op(to_path)
            if not to_op:
                return error_result(f"Destination not found: {to_path}", code="operator_not_found", path=to_path)

            in_count = len(to_op.inputConnectors)
            out_count = len(from_op.outputConnectors)
            if to_index < 0 or to_index >= in_count:
                return error_result(f"{to_op.name} has {in_count} input(s), to_index={to_index} out of range", code="index_out_of_range", index=to_index, count=in_count)
            if from_index < 0 or from_index >= out_count:
                return error_result(f"{from_op.name} has {out_count} output(s), from_index={from_index} out of range", code="index_out_of_range", index=from_index, count=out_count)
            to_op.inputConnectors[to_index].connect(from_op.outputConnectors[from_index])
            return {
                "success": True,
                "from": from_path,
                "to": to_path,
                "from_index": from_index,
                "to_index": to_index,
            }
        except Exception as e:
            return error_result(str(e), code="internal_error")


def handle_search_operators(args: dict, server) -> dict:
    try:
        root_path = args.get("root_path", "/")
        op_type = args.get("type")
        family = args.get("family")
        name_pattern = args.get("name_pattern")
        depth = args.get("depth", 10)

        target = op(root_path)
        if not target:
            return error_result(f"Root path not found: {root_path}", code="operator_not_found", path=root_path)

        results = []
        for child in target.findChildren(maxDepth=depth):
            if op_type and child.OPType != op_type:
                continue
            if family and child.family != family:
                continue
            if name_pattern and not fnmatch(child.name, name_pattern):
                continue
            results.append({
                "name": child.name,
                "path": child.path,
                "type": child.OPType,
                "family": child.family,
            })
        return {"results": results, "count": len(results)}
    except Exception as e:
        return error_result(str(e), code="internal_error")


def _resolve_td_type(type_str: str) -> "type | None":
    """Resolve an operator-type name (e.g. 'noiseTOP') to its TD type object,
    or None if unknown. Replaces eval() so a caller-supplied string can't run
    arbitrary code and non-type names (e.g. 'op') are rejected cleanly."""
    t = getattr(td, type_str, None)
    return t if isinstance(t, type) else None


_LAYOUT_DX = 175  # horizontal pitch between dependency columns (system_prompt.md convention)
_LAYOUT_DY = 125  # vertical pitch between parallel chains


def _compute_auto_layout(operators: list, connections: list) -> dict:
    """Left-to-right dependency layout for build_network. Pure over the request's
    name lists (no TD runtime): layers ops by longest-path depth so each node sits
    right of ALL its inputs, then orders a column's nodes by the barycenter of their
    predecessors' rows (declaration order as tiebreak). Cycle/feedback nodes Kahn's
    can't rank are pushed right of their ranked predecessors so they still get a slot.

    Returns {name: (nodeX, nodeY)}: X = col*175, Y = -row*125 (row 0 = top, main
    chain at Y=0). Mirrors the Kahn's sort in _get_connection_graph but pre-creation.
    """
    names = [o.get("name") for o in operators if o.get("name")]
    name_set = set(names)
    order_index = {n: i for i, n in enumerate(names)}  # stable declaration order

    # Dedup directed edges between known ops (ignore dangling refs, self-loops, parallel wires)
    succ = {n: [] for n in names}
    pred = {n: [] for n in names}
    indeg = {n: 0 for n in names}
    seen = set()
    for c in (connections or []):
        a, b = c.get("from"), c.get("to")
        if a in name_set and b in name_set and a != b and (a, b) not in seen:
            seen.add((a, b))
            succ[a].append(b)
            pred[b].append(a)
            indeg[b] += 1

    # Kahn's topological order, declaration order as the deterministic tiebreak
    indeg_work = dict(indeg)
    queue = sorted((n for n in names if indeg_work[n] == 0), key=lambda n: order_index[n])
    topo = []
    while queue:
        u = queue.pop(0)
        topo.append(u)
        newly = []
        for v in succ[u]:
            indeg_work[v] -= 1
            if indeg_work[v] == 0:
                newly.append(v)
        if newly:
            queue.extend(newly)
            queue.sort(key=lambda n: order_index[n])

    ranked = set(topo)
    cycle_nodes = [n for n in names if n not in ranked]
    topo.extend(cycle_nodes)  # feedback loops: append so they still get placed

    # Longest-path column = max(predecessor column) + 1
    col = {n: 0 for n in names}
    for u in topo:
        for v in succ[u]:
            if col[v] < col[u] + 1:
                col[v] = col[u] + 1
    for n in cycle_nodes:
        ranked_pred_cols = [col[p] + 1 for p in pred[n] if p in ranked]
        if ranked_pred_cols:
            col[n] = max(col[n], max(ranked_pred_cols))

    columns = {}
    for n in names:
        columns.setdefault(col[n], []).append(n)

    # Rows per column, left to right; barycenter of predecessor rows reduces crossings
    row = {}
    pos = {}
    for c in sorted(columns):
        def bary(n):
            prows = [row[p] for p in pred[n] if p in row]
            return sum(prows) / len(prows) if prows else order_index[n]
        ordered = sorted(columns[c], key=lambda n: (bary(n), order_index[n]))
        for r, n in enumerate(ordered):
            row[n] = r
            pos[n] = (c * _LAYOUT_DX, -r * _LAYOUT_DY)

    return pos


def handle_build_network(args: dict, server) -> dict:
    """Create multiple operators and wire them in a single call."""
    try:
        parent_path = args.get("parent_path", "")
        operators = args.get("operators", [])
        connections = args.get("connections", [])

        parent_op = op(parent_path)
        if not parent_op:
            return error_result(f"Parent not found: {parent_path}", code="operator_not_found", path=parent_path)

        created = {}  # name -> op, for wiring (keyed by requested AND actual name)
        created_info = []
        failed_ops = []
        rejected = set()  # requested names that failed creation — wiring must not
                          # fall back to resolving these in the parent, or a
                          # type-mismatched existing op gets wired in anyway

        # Auto-layout: overwrite every op's coords with computed dependency positions
        # (overrides any caller-supplied nodeX/nodeY). Existing ops aren't moved.
        if args.get("auto_layout"):
            layout = _compute_auto_layout(operators, connections)
            for op_def in operators:
                xy = layout.get(op_def.get("name"))
                if xy:
                    op_def["nodeX"], op_def["nodeY"] = int(xy[0]), int(xy[1])

        for op_def in operators:
            op_type_str = op_def.get("type", "")
            op_name = op_def.get("name")
            if not op_type_str:
                failed_ops.append({"def": op_def, "error": "missing 'type'"})
                if op_name:
                    rejected.add(op_name)
                continue

            td_type = _resolve_td_type(op_type_str)
            if td_type is None:
                failed_ops.append({"name": op_name, "error": f"unknown operator type: {op_type_str}"})
                if op_name:
                    rejected.add(op_name)
                continue

            # Duplicate detection — reuse existing op, but only when it's the SAME
            # type. A name collision with a different type is a conflict, not an
            # idempotent reuse; record it as a failed op instead of silently
            # wiring the wrong operator into the network. On same-type reuse the
            # op_def's parameters are RE-APPLIED (converge, don't skip) so a
            # retried build lands corrected values; position is left untouched.
            if op_name:
                existing = parent_op.op(op_name)
                if existing:
                    if existing.OPType != td_type.__name__:
                        failed_ops.append({"name": op_name, **_type_mismatch_error(existing, td_type)})
                        rejected.add(op_name)
                        continue
                    param_errors, skipped = _apply_params_to_op(existing, op_def.get("parameters"))
                    created[op_name] = existing
                    created[existing.name] = existing
                    info = {
                        "name": existing.name,
                        "path": existing.path,
                        "type": existing.OPType,
                        "already_existed": True,
                    }
                    if param_errors:
                        info["param_errors"] = param_errors
                    if skipped:
                        info["skipped"] = skipped
                    created_info.append(info)
                    continue

            try:
                new_op = parent_op.create(td_type, op_name) if op_name else parent_op.create(td_type)
            except Exception as e:
                failed_ops.append({"name": op_name, "error": f"create failed: {e}"})
                if op_name:
                    rejected.add(op_name)
                continue

            new_op.nodeX = op_def.get("nodeX", 0)
            new_op.nodeY = op_def.get("nodeY", 0)
            new_op.viewer = op_def.get("viewer", True)

            param_errors, skipped = _apply_params_to_op(new_op, op_def.get("parameters"))

            # Key by requested name too, so connections referencing it resolve
            # even if TD auto-renamed the operator.
            if op_name:
                created[op_name] = new_op
            created[new_op.name] = new_op
            info = {"name": new_op.name, "path": new_op.path, "type": new_op.OPType}
            if param_errors:
                info["param_errors"] = param_errors
            if skipped:
                info["skipped"] = skipped
            created_info.append(info)

        # Wire connections — collect per-connection failures instead of early-return
        connected_info = []
        failed_connections = []
        for conn in (connections or []):
            from_name = conn.get("from", "")
            to_name = conn.get("to", "")
            from_index = conn.get("from_index", 0)
            to_index = conn.get("to_index", 0)

            ctx = {
                "from": from_name,
                "to": to_name,
                "from_index": from_index,
                "to_index": to_index,
            }

            # Never wire a name whose creation was rejected — the parent-level
            # fallback below would happily resolve it to the type-mismatched
            # existing op the creation loop just refused to reuse.
            if from_name in rejected:
                failed_connections.append({**ctx, "error": f"source '{from_name}' failed creation (see failed_ops)"})
                continue
            if to_name in rejected:
                failed_connections.append({**ctx, "error": f"destination '{to_name}' failed creation (see failed_ops)"})
                continue

            from_op = created.get(from_name) or parent_op.op(from_name)
            to_op = created.get(to_name) or parent_op.op(to_name)

            if not from_op:
                failed_connections.append({**ctx, "error": f"source not found: {from_name}"})
                continue
            if not to_op:
                failed_connections.append({**ctx, "error": f"destination not found: {to_name}"})
                continue

            try:
                in_count = len(to_op.inputConnectors)
                out_count = len(from_op.outputConnectors)
                if to_index < 0 or to_index >= in_count:
                    raise IndexError(f"{to_op.name} has {in_count} input(s), to_index={to_index} out of range")
                if from_index < 0 or from_index >= out_count:
                    raise IndexError(f"{from_op.name} has {out_count} output(s), from_index={from_index} out of range")
                to_op.inputConnectors[to_index].connect(from_op.outputConnectors[from_index])
                connected_info.append({
                    "from": from_op.name,
                    "to": to_op.name,
                    "from_index": from_index,
                    "to_index": to_index,
                })
            except Exception as e:
                failed_connections.append({**ctx, "error": f"{type(e).__name__}: {e}"})

        # A per-operator param failure is a real failure too — an op created with
        # the wrong parameters is not a completed build. Fold it into success
        # alongside failed ops and failed connections.
        param_failed = any("param_errors" in info for info in created_info)
        result = {
            "success": not failed_connections and not failed_ops and not param_failed,
            "parent_path": parent_path,
            "created": created_info,
            "connected": connected_info,
        }
        if failed_ops:
            result["failed_ops"] = failed_ops
        if failed_connections:
            result["failed"] = failed_connections
        return result
    except Exception as e:
        return error_result(str(e), code="internal_error")


def _in_test_sandbox(path: str) -> bool:
    """True only for /MCPTest itself or its descendants.

    Deletion inside the test sandbox skips the confirmation dialog. A bare
    prefix check also matched siblings like /MCPTesting or /MCPTestBackup,
    silently waiving confirmation for them (issue #31).
    """
    return path == '/MCPTest' or path.startswith('/MCPTest/')


def handle_delete_operator(args: dict, server) -> dict:
    """Delete an operator with confirmation dialog."""
    try:
        path = args.get("path", "")
        target = op(path)
        if not target:
            return error_result(f"Operator not found: {path}", code="operator_not_found", path=path)

        name = target.name
        yolo = server.ownerComp.par.Yolomode.eval() if hasattr(server.ownerComp.par, 'Yolomode') else False
        in_test = _in_test_sandbox(target.path)
        if not yolo and not in_test:
            choice = ui.messageBox(
                'The agent wants to delete',
                f'The agent is requesting to delete:\n\n'
                f'{target.path}  ({target.OPType})\n\n'
                f'Delete — remove the operator\n'
                f'Bypass — keep but bypass\n'
                f'Keep — leave unchanged',
                buttons=['Delete', 'Bypass', 'Keep']
            )
            if choice == 1:  # Bypass
                target.bypass = True
                return {"success": True, "path": path, "action": f"bypassed {name} (user chose bypass instead of delete)"}
            elif choice == 2:  # Keep
                return {"success": True, "path": path, "action": f"kept {name} (user denied delete)"}
        target.destroy()
        return {"success": True, "path": path, "action": f"deleted {name}"}
    except Exception as e:
        return error_result(str(e), code="internal_error")


def handle_edit_operator(args: dict, server) -> dict:
    """Edit operator properties: rename, copy, move, change type, reposition, flags, color."""
    try:
        path = args.get("path", "")
        target = op(path)
        if not target:
            return error_result(f"Operator not found: {path}", code="operator_not_found", path=path)

        if args.get("copy_to") and args.get("move_to"):
            return error_result("Specify only one of copy_to or move_to", code="invalid_argument")

        # Copy — create copy, apply remaining props to it
        if args.get("copy_to"):
            dest = op(args["copy_to"])
            if not dest:
                return error_result(f"Destination not found: {args['copy_to']}", code="operator_not_found", path=args['copy_to'])
            copy_name = args.get("name", target.name)
            target = dest.copy(target, name=copy_name)
            path = target.path
            action = f"copied to {path}"
        # Move — copy to destination, then delete source (rollback if delete fails)
        elif args.get("move_to"):
            dest = op(args["move_to"])
            if not dest:
                return error_result(f"Destination not found: {args['move_to']}", code="operator_not_found", path=args['move_to'])
            if dest == target.parent():
                return error_result(f"Source already in {args['move_to']}", code="invalid_argument")
            # dest.copy() does not carry external wires, so moving a connected
            # operator destroyed it and left an unwired copy while reporting
            # success (#32). Cross-network wires can't be preserved in TD, so
            # refuse before any mutation and tell the caller what's attached.
            wired_in = [c.owner.path for conn in target.inputConnectors
                        for c in conn.connections]
            wired_out = [c.owner.path for conn in target.outputConnectors
                         for c in conn.connections]
            if wired_in or wired_out:
                return error_result(
                    f"Cannot move {path}: it has {len(wired_in)} input and "
                    f"{len(wired_out)} output connection(s), which a move to "
                    "another network cannot preserve. Disconnect them first "
                    "(wiring tool), or use copy_to and rewire the copy.",
                    code="operator_connected",
                    inputs=wired_in, outputs=wired_out)
            move_name = args.get("name", target.name)
            source = target
            new_target = dest.copy(source, name=move_name)
            try:
                source.destroy()
            except Exception as e:
                # Rollback: delete the copy
                try:
                    new_target.destroy()
                except Exception:
                    pass
                return error_result(f"Move failed during source delete: {e}", code="internal_error")
            target = new_target
            path = target.path
            action = f"moved to {path}"
        elif args.get("name"):
            target.name = args["name"]
            path = target.path
            action = f"renamed to {args['name']}"
        else:
            action = "updated"

        # Change type — must happen after copy/move/rename, before flags/params on the new type
        if args.get("change_type"):
            type_name = args["change_type"]
            td_type = _resolve_td_type(type_name)
            if td_type is None:
                return error_result(f"Unknown operator type: {type_name}", code="unknown_operator_type", op_type=type_name)
            try:
                target.changeType(td_type)
            except Exception as e:
                return error_result(f"changeType to {type_name} failed: {e}. TD only allows conversion within compatible families.", code="internal_error")
            action = f"{action}, changed type to {type_name}" if action != "updated" else f"changed type to {type_name}"

        # Position
        if "nodeX" in args:
            target.nodeX = args["nodeX"]
        if "nodeY" in args:
            target.nodeY = args["nodeY"]

        # Color
        if "color" in args:
            c = args["color"]
            target.color = (c[0], c[1], c[2])

        # Flags
        flag_errors = []
        for flag in ("display", "render", "viewer", "bypass", "lock", "cloneImmune", "allowCooking"):
            if flag in args:
                try:
                    setattr(target, flag, args[flag])
                except Exception as e:
                    flag_errors.append(f"{flag}: {e}")

        result = {"success": True, "path": path, "action": action}
        if flag_errors:
            result["flag_errors"] = flag_errors
        return result

    except Exception as e:
        return error_result(str(e), code="internal_error")


def handle_reposition_operators(args: dict, server) -> dict:
    """Batch reposition multiple operators. Docked companion operators follow
    their host by the same delta (like interactive dragging) unless
    include_docked is false."""
    try:
        parent_path = args.get("parent_path", "")
        positions = args.get("positions", {})
        include_docked = args.get("include_docked", True)

        parent = op(parent_path)
        if not parent:
            return error_result(f"Parent not found: {parent_path}", code="operator_not_found", path=parent_path)

        moved = 0
        docked_moved = 0
        errors = []
        explicit = set(positions.keys())
        for name, pos in positions.items():
            try:
                child = parent.op(name)
                if not child:
                    errors.append(f"Not found: {name}")
                    continue
                if isinstance(pos, str):
                    pos = json.loads(pos)
                new_x, new_y = int(pos[0]), int(pos[1])
                dx = new_x - child.nodeX
                dy = new_y - child.nodeY
                child.nodeX = new_x
                child.nodeY = new_y
                moved += 1
                # Docked companion DATs (glsl *_pixel/_info/_compute, script
                # *_callbacks) keep independent positions and don't track a
                # programmatic host move on their own — carry them by the same
                # delta so the cluster stays together, as interactive drags do.
                if include_docked and (dx or dy):
                    for docked in child.docked:
                        if docked.name in explicit:
                            continue  # an explicit position for it wins
                        docked.nodeX += dx
                        docked.nodeY += dy
                        docked_moved += 1
            except Exception as e:
                errors.append(f"{name}: {e}")

        result = {"success": not errors, "moved": moved}
        if docked_moved:
            result["docked_moved"] = docked_moved
        if errors:
            result["errors"] = errors
        return result
    except Exception as e:
        return error_result(str(e), code="internal_error")


# -- Registration --

TOOL_REGISTRY.register(LIST_OPERATORS, handle_list_operators)
TOOL_REGISTRY.register(GET_OPERATOR_INFO, handle_get_operator_info)
TOOL_REGISTRY.register(GET_CONNECTIONS, handle_get_connections)
TOOL_REGISTRY.register(CREATE_OPERATOR, handle_create_operator)
TOOL_REGISTRY.register(WIRING, handle_wiring)
TOOL_REGISTRY.register(SEARCH_OPERATORS, handle_search_operators)
TOOL_REGISTRY.register(BUILD_NETWORK, handle_build_network)
TOOL_REGISTRY.register(EDIT_OPERATOR, handle_edit_operator)
TOOL_REGISTRY.register(DELETE_OPERATOR, handle_delete_operator)
TOOL_REGISTRY.register(REPOSITION_OPERATORS, handle_reposition_operators)
