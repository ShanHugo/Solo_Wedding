"""Tool registry — maps tool names to schemas and handler functions."""


class ToolRegistry:
    """Maps MCP tool names to their JSON schema and handler function."""

    def __init__(self):
        self._schemas = {}
        self._handlers = {}

    def register(self, schema, handler):
        """Register a tool schema and its handler function."""
        name = schema["name"]
        self._schemas[name] = schema
        self._handlers[name] = handler

    def get_handler(self, name):
        """Get handler function for a tool name."""
        return self._handlers.get(name)

    def get_schema(self, name):
        """Get the full schema dict for a tool, including annotations."""
        return self._schemas.get(name)

    def get_tools(self):
        """Return all tool schemas as a list (for MCP tools/list)."""
        return list(self._schemas.values())

    def __contains__(self, name):
        return name in self._handlers


# Module-level singleton — tool DATs register into this at import time
TOOL_REGISTRY = ToolRegistry()
