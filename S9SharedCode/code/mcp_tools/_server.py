"""The one FastMCP instance every tool module registers on."""
from mcp.server.fastmcp import FastMCP

mcp = FastMCP("eagv3-s9-server")
