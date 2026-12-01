"""view_operator tool — capture operator output as PNG image."""

import os

from constants import TRIGGERING, error_result
from registry import TOOL_REGISTRY
# Shared with inspect_values — one implementation, one behavior (was a
# byte-identical copy here that had to be edited in lockstep, see PR #42).
# Job lifecycle (create/busy/retrieve/waitTime) is centralized there too (#30).
from tools_content import (_bump, _capture_busy, _fire_pre_pulses,
                           _frames_wait, _new_capture_job, _retrieve_grid_job)


# -- Schema --

VIEW_OPERATOR = {
    "name": "view_operator",
    "description": "Capture an operator's visual output as a PNG image: returned inline as base64 to Claude Desktop Cowork sessions, or to any client when the component's Inline Images setting is on; otherwise saved to a file whose path is returned. For pixel-value debugging, prefer inspect_values(sample_grid=N) — much cheaper than a full image capture. Use view_operator for final visual checks; default resolution=tiny, bump to low/high only when spatial detail truly matters. Works for any family: TOPs render directly, non-TOPs (COMP, SOP, POP, CHOP, MAT) use the operator viewer. For animated operators, set frames>1 to capture a grid of frames over time — returns a job_id; call again with that job_id after waitTime to retrieve the image. Use delay_frames to wait N frames before capture begins (useful when you just triggered an animation and want it to develop first). Pair with pre_pulses to fire triggers in the same server tick as the capture starts — useful for feedback-reset captures and triggered animations, where separate tool calls would miss the event to MCP round-trip latency.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "Full operator path (e.g., '/project1/render1'). Not needed when retrieving a grid job.",
            },
            "resolution": {
                "type": "string",
                "default": "tiny",
                "description": "Resolution preset, as a pixel budget: 'tiny' (~128x128), 'low' (~640x360), 'high' (~1280x720). The capture keeps the source's aspect ratio, so the returned width/height may differ from the preset. For grid mode, this is per-cell resolution.",
            },
            "frames": {
                "type": "integer",
                "default": 1,
                "description": "Number of frames to capture. 1=single snapshot (default). >1=grid of frames over time (max 9).",
            },
            "step": {
                "type": "integer",
                "default": 10,
                "description": "Frames to skip between captures in grid mode. Higher=more time between snapshots.",
            },
            "delay_frames": {
                "type": "integer",
                "default": 0,
                "description": "Wait N frames before capture begins. Use after triggering an animation/pulse so the capture lands when the action is mid-flight (e.g., delay_frames=60 to start capturing 1 second after triggering at 60fps).",
            },
            "job_id": {
                "type": "string",
                "description": "Retrieve a completed grid capture by job ID. Returned by frames>1 calls.",
            },
            "pre_pulses": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "path": {"type": "string", "description": "Full path to the operator whose par will be pulsed"},
                        "par": {"type": "string", "description": "Parameter name to pulse (typically a Pulse-type par like 'resetpulse', 'start', 'trigger')"},
                    },
                    "required": ["path", "par"],
                },
                "description": "List of pulses to fire in the same server tick as the capture starts — eliminates MCP round-trip latency between trigger and capture. Pulses fire in list order; if any target/par is missing, no pulses fire and no capture runs. Applies to all capture paths (single frame, delay_frames, grid). Capture target does not have to match pulse target (e.g., pulse feedback1.resetpulse, capture downstream composite).",
            },
        },
        "required": [],
    },
    # Not READ_ONLY: pre_pulses can fire arbitrary par.pulse() triggers (#29)
    "annotations": TRIGGERING,
}

# -- Handler --


def _delay_ref():
    """Time reference for run(delayFrames=...).

    /ui/local/time is TouchDesigner's own UI clock and is independent of
    the root timeline, so it keeps counting while the project is paused,
    which is how TD sits for most of an editing session. /sys is not
    independent: measured on 2025.33230, a paused root froze /sys-referenced
    runs and plain delayMilliSeconds too, while /ui-referenced runs fired.
    None outside TD, where run() is stubbed anyway."""
    try:
        return op('/ui')
    except Exception:
        return None


def _resolve_cache_dir(server):
    """Where non-inline captures land, or None when unavailable.

    Blank Image Cache Path (the shipped default): TDMCP's per-user state
    folder, cache/<port>, created on demand and pruned on server start (#68).
    Captures are consumed by the agent within seconds, so they never belong
    beside an unsaved project. An absolute value is used as given; a relative
    value stays project-relative, as before.
    """
    value = (server.ownerComp.par.Imagecachepath.eval() or '').strip()
    if not value:
        return server.ImageCacheDir()
    if os.path.isabs(value):
        cache_dir = value.replace('\\', '/')
    else:
        cache_dir = _join_posix(project.folder, value)
    try:
        os.makedirs(cache_dir, exist_ok=True)
    except OSError as e:
        try:
            server.ownerComp.op('tools').mod.tools_parameters.note_config_fallback(
                'image_cache', 'Image cache folder unwritable ({}): {}'.format(cache_dir, e), server)
        except Exception:
            pass
        return None
    return cache_dir


def _join_posix(*parts) -> str:
    """os.path.join normalized to forward slashes. project.folder already
    comes back slash-style; without this, joins append backslashes on Windows
    and clients receive mixed-separator paths (#50). Forward slashes are valid
    for every consumer here, including open() and os.makedirs."""
    return os.path.join(*parts).replace('\\', '/')


def _capture_run_code(server, job_id, capture_op_path, payload_expr,
                      save_stmt="pass", cleanup="pass") -> str:
    """Deferred-capture run() code: cook + saveByteArray the capture op, then
    complete the job through the ext guard methods (#30) — so a late callback
    can't resurrect a dead job, and an exception becomes a terminal failed
    job the caller can retrieve instead of a silent forever-pending one.
    `b` (the PNG byte array) is in scope for save_stmt and payload_expr."""
    ext_path = server.ownerComp.path.replace("'", "\\'")
    return (
        f"ext = op('{ext_path}').ext.MCPServerExt\n"
        f"try:\n"
        f"    import base64\n"
        f"    v = op('{capture_op_path}')\n"
        f"    v.cook(force=True)\n"
        f"    b = v.saveByteArray('.png')\n"
        f"    {save_stmt}\n"
        f"    ext.CompleteCaptureJob('{job_id}', {payload_expr})\n"
        f"except Exception as e:\n"
        f"    ext.FailCaptureJob('{job_id}', e)\n"
        f"finally:\n"
        f"    {cleanup}\n"
    )


# Longest edge we will ever emit. A 4000x40 TOP would otherwise ask for a
# 4000px-wide capture once its aspect is honoured, for no added detail.
_MAX_CAPTURE_EDGE = 2048


def _native_size(target):
    """The source's own pixel dimensions, or None when it has no meaningful aspect.

    TOPs carry their resolution directly. Panel COMPs carry the panel's size,
    which is what opviewerTOP renders. Everything else (CHOPs, SOPs, DATs,
    non-panel COMPs) gets a generic node viewer whose shape is the viewer's,
    not the operator's, so the preset shape stands.
    """
    if target.family == "TOP" or (target.family == "COMP"
                                  and getattr(target, 'isPanel', False)):
        # Panel COMPs report float dimensions; the capture size must be int
        # or it reaches the JSON response as 868.0.
        native = (int(target.width), int(target.height))
    else:
        return None
    return native if native[0] >= 1 and native[1] >= 1 else None


def _capture_size(target, w, h):
    """Reshape a preset to the source's aspect, keeping its pixel budget (#49).

    The presets are fixed 16:9, so a square panel was letterboxed through the
    TOP path (black bars, and image pixels no longer map to panel u/v) and
    stretched through the opviewer path (a 868x888 panel came back as 1280x720,
    visibly squashed). Deriving the shape from the source costs the same number
    of pixels and removes both.
    """
    native = _native_size(target)
    if not native:
        return w, h
    nw, nh = native
    aspect = nw / nh
    cw = int(round((w * h * aspect) ** 0.5))
    ch = int(round(cw / aspect)) if aspect else h
    # Never upscale: a source smaller than its budget is captured as itself,
    # which is both sharper and cheaper than an interpolated enlargement.
    if cw > nw:
        cw, ch = nw, nh
    if max(cw, ch) > _MAX_CAPTURE_EDGE:
        scale = _MAX_CAPTURE_EDGE / max(cw, ch)
        cw, ch = int(round(cw * scale)), int(round(ch * scale))
    return max(1, cw), max(1, ch)


# Added to a capture saved to a file for a client that may not be able to
# open it (any agent but Claude Code). Kept short: it rides on every capture.
FILE_NOTE = (
    "Saved to a file, not returned inline. If you cannot open local files, ask "
    "the user to turn on Inline Images (base64) on the TDMCP component's Tune page.")


def _image_mode(server):
    """How this request gets its capture: 'inline', 'file' or 'file_note'.

    Inline Images on: inline for everyone. Off: a session through the Claude
    Desktop bridge that is not Claude Code (a Desktop Cowork session)
    gets the image inline anyway, since it cannot open files and a path is
    useless to it. Claude Code, by any route, reads the file and gets the
    path alone, which costs a line until it chooses to look. Any other client
    gets the path with a short note naming the setting."""
    if bool(server.ownerComp.par.Inlineimages.eval()):
        return 'inline'
    get_name = getattr(server, 'RequestClientName', None)
    name = (get_name() if callable(get_name) else '') or ''
    # 'claude-code' at initialize; 'Claude Code (...)' as a registered name.
    if name.lower().replace(' ', '-').startswith('claude-code'):
        return 'file'
    if getattr(server, '_request_bridge', ''):
        return 'inline'
    return 'file_note'


def _with_file_note(result, mode='file_note'):
    """Add FILE_NOTE to a file-only capture result in 'file_note' mode; leave
    everything else untouched."""
    if (mode == 'file_note' and isinstance(result, dict) and result.get("file")
            and "_image" not in result):
        result = dict(result)
        result["note"] = FILE_NOTE
    return result


def handle_view_operator(args: dict, server) -> dict:
    mode = _image_mode(server)
    return _with_file_note(_view_operator(args, server, mode == 'inline'), mode)


def _view_operator(args: dict, server, inline: bool) -> dict:
    path = args.get("path", "")
    resolution = args.get("resolution", "tiny")
    frames = int(args.get("frames", 1) or 1)
    step = int(args.get("step", 10) or 10)
    delay_frames = max(0, int(args.get("delay_frames", 0) or 0))
    job_id = args.get("job_id")
    pre_pulses = args.get("pre_pulses")

    # --- Job retrieval mode (grids + deferred single frames) ---
    if job_id:
        return _retrieve_grid_job(server, job_id)

    try:
        target = op(path)
        if not target:
            return error_result(f"Operator not found: {path}", code="operator_not_found", path=path)

        view = server.ownerComp.op('view')
        if not view:
            return error_result("view baseCOMP not found in MCPServerHTTP", code="not_found")

        # Resolution presets — unknown/typo'd value fails safe to tiny (fewest tokens)
        res_map = {"tiny": (128, 128), "low": (640, 360), "high": (1280, 720)}
        w, h = res_map.get(resolution, (128, 128))
        # The preset is a pixel budget; the source's aspect is the shape (#49).
        # Grid mode keeps its own square-ish cells below and is unaffected.
        w, h = _capture_size(target, w, h)

        # Cache directory (used when not inline)
        cache_dir = None
        if not inline:
            cache_dir = _resolve_cache_dir(server)
            if cache_dir is None:
                return error_result(
                    "Image cache folder unavailable (see Config Status); turn Inline Images on",
                    code="cache_unavailable")

        # Validate the complete capture network for the requested mode BEFORE
        # firing any pre_pulses — a missing helper op must not leave triggers
        # half-fired with no capture to frame them (#29).
        if frames <= 1:
            required = ['resize_helper'] if target.family == "TOP" else ['opviewer']
        else:
            required = ['grid_shader', 'grid_select', 'grid_feedback', 'grid_out']
            if target.family != "TOP":
                required.append('opviewer')
        missing = [n for n in required if not view.op(n)]
        if missing:
            return error_result(f"Capture network ops not found in view: {', '.join(missing)}",
                                code="not_found")

        # One capture at a time (#30): every path below mutates the shared
        # view helper network (selectors, resolution, feedback, shader
        # uniforms), and a pending deferred job re-reads that state when its
        # run() fires. Checked before pre_pulses so a refused call fires
        # nothing.
        busy = _capture_busy(server)
        if busy:
            return busy

        # Fire pre_pulses in this tick — applies uniformly to sync single-frame,
        # deferred single-frame, and grid paths below. Must happen BEFORE any
        # cook(force=True) or run() scheduling so the capture frames the event.
        err = _fire_pre_pulses(pre_pulses)
        if err:
            return err

        # --- Single frame mode ---
        if frames <= 1:
            target.cook(force=True)

            if target.family == "TOP":
                helper = view.op('resize_helper')
                setattr(helper.par, 'top', target.path)
                setattr(helper.par, 'resolutionw', w)
                setattr(helper.par, 'resolutionh', h)

                # Synchronous fast path when no delay requested
                if delay_frames <= 0:
                    helper.cook(force=True)
                    byte_array = helper.saveByteArray('.png')
                else:
                    # Defer capture so caller can let an animation develop first
                    helper_path = helper.path.replace("'", "\\'")
                    safe_path = path.replace("'", "\\'")
                    view_job_id = f"view_{target.name}_{_bump(server)}"
                    waitTime = _frames_wait(delay_frames)
                    _new_capture_job(server, view_job_id, waitTime)
                    if inline:
                        payload = (f"{{'success': True, 'path': '{safe_path}', "
                                   f"'resolution': {{'width': {w}, 'height': {h}}}, "
                                   f"'_image': {{'data': base64.b64encode(b).decode('ascii'), 'mimeType': 'image/png'}}}}")
                        run(_capture_run_code(server, view_job_id, helper_path, payload),
                            delayRef=_delay_ref(), delayFrames=delay_frames)
                        return {
                            "status": "capturing",
                            "job_id": view_job_id,
                            "path": path,
                            "resolution": {"width": w, "height": h},
                            "waitTime": waitTime,
                        }
                    else:
                        os.makedirs(cache_dir, exist_ok=True)
                        filepath = _join_posix(cache_dir, target.name + '.png')
                        fp_escaped = filepath.replace('\\', '\\\\').replace("'", "\\'")
                        payload = (f"{{'success': True, 'path': '{safe_path}', "
                                   f"'file': '{fp_escaped}', "
                                   f"'resolution': {{'width': {w}, 'height': {h}}}}}")
                        run(_capture_run_code(
                                server, view_job_id, helper_path, payload,
                                save_stmt=f"f = open('{fp_escaped}', 'wb'); f.write(b); f.close()"),
                            delayRef=_delay_ref(), delayFrames=delay_frames)
                        return {
                            "success": True,
                            "path": path,
                            "file": filepath,
                            "job_id": view_job_id,
                            "resolution": {"width": w, "height": h},
                            "waitTime": waitTime,
                        }
            else:
                # Non-TOPs need a real cook cycle for the opviewer to render.
                # Set up the viewer now; defer the capture by a few frames (+ requested delay).
                viewer = view.op('opviewer')
                setattr(viewer.par, 'opviewer', target.path)
                setattr(viewer.par, 'resolutionw', w)
                setattr(viewer.par, 'resolutionh', h)
                viewer.cook(force=True)

                viewer_path = viewer.path.replace("'", "\\'")
                safe_path = path.replace("'", "\\'")
                capture_delay = 3 + delay_frames
                view_job_id = f"view_{target.name}_{_bump(server)}"
                waitTime = _frames_wait(capture_delay, pad=0.1)
                _new_capture_job(server, view_job_id, waitTime)

                if inline:
                    payload = (f"{{'success': True, 'path': '{safe_path}', "
                               f"'resolution': {{'width': {w}, 'height': {h}}}, "
                               f"'_image': {{'data': base64.b64encode(b).decode('ascii'), 'mimeType': 'image/png'}}}}")
                    run(_capture_run_code(server, view_job_id, viewer_path, payload),
                        delayRef=_delay_ref(), delayFrames=capture_delay)
                    return {
                        "status": "capturing",
                        "job_id": view_job_id,
                        "path": path,
                        "resolution": {"width": w, "height": h},
                        "waitTime": waitTime,
                    }
                else:
                    os.makedirs(cache_dir, exist_ok=True)
                    filepath = _join_posix(cache_dir, target.name + '.png')
                    fp_escaped = filepath.replace('\\', '\\\\').replace("'", "\\'")
                    payload = (f"{{'success': True, 'path': '{safe_path}', "
                               f"'file': '{fp_escaped}', "
                               f"'resolution': {{'width': {w}, 'height': {h}}}}}")
                    run(_capture_run_code(
                            server, view_job_id, viewer_path, payload,
                            save_stmt=f"f = open('{fp_escaped}', 'wb'); f.write(b); f.close()"),
                        delayRef=_delay_ref(), delayFrames=capture_delay)
                    # waitTime was previously missing on this path (#30)
                    return {
                        "success": True,
                        "path": path,
                        "file": filepath,
                        "job_id": view_job_id,
                        "resolution": {"width": w, "height": h},
                        "waitTime": waitTime,
                    }

            if inline:
                import base64
                return {
                    "success": True,
                    "path": path,
                    "resolution": {"width": w, "height": h},
                    "_image": {
                        "data": base64.b64encode(byte_array).decode('ascii'),
                        "mimeType": "image/png",
                    },
                }
            else:
                os.makedirs(cache_dir, exist_ok=True)
                filepath = _join_posix(cache_dir, target.name + '.png')
                with open(filepath, 'wb') as f:
                    f.write(byte_array)
                return {
                    "success": True,
                    "path": path,
                    "file": filepath,
                    "resolution": {"width": w, "height": h},
                }

        # --- Grid mode (multiple frames, async) ---
        frames = min(frames, 9)

        # Grid dimensions
        if frames <= 3:
            cols, rows = frames, 1
        elif frames == 4:
            cols, rows = 2, 2
        elif frames <= 6:
            cols, rows = 3, 2
        else:
            cols, rows = 3, 3

        # Per-cell resolution for grids (use tiny by default)
        cell_res = {"high": (640, 360), "low": (320, 180), "tiny": (320, 180)}
        cellW, cellH = cell_res.get(resolution, (320, 180))
        totalW = cols * cellW
        totalH = rows * cellH

        shader = view.op('grid_shader')
        sel = view.op('grid_select')
        fb = view.op('grid_feedback')
        out = view.op('grid_out')

        if not all([shader, sel, fb, out]):
            return error_result("Grid capture network not found in view", code="not_found")

        # Configure grid shader resolution
        setattr(shader.par, 'outputresolution', 'custom')
        setattr(shader.par, 'resolutionw', totalW)
        setattr(shader.par, 'resolutionh', totalH)

        # Set grid uniforms
        setattr(shader.par, 'vec1valuex', cols)   # uGridCols
        setattr(shader.par, 'vec2valuex', rows)   # uGridRows
        setattr(shader.par, 'vec0valuex', -1)     # uCurrentCell (idle)

        # Point select at source
        if target.family == "TOP":
            setattr(sel.par, 'top', target.path)
        else:
            viewer = view.op('opviewer')
            setattr(viewer.par, 'opviewer', target.path)
            setattr(viewer.par, 'resolutionw', cellW)
            setattr(viewer.par, 'resolutionh', cellH)
            setattr(sel.par, 'top', viewer.path)

        # Reset feedback and force-cook the chain so first cell has valid data
        fb.par.resetpulse.pulse()
        target.cook(force=True)
        sel.cook(force=True)
        out.cook(force=True)

        # Schedule cell fills via run() — shifted by delay_frames so caller can let
        # an animation develop before the first cell is captured.
        shader_path = shader.path.replace("'", "\\'")
        out_path = out.path.replace("'", "\\'")
        sel_path = sel.path.replace("'", "\\'")
        for i in range(frames):
            run(f"s = op('{shader_path}'); s.par.vec0valuex.val = {i}; op('{out_path}').cook(force=True)",
                delayRef=_delay_ref(), delayFrames=delay_frames + i * step + 2)
            run(f"s = op('{shader_path}'); s.par.vec0valuex.val = -1; op('{out_path}').cook(force=True)",
                delayRef=_delay_ref(), delayFrames=delay_frames + i * step + 3)

        save_frame = delay_frames + (frames - 1) * step + 5
        safe_path = path.replace("'", "\\'")
        grid_job_id = f"grid_{target.name}_{_bump(server)}"
        waitTime = _frames_wait(save_frame, pad=0.3)
        _new_capture_job(server, grid_job_id, waitTime)
        cleanup = f"op('{sel_path}').par.top = ''; op('{shader_path}').par.vec0valuex.val = -1"

        if inline:
            payload = (f"{{'success': True, 'path': '{safe_path}', 'frames': {frames}, "
                       f"'resolution': {{'width': {totalW}, 'height': {totalH}}}, "
                       f"'_image': {{'data': base64.b64encode(b).decode('ascii'), 'mimeType': 'image/png'}}}}")
            run(_capture_run_code(server, grid_job_id, out_path, payload, cleanup=cleanup),
                delayRef=_delay_ref(), delayFrames=save_frame)
            return {
                "status": "capturing",
                "job_id": grid_job_id,
                "path": path,
                "frames": frames,
                "resolution": {"width": totalW, "height": totalH},
                "waitTime": waitTime,
            }
        else:
            # Save to file
            os.makedirs(cache_dir, exist_ok=True)
            filepath = _join_posix(cache_dir, target.name + '_grid.png')
            fp_escaped = filepath.replace('\\', '\\\\').replace("'", "\\'")
            payload = (f"{{'success': True, 'path': '{safe_path}', 'frames': {frames}, "
                       f"'file': '{fp_escaped}', "
                       f"'resolution': {{'width': {totalW}, 'height': {totalH}}}}}")
            run(_capture_run_code(
                    server, grid_job_id, out_path, payload, cleanup=cleanup,
                    save_stmt=f"f = open('{fp_escaped}', 'wb'); f.write(b); f.close()"),
                delayRef=_delay_ref(), delayFrames=save_frame)
            return {
                "success": True,
                "path": path,
                "file": filepath,
                "job_id": grid_job_id,
                "frames": frames,
                "resolution": {"width": totalW, "height": totalH},
                "waitTime": waitTime,
            }

    except Exception as e:
        return error_result(str(e), code="internal_error")


# -- Registration --

TOOL_REGISTRY.register(VIEW_OPERATOR, handle_view_operator)
