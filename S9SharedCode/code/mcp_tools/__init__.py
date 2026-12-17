"""MCP tool modules, split by domain from the old monolithic
mcp_server.py. mcp_server.py remains the entry point and re-exports
every name for compatibility."""
from mcp_tools._server import mcp  # noqa: F401
