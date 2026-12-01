"""project_info and get_errors tools."""

import os

from constants import MUTATING, READ_ONLY, SERVER_VERSION, error_result
from registry import TOOL_REGISTRY
from tools_parameters import get_config_notes

# -- Schemas --

PROJECT_INFO = {
    "name": "project_info",
    "description": "Get TouchDesigner project and server information: the running TouchDesigner build (tdBuild, tdVersion, from app.build/app.version) and, separately, the build the .toe was last saved with (projectSaveBuild, projectSaveVersion; buildMismatch is true when they differ). Also name, folder, FPS, root COMP path and parent shortcut, all open panes (type, owner, viewport position/zoom, selected operators), perform mode, the server and component versions, the connected Claude Desktop bridge version, and transport details.",
    "inputSchema": {"type": "object", "properties": {}},
    "annotations": READ_ONLY,
}

SAVE_PROJECT = {
    "name": "save_project",
    "description": "Save the current TouchDesigner project file. With no path it saves the open file the way TD's own Save does, so when the Increment Filename preference is on it writes the next numbered file. With a path it writes exactly that file, increment or not, and refuses to replace a different existing file unless overwrite is true. Returns the file actually written.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "Optional absolute path to write, exactly as given. Defaults to the currently open project file.",
            },
            "overwrite": {
                "type": "boolean",
                "default": False,
                "description": "Allow path to replace an existing file that is not the open project. TouchDesigner may still ask the user to confirm.",
            },
        },
    },
    "annotations": MUTATING,
}

GET_ERRORS = {
    "name": "get_errors",
    "description": "Get cooking errors and warnings across the project or for a specific operator and its children.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "Optional path to scope error check (checks all children too)",
            }
        },
    },
    "annotations": READ_ONLY,
}

# -- Handlers --


def build_fields(running_build, running_version, save_build, save_version) -> dict:
    """The running TD build and the .toe's save build, named so neither can be
    read as the other (TouchDesigner/TDMCP#12). Running build first."""
    out = {
        "tdBuild": running_build,
        "tdVersion": running_version,
        "projectSaveBuild": save_build,
        "projectSaveVersion": save_version,
    }
    if running_build and save_build and str(running_build) != str(save_build):
        out["buildMismatch"] = True
    return out


def version_fields(server_version, component_version, bridge_version) -> dict:
    """Versions of the pieces a user can mix up (TouchDesigner/TDMCP#9): the
    server code, the component's Version parameter, and the Claude Desktop
    bridge that sent this request, if one did. A mismatch adds a readable
    warning."""
    out = {"serverVersion": server_version}
    warnings = []
    if component_version:
        out["componentVersion"] = component_version
        if component_version != server_version:
            warnings.append(
                "Component Version parameter is {} but the server code is {}; "
                "re-save or update the component.".format(component_version, server_version))
    if bridge_version:
        out["bridgeVersion"] = bridge_version
        if bridge_version != server_version:
            warnings.append(
                "Claude Desktop bridge (tdmcp.mcpb) is {} but the server is {}; "
                "upload the matching derivative_tdmcp.plugin and start a new session.".format(
                    bridge_version, server_version))
    if warnings:
        out["versionWarnings"] = warnings
    return out


def handle_project_info(args: dict, server) -> dict:
    result = {
        "name": project.name,
        "folder": project.folder,
    }
    result.update(build_fields(app.build, app.version, project.saveBuild, project.saveVersion))
    result["cookRate"] = project.cookRate
    result["realTime"] = project.realTime
    try:
        perform = op('/perform')
        if perform and hasattr(perform.par, 'winop'):
            root_op = perform.par.winop.eval()
            if root_op:
                result["rootPath"] = root_op.path
                if hasattr(root_op.par, 'parentshortcut'):
                    ps = root_op.par.parentshortcut.eval()
                    if ps:
                        result["parentShortcut"] = ps
    except Exception:
        pass
    try:
        panes = []
        for p in ui.panes:
            pane_info = {"type": str(p.type).replace("PaneType.", "")}
            if hasattr(p, 'owner') and p.owner:
                pane_info["owner"] = p.owner.path
            if hasattr(p, 'type') and str(p.type) == "PaneType.NETWORKEDITOR":
                if hasattr(p, 'x'):
                    pane_info["x"] = p.x
                if hasattr(p, 'y'):
                    pane_info["y"] = p.y
                if hasattr(p, 'zoom'):
                    pane_info["zoom"] = round(p.zoom, 3)
                if hasattr(p, 'owner') and p.owner:
                    selected = p.owner.selectedChildren
                    if selected:
                        pane_info["selected"] = [
                            {"name": s.name, "path": s.path, "type": s.OPType}
                            for s in selected
                        ]
            if hasattr(p, 'bottomLeft') and hasattr(p, 'topRight'):
                pane_info["bottomLeft"] = list(p.bottomLeft)
                pane_info["topRight"] = list(p.topRight)
            if hasattr(p, 'ratio'):
                pane_info["ratio"] = round(p.ratio, 3)
            panes.append(pane_info)
        result["panes"] = panes
        perform = op('/perform')
        if perform and hasattr(perform.par, 'winopen'):
            result["performMode"] = bool(perform.par.winopen.eval())
        else:
            result["performMode"] = False
    except Exception:
        pass
    port = int(server.ownerComp.par.Port.eval())
    comp_version = ''
    try:
        comp_version = str(server.ownerComp.par.Version.eval()).strip()
    except Exception:
        pass
    result.update(version_fields(
        SERVER_VERSION, comp_version, getattr(server, '_request_bridge', '')))
    result["transport"] = "streamable-http"
    result["port"] = port
    # Feature-config fallback notes (issue #23) — makes degraded config
    # self-diagnosing in any bug report that includes project_info output.
    notes = get_config_notes()
    if notes:
        result["configNotes"] = notes
    return result


def _set_increment(value):
    """Set TD's Increment Filename preference; returns the previous value, or
    None when the preference cannot be reached (then nothing was changed)."""
    try:
        prev = ui.preferences['general.inc']
        ui.preferences['general.inc'] = value
        return prev
    except Exception:
        return None


def _same_file(a, b):
    try:
        return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))
    except Exception:
        return a == b


def handle_save_project(args: dict, server) -> dict:
    """Save to an explicit path — never bare project.save() (#57).

    With no argument TD decides whether it needs a filename, and when it does
    (most reliably for a .toe written by an older build) it raises a modal Save
    As. That dialog blocks TD's main thread, which is the thread serving MCP, so
    every subsequent request hangs with no error until a human dismisses it —
    from the client the server is indistinguishable from crashed. It also lands
    the file under a name the caller never asked for. Passing the path TD would
    have prompted for removes the prompt.

    project.save(path) behaves like the menu Save, not Save As: with the
    Increment Filename preference on, TD bumps the number in whatever path it
    is given and writes that (#67). So an explicit path is written with the
    preference off for the duration, a default save honours the preference,
    and the response reports the file TD actually wrote, read back after the
    save, with success taken from save()'s own return.
    """
    try:
        path = args.get("path")
        current = project.folder + '/' + project.name
        if path:
            if os.path.exists(path) and not _same_file(path, current) and not args.get("overwrite"):
                return error_result(
                    f"{path} exists and is not the open project; pass overwrite=true to replace it",
                    code="file_exists", path=path)
            prev = _set_increment(0)
            try:
                ok = project.save(path)
            finally:
                if prev is not None:
                    _set_increment(prev)
        else:
            ok = project.save(current)
        written = project.folder + '/' + project.name
        if ok is False:
            return error_result(f"Save was declined; {written} was not written",
                                code="save_declined", path=written)
        return {
            "success": True,
            "name": project.name,
            "folder": project.folder,
            "file": written,
        }
    except Exception as e:
        return error_result(str(e), code="internal_error")


def handle_get_errors(args: dict, server) -> dict:
    try:
        path = args.get("path")
        if path:
            target = op(path)
            if not target:
                return error_result(f"Operator not found: {path}", code="operator_not_found", path=path)
            ops_to_check = [target]
            if hasattr(target, 'findChildren'):
                ops_to_check += target.findChildren(maxDepth=10)
        else:
            ops_to_check = root.findChildren(maxDepth=10)

        # Skip operators inside an annotateCOMP — its cloned internals report
        # false-positive errors. Memoize the ancestry verdict by parent path so the
        # whole pass is O(n) amortized, not O(n*depth): once an ancestor is judged,
        # every descendant sharing it short-circuits. Key on path, not id() — TD
        # hands back fresh wrapper objects, so id() is not stable across calls.
        annotate_cache = {}  # parent path -> bool (chain contains an annotateCOMP)

        def _inside_annotate(o):
            chain = []
            p = o.parent()
            result = False
            while p:
                key = p.path
                if key in annotate_cache:
                    result = annotate_cache[key]
                    break
                chain.append(key)
                if p.OPType == 'annotateCOMP':
                    result = True
                    break
                p = p.parent()
            for key in chain:
                annotate_cache[key] = result
            return result

        errors = []
        for o in ops_to_check:
            if _inside_annotate(o):
                continue
            errs = o.errors()
            warns = o.warnings()
            if errs or warns:
                entry = {"path": o.path, "type": o.OPType}
                if errs:
                    entry["errors"] = errs
                if warns:
                    entry["warnings"] = warns
                if errs and "Compile failed" in errs:
                    info_dat = op(o.path + '_info')
                    if info_dat and info_dat.family == "DAT":
                        try:
                            info_text = info_dat.text.strip()
                            if info_text:
                                entry["infoLog"] = info_text
                        except Exception:
                            pass
                errors.append(entry)
        return {"items": errors, "count": len(errors)}
    except Exception as e:
        return error_result(str(e), code="internal_error")


# -- Registration --

TOOL_REGISTRY.register(PROJECT_INFO, handle_project_info)
TOOL_REGISTRY.register(SAVE_PROJECT, handle_save_project)
TOOL_REGISTRY.register(GET_ERRORS, handle_get_errors)
