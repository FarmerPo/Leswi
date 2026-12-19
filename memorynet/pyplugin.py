"""Start a Python MCP plugin installed in its own folder (pip install --target), e.g. the web search and page reading
plugins (2026-11-06). A --target install never runs pywin32's .pth, so the official MCP SDK inside it cannot import
pywintypes on Windows; this adds what the .pth would have added, then runs the plugin's module.

Usage (an mcp.json entry): "command": "{python}", "args": ["{leswi}/pyplugin.py", "<folder>", "<module>", ...args]
Standalone on purpose: it imports nothing from Leswi, so the plugin process stays small.
"""
import os
import runpy
import sys


def main():
    folders, module, rest = sys.argv[1], sys.argv[2], sys.argv[3:]
    # Several folders joined by os.pathsep, the first one first: the built-in web search ships only what it needs
    # beyond runtime/vendor-mcp (2026-12-06), so it names both.
    for folder in reversed([f for f in folders.split(os.pathsep) if f]):
        for extra in ('', 'win32', os.path.join('win32', 'lib'), 'Pythonwin'):
            path = os.path.join(folder, extra) if extra else folder
            if os.path.isdir(path) and path not in sys.path:
                sys.path.insert(0, path)
        dlls = os.path.join(folder, 'pywin32_system32')
        if os.name == 'nt' and os.path.isdir(dlls):
            os.add_dll_directory(dlls)
    sys.argv = [module] + rest
    runpy.run_module(module, run_name='__main__', alter_sys=True)


if __name__ == '__main__':
    main()
