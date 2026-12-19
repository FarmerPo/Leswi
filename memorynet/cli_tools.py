"""Apply supplied tools to a private CLI request, never to the shared connector."""
import copy
import json
import os
import pathlib
import sys
from . import mcp_list
from .paths import app_home
from .tool_catalog import APPROVAL_TOOL, CALL_TOOL, GET_TOOL


CATALOG = 'leswi-plugin-catalog'


def plugin_catalog(connector, folder):
    servers = mcp_list.for_request(connector)
    own = {name: entry for name, entry in servers.items() if name == 'leswi-memory'}
    external = {name: entry for name, entry in servers.items() if name != 'leswi-memory'}
    if not external:
        return connector
    secrets, entries = {}, {}
    for name, entry in external.items():
        record = {**entry}
        for field in ('env', 'secrets'):
            refs = {}
            for key, value in entry.get(field, {}).items():
                var = f'LESWI_PLUGIN_VALUE_{len(secrets)}'
                secrets[var] = value
                refs[key] = var
            record[field] = refs
        entries[name] = record
    manifest = pathlib.Path(folder) / 'plugin-catalog.json'
    manifest.write_text(json.dumps({'servers': entries, 'cache': str(getattr(connector, 'mcp_cache', '') or '')},
                                   ensure_ascii=False), encoding='utf-8')
    preapproved = [GET_TOOL, CALL_TOOL]
    tools = preapproved + ([APPROVAL_TOOL] if any(not e['approve'] for e in external.values()) else [])
    executable = pathlib.Path(sys.executable)
    local = copy.copy(connector)
    local.mcp_servers = {**own, CATALOG: {
        'command': str(executable.with_name('python.exe') if executable.name.lower() == 'pythonw.exe' else executable),
        'args': ['-B', str(pathlib.Path(__file__).with_name('mcp_catalog_server.py')), str(manifest)],
        'env': {'MEMORYNET_RUNTIME': os.environ.get('MEMORYNET_RUNTIME') or str(app_home() / 'runtime')},
        'keys': list(secrets), 'secrets': secrets, 'tools': tools, 'approve': True,
        'auto_tools': preapproved, 'tool_timeout': 540, 'required': True,
    }}
    return local


def with_tools(connector, session, draw=False, *, forked=False):
    if draw or (session is None and not forked):
        return connector
    local = copy.copy(connector)
    local.forked = forked
    local.mcp_servers = dict(mcp_list.for_request(connector))
    if session is not None:
        local.mcp_servers.update(session.mcp_config)
    return local
