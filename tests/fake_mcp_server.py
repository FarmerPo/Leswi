"""A tiny MCP plugin for the tests (tests/test_mcp.py): two tools over stdio, built with the official SDK.
echo returns its text; env one environment variable; picture returns a 1x1 PNG. Run as: python fake_mcp_server.py <vendor-mcp folder>."""
import base64
import os
import sys

folder = sys.argv[1]
for extra in ('', 'win32', os.path.join('win32', 'lib'), 'Pythonwin'):
    sys.path.insert(0, os.path.join(folder, extra) if extra else folder)
if os.name == 'nt' and os.path.isdir(os.path.join(folder, 'pywin32_system32')):
    os.add_dll_directory(os.path.join(folder, 'pywin32_system32'))
from mcp.server.mcpserver import Image, MCPServer  # noqa: E402

PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGP4z8DwHwAFAAH/iZk9HQAAAABJRU5ErkJggg==')
server = MCPServer('fake')


@server.tool()
def echo(text: str) -> str:
    """Says the text back."""
    return 'echo: ' + text


@server.tool()
def env(name: str) -> str:
    """One variable of its environment (a key a plugin asks for arrives there)."""
    return os.environ.get(name, '(none)')


@server.tool()
def picture() -> Image:
    """A one-pixel picture."""
    return Image(data=PNG, format='png')


server.run()
