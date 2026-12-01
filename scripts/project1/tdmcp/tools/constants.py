"""MCP protocol constants, tool annotation presets, and the error contract."""

MCP_VERSION = "2025-11-25"
# Revisions this server's behavior conforms to (no batching, current tool
# semantics). 2025-03-26 is excluded: it permits JSON-RPC batching, which
# this server rejects. initialize echoes the client's requested version
# when it's in this set, else answers MCP_VERSION.
SUPPORTED_MCP_VERSIONS = ("2025-11-25", "2025-06-18")
SERVER_VERSION = "1.1.58"


# Tool annotation presets (MCP hints)
READ_ONLY = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}
MUTATING = {
    "readOnlyHint": False,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}
CREATING = {
    "readOnlyHint": False,
    "destructiveHint": False,
    "idempotentHint": False,
    "openWorldHint": False,
}
# Capture tools that accept pre_pulses: they read state on a normal call but
# CAN fire caller-specified par.pulse() triggers, so they must not advertise
# readOnlyHint — clients use it for approval/undo policy (#29). Not idempotent:
# a pulse can start timers, reset feedback, or run user callbacks.
TRIGGERING = {
    "readOnlyHint": False,
    "destructiveHint": False,
    "idempotentHint": False,
    "openWorldHint": False,
}
DANGEROUS = {
    "readOnlyHint": False,
    "destructiveHint": True,
    "idempotentHint": False,
    "openWorldHint": True,
}


# ---------------------------------------------------------------------------
# Error contract (issue #24)
# ---------------------------------------------------------------------------
# Handlers signal failure by returning a dict with an "error" key; the dispatch
# layer (MCPServerExt._handle_tool_call) keys off that to set isError. "error"
# stays a plain human/agent-readable string so existing clients and tests are
# unaffected. error_result() additionally attaches an optional structured
# "details" object so agents can self-correct in one turn (e.g. inline the
# valid menu values) instead of round-tripping through get_help. Purely
# additive — a bare {"error": "..."} return remains valid.

def error_result(message: str, code: "str | None" = None, **fields) -> dict:
    """Build an error dict: {"error": <message>, "details": {...}?}.

    message  — the string agents/humans read (unchanged contract).
    code     — machine-stable slug for the failure kind (e.g.
               "invalid_menu_value"); omitted from details when falsy.
    **fields — extra structured context (valid_values, parameter, hint, ...).
    details is only attached when there's something in it.
    """
    result = {"error": message}
    details = {}
    if code:
        details["code"] = code
    details.update(fields)
    if details:
        result["details"] = details
    return result
