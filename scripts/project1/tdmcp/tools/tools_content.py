"""Content tools — dat_content, annotation, inspect_values."""

import json
import os
import time

from constants import CREATING, MUTATING, READ_ONLY, TRIGGERING, error_result
from registry import TOOL_REGISTRY

# Root folder (relative to the project .toe) for code DATs auto-synced to disk by
# set_dat_content (Python, GLSL, etc.). Single source of truth — change to relocate
# synced code (was "src"). Kept local to its only consumer so a constants.py <-> DAT
# sync drift can't break the import.
CODE_ROOT = "code"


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


def _bump(server) -> int:
    """Monotonic per-session job-id counter. Guarantees unique ids — on
    Windows time.time_ns() can repeat for rapid successive calls."""
    server._job_seq = getattr(server, '_job_seq', 0) + 1
    return server._job_seq


# -- Async capture job lifecycle (#30) --
#
# One record shape for every deferred capture (view_operator grids/singles,
# inspect_values CHOP recording):
#   {status: 'capturing'|'done'|'failed', created, deadline, completed?,
#    payload?, error?}
# The deferred run() completes jobs only through MCPServerExt.CompleteCaptureJob
# / FailCaptureJob, which refuse to touch anything not currently 'capturing' —
# so a callback can never resurrect a timed-out or evicted job.

JOB_COMPLETED_TTL = 120.0   # abandoned finished payloads evicted after this
JOB_GRACE = 5.0             # slack past the scheduled completion time


def _fps() -> float:
    """Project cook rate — deferred-capture schedules must not assume 60."""
    try:
        return float(project.cookRate) or 60.0
    except Exception:
        return 60.0


def _frames_wait(delay_frames: float, pad: float = 0.2) -> float:
    """Suggested client wait for a capture scheduled delay_frames ahead."""
    return round((delay_frames + 1) / _fps() + pad, 2)


def _new_capture_job(server, job_id: str, expected_seconds: float) -> None:
    """Register a capture job whose deadline derives from its own schedule —
    a 60s CHOP recording or a long delay_frames grid must not hit a fixed
    30s cutoff."""
    now = time.time()
    server._grid_jobs[job_id] = {
        "status": "capturing",
        "created": now,
        "deadline": now + expected_seconds + JOB_GRACE,
    }


def _capture_busy(server) -> "dict | None":
    """Lease check: deferred captures share the view helper network
    (selectors, resolution, feedback, shader state), so only one may be in
    flight. Returns a structured busy error, or None when free."""
    now = time.time()
    for k, j in server._grid_jobs.items():
        if j.get("status") == "capturing" and now <= j.get("deadline", 0):
            return error_result(
                f"A capture is already in progress ({k}) — retrieve it with "
                "job_id or retry after it completes.",
                code="capture_busy", job_id=k,
                retry_after=round(max(0.1, j.get("deadline", now) - now), 2))
    return None


def _evict_finished_jobs(server) -> None:
    """Drop finished payloads nobody collected. Timestamps survive completion
    (the old code replaced the whole record, so 'created' vanished and
    abandoned images lived forever)."""
    now = time.time()
    for k in [k for k, j in server._grid_jobs.items()
              if j.get("status") != "capturing"
              and now - j.get("completed", j.get("created", now)) > JOB_COMPLETED_TTL]:
        del server._grid_jobs[k]

# -- Schemas --

GET_DAT_CONTENT = {
    "name": "get_dat_content",
    "description": "Read the content of a DAT operator. Returns text for text DATs, or rows for table DATs. For large tables, page with offset/limit.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Full path to a DAT operator"},
            "offset": {"type": "integer", "default": 0, "description": "Table DATs: first row to return (0-based). Ignored for text DATs."},
            "limit": {"type": "integer", "default": 0, "description": "Table DATs: max rows to return from offset (0 = all)."},
        },
        "required": ["path"],
    },
    "annotations": READ_ONLY,
}

SET_DAT_CONTENT = {
    "name": "set_dat_content",
    "description": "Write or edit DAT content. Use `text` for text DATs, `rows` for table DATs. Use `old_string`+`new_string` to edit existing content in-place (like a diff — only sends the changed part). Use `file_content` to write to an external file and sync the DAT to it. Edit mode auto-detects file-synced DATs.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Full path to a DAT operator"},
            "text": {"type": "string", "description": "Text content to write (for text DATs)"},
            "rows": {"type": "array", "items": {"type": "array", "items": {"type": "string"}}, "description": "Table rows to write (for table DATs)"},
            "file_content": {"type": "string", "description": "Write content to external file + sync DAT to it. For shaders/scripts that should live on disk."},
            "file_type": {"type": "string", "default": "glsl", "description": "File type when using file_content: 'glsl', 'py', or 'dat'"},
            "file_path": {"type": "string", "description": "Override auto-generated file path (relative to project folder) when using file_content"},
            "old_string": {"type": "string", "description": "Edit mode: text to find and replace in existing content (must be unique unless replace_all=true)"},
            "new_string": {"type": "string", "description": "Edit mode: replacement text (use with old_string)"},
            "replace_all": {"type": "boolean", "default": False, "description": "Edit mode: replace all occurrences of old_string (default: first match only)"},
        },
        "required": ["path"],
    },
    "annotations": MUTATING,
}

INSPECT_VALUES = {
    "name": "inspect_values",
    "description": "Inspect runtime values of an operator. Auto-detects family. CHOP: channel names and current values (set include_samples=true for full numpy arrays on multi-sample CHOPs; set record_seconds=N to record a future time window into a trailCHOP and return the series async — returns a job_id, call again with that job_id after waitTime; pair with pre_pulses to fire triggers same-tick so the capture window frames a triggered event instead of missing it to MCP latency). TOP: resolution, pixel format, optional single-pixel sample OR sample_grid for a downsampled NxN RGBA overview with per-channel stats — much cheaper than view_operator for debugging. SOP: point/prim/vertex counts. DAT: row/col counts. POP: point count, attribute names/types/values (sampled), and which attributes changed in this operator.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Full operator path. Not needed when retrieving a record job."},
            "sample_x": {"type": "number", "description": "TOP pixel sample X coordinate (normalized 0-1)"},
            "sample_y": {"type": "number", "description": "TOP pixel sample Y coordinate (normalized 0-1)"},
            "sample_grid": {"type": "integer", "default": 0, "description": "TOP: return downsampled NxN RGBA grid (e.g., 8 gives 8x8=64 samples) with per-channel min/max/mean stats. Useful for debugging without view_operator token cost."},
            "channel": {"type": "string", "description": "CHOP channel name to read (omit for all channels). In record mode, filters the trail to only this channel."},
            "include_samples": {"type": "boolean", "default": False, "description": "CHOP: return full sample arrays via numpyArray() for multi-sample CHOPs instead of single eval() values. Can be large for high-sample-count CHOPs."},
            "record_seconds": {"type": "number", "description": "CHOP: record the next N seconds of samples into a trailCHOP and return the series async. Returns {status:'capturing', job_id, waitTime}; call again with job_id to collect. Clamped to [0.1, 60] seconds. Useful for verifying whether a CHOP actually ticks per-frame, is smooth/quantized, or fires on every change."},
            "job_id": {"type": "string", "description": "Retrieve a completed record_seconds capture by job ID. Returned by record_seconds calls."},
            "pre_pulses": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "path": {"type": "string", "description": "Full path to the operator whose par will be pulsed"},
                        "par": {"type": "string", "description": "Parameter name to pulse (typically a Pulse-type par like 'start', 'initialize', 'resetpulse')"},
                    },
                    "required": ["path", "par"],
                },
                "description": "Only honored with record_seconds. List of pulses to fire in the same server tick as the capture window opens — eliminates MCP round-trip latency between trigger and capture start. Pulses fire in list order; if any target/par is missing, no pulses fire and no capture starts. Capture target does not have to match pulse target (e.g., pulse timer1.start, record downstream null_anim).",
            },
            "max_points": {"type": "integer", "default": 100, "description": "POP: max number of point values to return per attribute. Even-spaced sampling when numPoints exceeds this. Hard ceiling 10000."},
            "attributes": {"type": "array", "items": {"type": "string"}, "description": "POP: optional list of attribute names to return (e.g., ['P','Cd']). Omit for all attributes."},
            "preview_rows": {"type": "integer", "default": 0, "description": "DAT: include the first N rows of a table DAT as a preview (0 = none)."},
        },
        "required": [],
    },
    # Not READ_ONLY: pre_pulses can fire arbitrary par.pulse() triggers (#29)
    "annotations": TRIGGERING,
}

ANNOTATION = {
    "name": "annotation",
    "description": "Create or edit a network box annotation. Provide `parent_path` to create a new annotation, or `path` to edit an existing one.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "parent_path": {"type": "string", "description": "Create mode: parent COMP to create annotation in (e.g., '/project1')"},
            "path": {"type": "string", "description": "Edit mode: full path to existing annotateCOMP (e.g., '/project1/annotate1')"},
            "comment": {"type": "string", "description": "Text label for the network box (required for create)"},
            "nodeX": {"type": "integer", "default": 0, "description": "X position"},
            "nodeY": {"type": "integer", "default": 0, "description": "Y position"},
            "width": {"type": "integer", "default": 400, "description": "Box width"},
            "height": {"type": "integer", "default": 200, "description": "Box height"},
            "color": {"type": "array", "items": {"type": "number"}, "description": "RGB color as [r, g, b] with values 0-1"},
        },
    },
    "annotations": CREATING,
}

# -- Handlers --


def handle_get_dat_content(args: dict, server) -> dict:
    return _get_dat_content(args.get("path", ""),
                            offset=int(args.get("offset", 0)),
                            limit=int(args.get("limit", 0)))


def handle_set_dat_content(args: dict, server) -> dict:
    file_content = args.get("file_content")
    old_string = args.get("old_string")
    text = args.get("text")
    rows = args.get("rows")
    if old_string is not None:
        return _edit_dat_content(args)
    elif file_content is not None:  # presence, not truthiness — "" empties a file (#26)
        return _set_dat_file(args.get("path", ""), file_content, file_type=args.get("file_type", "glsl"), file_path=args.get("file_path"))
    elif text is not None or rows is not None:
        return _set_dat_content(args.get("path", ""), text=text, rows=rows)
    else:
        return error_result("Provide 'text', 'rows', 'file_content', or 'old_string'+'new_string' to set content", code="invalid_argument")


def _retrieve_grid_job(server, job_id: str) -> dict:
    """Job-retrieval mode (shared by view_operator and inspect_values):
    return a finished capture payload, a capturing status, or a structured
    error. Evicts abandoned finished jobs on the way."""
    _evict_finished_jobs(server)
    now = time.time()
    job = server._grid_jobs.get(job_id)
    if not job:
        return error_result(f"Unknown job: {job_id}", code="not_found", job_id=job_id)
    if job.get("status") == "capturing":
        if now > job.get("deadline", job.get("created", now) + 30.0):
            server._grid_jobs.pop(job_id, None)
            return error_result(f"Capture job timed out: {job_id}", code="timeout", job_id=job_id)
        return {"status": "capturing", "job_id": job_id,
                "waitTime": round(max(0.1, job.get("deadline", now) - now), 2)}
    if job.get("status") == "failed":
        server._grid_jobs.pop(job_id, None)
        return error_result(f"Capture failed: {job.get('error', 'unknown')}",
                            code="capture_failed", job_id=job_id)
    return server._grid_jobs.pop(job_id).get("payload", {})


def _inspect_chop(target, args: dict) -> dict:
    """CHOP branch of inspect_values: channel values, sample arrays, metadata.
    Returns fields to merge into the result, or an error dict."""
    channel = args.get("channel")
    include_samples = args.get("include_samples", False)
    channels = {}
    if channel:
        ch = target.chan(channel)
        if ch is None:
            return error_result(f"Channel not found: {channel}", code="not_found", channel=channel)
        if include_samples and target.numSamples > 1:
            try:
                arr = target.numpyArray()
                idx = [c.name for c in target.chans()].index(channel)
                channels[channel] = arr[idx].tolist()
            except Exception:
                channels[channel] = [ch[i] for i in range(target.numSamples)]
        else:
            channels[channel] = ch.eval()
    elif include_samples and target.numSamples > 1:
        try:
            arr = target.numpyArray()
            for i, ch in enumerate(target.chans()):
                channels[ch.name] = arr[i].tolist()
        except Exception:
            for ch in target.chans():
                channels[ch.name] = [ch[i] for i in range(target.numSamples)]
    else:
        for ch in target.chans():
            channels[ch.name] = ch.eval()
    fields = {"channels": channels, "numChans": target.numChans, "numSamples": target.numSamples}
    try:
        fields["sampleRate"] = target.sampleRate
    except Exception:
        pass
    return fields


def _inspect_top(target, args: dict) -> dict:
    """TOP branch of inspect_values: resolution, format, grid/point sampling."""
    fields = {"resolution": {"width": target.width, "height": target.height}}
    if hasattr(target, 'pixelFormat'):
        fields["pixelFormat"] = str(target.pixelFormat)
    sample_grid = args.get("sample_grid", 0)
    sample_x = args.get("sample_x")
    sample_y = args.get("sample_y")
    if sample_grid and sample_grid > 0:
        fields.update(_top_sample_grid(target, sample_grid))
    elif sample_x is not None and sample_y is not None:
        color = target.sample(x=sample_x, y=sample_y)
        fields["sample"] = {"x": sample_x, "y": sample_y, "r": color[0], "g": color[1], "b": color[2], "a": color[3]}
    return fields


def _inspect_sop(target, args: dict) -> dict:
    """SOP branch of inspect_values: geometry counts."""
    return {"geometry": {"numPoints": target.numPoints, "numPrims": target.numPrims,
                         "numVertices": target.numVertices}}


def _inspect_pop(target, args: dict) -> dict:
    """POP branch of inspect_values: sampled point attributes."""
    num_points = target.numPoints()
    attr_filter = args.get("attributes")
    max_points = min(int(args.get("max_points", 100)), 10000)
    indices, stride = _pop_sample_indices(num_points, max_points)
    attrs = {}
    for attr in target.pointAttributes:
        if attr_filter and attr.name not in attr_filter:
            continue
        entry = {"type": _format_pop_type(attr)}
        if num_points > 0:
            try:
                entry["values"] = _pop_sample_values(target, attr.name, indices)
            except Exception as e:
                entry["valuesError"] = str(e)
        attrs[attr.name] = entry
    return {
        "numPoints": num_points,
        "sampledPoints": len(indices),
        "sampledStride": stride,
        "pointAttributes": attrs,
        "pointAttributesChanged": list(target.pointAttributesChanged),
    }


def _inspect_dat(target, args: dict) -> dict:
    """DAT branch of inspect_values: table dimensions and optional preview."""
    fields = {"rows": target.numRows, "cols": target.numCols}
    preview_rows = int(args.get("preview_rows", 0))
    if preview_rows > 0 and getattr(target, "isTable", False):
        n = min(preview_rows, target.numRows)
        fields["preview"] = [[target[ri, ci].val for ci in range(target.numCols)]
                             for ri in range(n)]
        fields["previewRows"] = n
    return fields


_INSPECT_BY_FAMILY = {
    "CHOP": _inspect_chop,
    "TOP": _inspect_top,
    "SOP": _inspect_sop,
    "POP": _inspect_pop,
    "DAT": _inspect_dat,
}


def handle_inspect_values(args: dict, server) -> dict:
    try:
        # Job retrieval mode (record_seconds capture)
        job_id = args.get("job_id")
        if job_id:
            return _retrieve_grid_job(server, job_id)

        path = args.get("path", "")
        if not path:
            return error_result("path is required (or provide job_id to retrieve a record job)", code="invalid_argument")
        target = op(path)
        if not target:
            return error_result(f"Operator not found: {path}", code="operator_not_found", path=path)

        # CHOP record-over-time mode
        record_seconds = args.get("record_seconds")
        if record_seconds and target.family == "CHOP":
            return _start_chop_record(server, target, path, float(record_seconds),
                                      args.get("channel"), pre_pulses=args.get("pre_pulses"))

        result = {"path": path, "family": target.family}
        inspect = _INSPECT_BY_FAMILY.get(target.family)
        if inspect:
            fields = inspect(target, args)
            if "error" in fields:
                return fields
            result.update(fields)
        return result
    except Exception as e:
        return error_result(str(e), code="internal_error")


def handle_annotation(args: dict, server) -> dict:
    parent_path = args.get("parent_path")
    path = args.get("path")
    if parent_path:
        return _create_annotation(args)
    elif path:
        return _edit_annotation(args)
    else:
        return error_result("Provide parent_path (create) or path (edit)", code="invalid_argument")


# -- Internal helpers --


def _fire_pre_pulses(pre_pulses) -> "dict | None":
    """Fire a list of {path, par} pulses in order. Returns error dict on failure, None on success.

    Validates every entry before firing any pulse — if any target/par is missing,
    nothing fires. This matches the documented atomicity guarantee: partial pulse
    firing would leave the TD graph in an intermediate state the caller didn't ask for.
    """
    if not pre_pulses:
        return None
    resolved = []
    for spec in pre_pulses:
        target_path = spec.get("path")
        par_name = spec.get("par")
        if not target_path or not par_name:
            return error_result("pre_pulses entries require both 'path' and 'par'", code="invalid_argument")
        target = op(target_path)
        if not target:
            return error_result(f"pre_pulse target not found: {target_path}", code="operator_not_found", path=target_path)
        par = getattr(target.par, par_name, None)
        if par is None:
            return error_result(f"pre_pulse par not found: {target_path}.{par_name}", code="parameter_not_found", parameter=par_name, path=target_path)
        resolved.append((target_path, par_name, par))
    for target_path, par_name, par in resolved:
        try:
            par.pulse()
        except Exception as e:
            return error_result(f"pre_pulse failed: {target_path}.{par_name} — {e}", code="internal_error")
    return None


def _start_chop_record(server, target, path, record_seconds, channel, pre_pulses=None):
    """Drive /MCPServer/View trail chain to record N seconds of the target CHOP.

    Schedules a deferred run() that reads timeseries.numpyArray() and stashes
    the result in server._grid_jobs keyed by job_id. Caller retrieves by
    re-calling inspect_values with job_id.
    """
    record_seconds = max(0.1, min(record_seconds, 60.0))

    view = server.ownerComp.op('view')
    if not view:
        return error_result("view baseCOMP not found in MCPServer", code="not_found")
    sel = view.op('select_chop')
    trail = view.op('trail_time')
    ts = view.op('timeseries')
    if not all([sel, trail, ts]):
        return error_result("Trail capture network not found in view (need select_chop, trail_time, timeseries)", code="not_found")

    # One capture at a time — the trail chain is shared state (#30). Checked
    # before pre_pulses so a refused call fires nothing.
    busy = _capture_busy(server)
    if busy:
        return busy

    # Only after the full capture network is validated — a missing trail chain
    # must not leave triggers fired with no recording to frame them (#29).
    err = _fire_pre_pulses(pre_pulses)
    if err:
        return err

    # Configure capture chain. selectCHOP's OP-param name varies across TD
    # builds (chop vs chops) — setattr-via-Par works for either since TD
    # resolves via alias.
    sel_chop_par = sel.par.chop if hasattr(sel.par, 'chop') else sel.par.chops
    sel_chop_par.val = target.path
    sel.par.channames = channel if channel else '*'
    trail.par.wlengthunit = 'seconds'
    trail.par.wlength = record_seconds
    trail.par.capture = 'timeslice'
    trail.par.timeslice = True
    trail.par.setrate = True
    trail.par.rate = project.cookRate or 60
    trail.par.resetpulse.pulse()

    fps = _fps()
    delay_frames = int(record_seconds * fps) + 2

    job_id = f"chop_{target.name}_{_bump(server)}"
    # Deadline follows the recording length — a 60s recording must not hit a
    # fixed 30s retrieval cutoff (#30).
    _new_capture_job(server, job_id, record_seconds + 2.0 / fps)

    ext_path = server.ownerComp.path.replace("'", "\\'")
    safe_path = path.replace("'", "\\'")
    ts_path = ts.path.replace("'", "\\'")
    sel_path = sel.path.replace("'", "\\'")
    target_path = target.path.replace("'", "\\'")
    sel_par_name = sel_chop_par.name

    # Force per-frame cooking across the window. cook(force=True) on the null
    # alone doesn't propagate all the way to the target — TD caches clean
    # upstream. Force-cook target AND chain each frame so the trail actually
    # accumulates samples.
    cook_code = (
        f"op('{target_path}').cook(force=True); "
        f"op('{sel_path}').cook(force=True); "
        f"op('{ts_path}').cook(force=True)"
    )
    for f in range(1, delay_frames):
        run(cook_code, delayRef=_delay_ref(), delayFrames=f)

    # Completion goes through CompleteCaptureJob/FailCaptureJob so a timed-out
    # or evicted job is never resurrected, and a deferred exception becomes a
    # terminal failed job instead of vanishing (#30).
    capture_code = (
        f"ext = op('{ext_path}').ext.MCPServerExt\n"
        f"try:\n"
        f"    ts = op('{ts_path}')\n"
        f"    ts.cook(force=True)\n"
        f"    arr = ts.numpyArray()\n"
        f"    names = [c.name for c in ts.chans()]\n"
        f"    channels = {{n: arr[i].tolist() for i, n in enumerate(names)}}\n"
        f"    ext.CompleteCaptureJob('{job_id}', {{'success': True, 'path': '{safe_path}', "
        f"'channels': channels, 'numChans': len(channels), 'numSamples': ts.numSamples, "
        f"'sampleRate': ts.rate, 'durationSeconds': {record_seconds}}})\n"
        f"except Exception as e:\n"
        f"    ext.FailCaptureJob('{job_id}', e)\n"
        f"finally:\n"
        f"    setattr(op('{sel_path}').par, '{sel_par_name}', '')\n"
    )
    run(capture_code, delayRef=_delay_ref(), delayFrames=delay_frames)

    wait_time = round(record_seconds + 0.3, 2)
    return {
        "status": "capturing",
        "job_id": job_id,
        "path": path,
        "durationSeconds": record_seconds,
        "waitTime": wait_time,
    }


def _format_pop_type(attr):
    """Format POP attribute type as e.g. 'float3', 'int'. TD POP attrs don't
    expose a semantic role (color/dir/normal) — caller infers from attr name."""
    type_name = attr.type.__name__ if hasattr(attr.type, '__name__') else str(attr.type)
    short = {'float': 'float', 'int': 'int', 'bool': 'bool'}.get(type_name, type_name)
    size = getattr(attr, 'size', 1) or 1
    return f"{short}{size}" if size > 1 else short


def _pop_sample_indices(num_points, max_points):
    """Return (indices, spacing) for even-spaced POP sampling.

    Spans the full 0..num_points-1 range including the final point. The old
    floor-division stride bunched samples at the start (199 points at
    max_points=100 returned 0..99 and never saw the second half — issue #40).
    Spacing is the float step between samples, reported as sampledStride.
    """
    if num_points <= 0 or max_points <= 0:
        return [], 1
    if num_points <= max_points:
        return list(range(num_points)), 1
    if max_points == 1:
        return [0], num_points
    spacing = (num_points - 1) / (max_points - 1)
    indices = [round(i * spacing) for i in range(max_points)]
    return indices, spacing


def _coalesce_runs(indices):
    """Collapse a sorted index list into (start, count) runs of consecutive ids.

    Contiguous sampling (num_points <= max_points) becomes a single run, so
    small POPs still cost one read; sparse sampling costs one read per index.
    """
    runs = []
    start = prev = indices[0]
    for i in indices[1:]:
        if i == prev + 1:
            prev = i
        else:
            runs.append((start, prev - start + 1))
            start = prev = i
    runs.append((start, prev - start + 1))
    return runs


def _pop_sample_values(target, attr_name, indices):
    """Fetch attribute values at the given point indices.

    Reads one bounded sub-range per run of consecutive indices, so memory is
    proportional to len(indices), never to the POP size. The old code read one
    contiguous buffer from 0 through the last sampled index — nearly the whole
    POP once sampling spans the full range (issue #40).

    TD API caution: points() sub-ranges MUST be passed as keywords
    (startIndex=, count=). Extra positional args are silently ignored (verified
    on 2025.32820), which downloads the full attribute — that trap is also the
    likely origin of the stale-buffer folklore this docstring used to carry.
    100 scattered single-point reads on a 1M-point POP measure ~18 ms.
    """
    if not indices:
        return []
    out = []
    for start, count in _coalesce_runs(indices):
        vals = target.points(attr_name, startIndex=start, count=count, delayed=False)
        out.extend(_jsonify_pop_value(v) for v in vals)
    return out


def _jsonify_pop_value(v):
    """Convert a POP attribute value (scalar / tuple / Vector / numpy) to JSON-safe form."""
    if v is None:
        return None
    if isinstance(v, (int, float, bool, str)):
        return v
    if hasattr(v, 'tolist'):
        return v.tolist()
    try:
        return [float(x) for x in v]
    except TypeError:
        return v


def _finite(x):
    """Round to 4dp, or None if non-finite. JSON has no NaN/Infinity, and
    HDR/feedback TOPs can hold them — emitting them produces invalid JSON."""
    x = float(x)
    if x != x or x in (float('inf'), float('-inf')):
        return None
    return round(x, 4)


def _top_sample_grid(target, grid_size):
    """Downsample a TOP to an NxN RGBA grid with per-channel stats."""
    import numpy as np
    try:
        arr = target.numpyArray()  # shape: (height, width, channels)
        h, w = arr.shape[0], arr.shape[1]
        n = min(grid_size, h, w)
        if n < 1:
            return error_result("TOP too small to sample", code="invalid_argument")
        # Pick evenly spaced pixel indices
        rows = np.linspace(0, h - 1, n, dtype=int)
        cols = np.linspace(0, w - 1, n, dtype=int)
        channels = arr.shape[2] if arr.ndim == 3 else 1
        # Sample the grid
        grid = []
        for r in rows:
            row = []
            for c in cols:
                px = arr[r, c]
                row.append([_finite(px[i]) if i < channels else 0.0 for i in range(4)])
            grid.append(row)
        # Per-channel stats over the full image
        labels = ['r', 'g', 'b', 'a']
        stats = {}
        for i in range(min(channels, 4)):
            ch = arr[:, :, i] if arr.ndim == 3 else arr
            stats[labels[i]] = {"min": _finite(ch.min()), "max": _finite(ch.max()), "mean": _finite(ch.mean())}
        return {"grid": grid, "gridSize": n, "stats": stats}
    except Exception as e:
        return {"gridError": str(e)}


def _get_dat_content(path, offset=0, limit=0):
    try:
        target = op(path)
        if not target:
            return error_result(f"Operator not found: {path}", code="operator_not_found", path=path)
        if target.family != "DAT":
            return error_result(f"Not a DAT operator: {path} (family={target.family})", code="wrong_operator_type", path=path, expected="DAT", actual=target.family)
        # Table vs text: DAT.isTable is the runtime signal and correctly classifies
        # pass-through DATs (nullDAT/selectDAT) that OPType can't. Don't check .text —
        # every DAT exposes it (tables return their TSV string), so a .text check
        # always wins and table DATs never return structured rows.
        if target.isTable:
            total = target.numRows
            start = max(0, offset)
            end = total if limit <= 0 else min(total, start + limit)
            rows = [[target[ri, ci].val for ci in range(target.numCols)]
                    for ri in range(start, end)]
            result = {"path": path, "type": target.OPType, "rows": rows,
                      "numRows": total, "numCols": target.numCols}
            if start > 0 or end < total:
                result["rowRange"] = [start, end]   # returned rows = [start, end)
            return result
        return {"path": path, "type": target.OPType, "text": target.text}
    except Exception as e:
        return error_result(str(e), code="internal_error")


def _edit_dat_content(args):
    """Find-and-replace edit on a text DAT. Auto-detects file-synced DATs."""
    try:
        path = args.get("path", "")
        old_string = args["old_string"]
        new_string = args.get("new_string", "")
        replace_all = args.get("replace_all", False)
        target = op(path)
        if not target:
            return error_result(f"Operator not found: {path}", code="operator_not_found", path=path)
        if target.family != "DAT":
            return error_result(f"Not a DAT operator: {path} (family={target.family})", code="wrong_operator_type", path=path, expected="DAT", actual=target.family)
        # Determine content source: file on disk or DAT text
        use_file = False
        file_abs = None
        if hasattr(target.par, 'syncfile') and target.par.syncfile and hasattr(target.par, 'file') and target.par.file:
            file_abs = os.path.join(project.folder, str(target.par.file))
            # Same containment rule as _set_dat_file (#26): the DAT's file par is
            # attacker-settable via set_parameters, and os.path.join keeps an
            # absolute value — refuse to read/rewrite a file outside the project
            # (an in-project absolute sync path is still allowed).
            if not _is_within_root(project.folder, file_abs):
                return error_result(
                    f"DAT {path} is file-synced outside the project folder; "
                    f"refusing to edit it on disk (file={target.par.file})",
                    code="invalid_argument", path=path)
            if os.path.isfile(file_abs):
                use_file = True
        if use_file:
            with open(file_abs, 'r', encoding='utf-8') as f:
                content = f.read()
        else:
            content = target.text
        # Find and validate matches
        count = content.count(old_string)
        if count == 0:
            snippet = content[:200] + ("..." if len(content) > 200 else "")
            return {**error_result(f"old_string not found in {path}", code="not_found"), "content_preview": snippet}
        if count > 1 and not replace_all:
            return error_result(f"old_string found {count} times in {path}. Use replace_all=true or provide a more unique string.", code="invalid_argument", count=count)
        # Apply replacement
        if replace_all:
            new_content = content.replace(old_string, new_string)
        else:
            new_content = content.replace(old_string, new_string, 1)
        # Write back
        if use_file:
            with open(file_abs, 'w', encoding='utf-8') as f:
                f.write(new_content)
        else:
            target.text = new_content
        return {"success": True, "path": path, "replacements": count if replace_all else 1, "length": len(new_content), "file_synced": use_file}
    except Exception as e:
        return error_result(str(e), code="internal_error")


def _set_dat_content(path, text=None, rows=None):
    try:
        target = op(path)
        if not target:
            return error_result(f"Operator not found: {path}", code="operator_not_found", path=path)
        if target.family != "DAT":
            return error_result(f"Not a DAT operator: {path} (family={target.family})", code="wrong_operator_type", path=path, expected="DAT", actual=target.family)
        if text is not None:
            target.text = text
            return {"success": True, "path": path, "length": len(text)}
        elif rows is not None:
            target.clear()
            for row in rows:
                target.appendRow(row)
            return {"success": True, "path": path, "numRows": len(rows)}
        else:
            return error_result("Must provide either 'text' or 'rows'", code="invalid_argument")
    except Exception as e:
        return error_result(str(e), code="internal_error")


def _is_within_root(root, path):
    """True when `path` resolves to a location strictly inside `root` (#26).

    Both are realpath-resolved, so this follows '..' AND symlinked directories —
    a symlink inside the project can't redirect a write outside it. Case-
    normalized; a different drive (Windows) is outside. The root itself is not
    "inside" (a write must target something under it, not the folder node).
    """
    try:
        root_real = os.path.normcase(os.path.realpath(root))
        dest_real = os.path.normcase(os.path.realpath(path))
        if dest_real == root_real:
            return False
        return os.path.commonpath([root_real, dest_real]) == root_real
    except ValueError:  # different drives on Windows
        return False


def _resolve_project_write_path(root, rel_path):
    """Resolve a caller-supplied file path against the project root, refusing
    anything that lands outside it (#26). Returns (abs_path, None) on success,
    (None, error_dict) on refusal.

    Absolute paths (incl. drive-relative 'C:x' and UNC) are rejected up front
    so os.path.join can't silently discard the root; the destination is then
    containment-checked via _is_within_root.
    """
    if not rel_path or os.path.isabs(rel_path) or os.path.splitdrive(rel_path)[0]:
        return None, error_result(
            f"file_path must be a relative path inside the project folder: {rel_path!r}",
            code="invalid_argument", file_path=rel_path)
    dest_abs = os.path.join(root, rel_path)
    if not _is_within_root(root, dest_abs):
        return None, error_result(
            f"file_path resolves outside the project folder: {rel_path!r}",
            code="invalid_argument", file_path=rel_path)
    return os.path.realpath(dest_abs), None


def _set_dat_file(path, content, file_type="glsl", file_path=None):
    try:
        target = op(path)
        if not target:
            return error_result(f"DAT not found: {path}", code="operator_not_found", path=path)
        if target.family != "DAT":
            return error_result(f"Not a DAT operator: {path} (family={target.family})", code="wrong_operator_type", path=path, expected="DAT", actual=target.family)
        ext_map = {"glsl": ".glsl", "py": ".py", "dat": ".txt"}
        ext = ext_map.get(file_type, ".txt")
        if not file_path:
            parts = path.strip('/').split('/')
            rel_parts = parts[1:] if len(parts) > 1 else parts
            sub_map = {"glsl": "glsl", "py": "py", "dat": "dat"}
            base_dir = f"{CODE_ROOT}/{sub_map.get(file_type, 'dat')}"
            file_path = os.path.join(base_dir, *rel_parts[:-1], rel_parts[-1] + ext)
            file_path = file_path.replace('\\', '/')
        # Validate BEFORE any side effect — no directory creation and no DAT
        # parameter change on a refused path (#26).
        abs_path, err = _resolve_project_write_path(project.folder, file_path)
        if err:
            return err
        os.makedirs(os.path.dirname(abs_path), exist_ok=True)
        with open(abs_path, 'w', encoding='utf-8') as f:
            f.write(content)
        setattr(target.par, 'file', file_path)
        setattr(target.par, 'syncfile', True)
        # Set Content Language so the DAT highlights/parses as code. A bare
        # textDAT defaults to 'input' and renders as plain 'text' otherwise.
        lang_map = {"glsl": "glsl", "py": "python", "dat": "text"}
        lang = lang_map.get(file_type, "text")
        if hasattr(target.par, 'language'):
            setattr(target.par, 'language', lang)
        return {"success": True, "dat_path": path, "file": abs_path,
                "relative": file_path, "language": lang}
    except Exception as e:
        return error_result(str(e), code="internal_error")


def _create_annotation(args):
    try:
        parent_path = args.get("parent_path", "")
        parent_op = op(parent_path)
        if not parent_op:
            return error_result(f"Parent not found: {parent_path}", code="operator_not_found", path=parent_path)
        ann = parent_op.create(annotateCOMP)
        ann.nodeX = args.get("nodeX", 0)
        ann.nodeY = args.get("nodeY", 0)
        ann.nodeWidth = args.get("width", 400)
        ann.nodeHeight = args.get("height", 200)
        setattr(ann.par, 'Titletext', args.get("comment", ""))
        color = args.get("color")
        if color:
            if isinstance(color, str):
                color = json.loads(color)
            if len(color) >= 3:
                ann.color = (float(color[0]), float(color[1]), float(color[2]))
        return {"success": True, "parent_path": parent_path, "name": ann.name, "comment": args.get("comment", "")}
    except Exception as e:
        return error_result(str(e), code="internal_error")


def _edit_annotation(args):
    try:
        path = args.get("path", "")
        ann = op(path)
        if not ann:
            return error_result(f"Annotation not found: {path}", code="operator_not_found", path=path)
        if ann.OPType != 'annotateCOMP':
            return error_result(f"Not an annotation: {path} (type: {ann.OPType})", code="wrong_operator_type", path=path, expected="annotation", actual=ann.OPType)
        if "comment" in args:
            setattr(ann.par, 'Titletext', args["comment"])
        if "nodeX" in args:
            ann.nodeX = int(args["nodeX"])
        if "nodeY" in args:
            ann.nodeY = int(args["nodeY"])
        if "width" in args:
            ann.nodeWidth = int(args["width"])
        if "height" in args:
            ann.nodeHeight = int(args["height"])
        if "color" in args:
            c = args["color"]
            if isinstance(c, str):
                c = json.loads(c)
            if len(c) >= 3:
                ann.color = (float(c[0]), float(c[1]), float(c[2]))
        return {"success": True, "path": path}
    except Exception as e:
        return error_result(str(e), code="internal_error")


# -- Registration --

TOOL_REGISTRY.register(GET_DAT_CONTENT, handle_get_dat_content)
TOOL_REGISTRY.register(SET_DAT_CONTENT, handle_set_dat_content)
TOOL_REGISTRY.register(INSPECT_VALUES, handle_inspect_values)
TOOL_REGISTRY.register(ANNOTATION, handle_annotation)
