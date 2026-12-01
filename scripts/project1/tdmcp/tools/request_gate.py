"""
Request Gate — lightweight rate limiter for TD MCP server.

Only activates after slow tool calls. Fast sequential requests pass through
freely. The gate triggers when the previous tool call exceeded slow_threshold,
enforcing a brief cooldown to let TD's cook cycle settle.

Enabled via the Ratelimit toggle on the MCPServer COMP.
"""

import time


class RequestGate:

    def __init__(self):
        self._last_tool_finish = 0.0
        self._last_tool_duration = 0.0

    def check(self, slow_threshold, cooldown):
        """Returns (allowed, retry_after). Only gates after slow requests."""
        if self._last_tool_duration > slow_threshold:
            elapsed = time.time() - self._last_tool_finish
            if elapsed < cooldown:
                remaining = round(cooldown - elapsed, 1)
                return False, max(remaining, 0.1)
        return True, 0

    def record(self, duration):
        """Record completed tool call duration."""
        self._last_tool_finish = time.time()
        self._last_tool_duration = duration
