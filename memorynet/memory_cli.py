"""Supply the memory forwarder only to the CLI request that owns this round."""
from contextlib import contextmanager
import pathlib
import sys


def available(chat):
    return bool(getattr(chat, 'memory_tool_url', lambda: None)())


@contextmanager
def plugin(tools, channel):
    url = getattr(tools.chat, 'memory_tool_url', lambda: None)()
    if not url:
        raise RuntimeError('这一轮没有接上本机记忆工具通道。')
    token = channel.register(tools)
    python = pathlib.Path(sys.executable)
    if python.name.lower() == 'pythonw.exe':
        python = python.with_name('python.exe')
    # memory_mcp.py needs only the standard library (no vendor folder; 2026-11-19).
    entry = {'command': str(python),
             'args': ['-B', str(pathlib.Path(__file__).with_name('memory_mcp.py'))],
             'env': {'LESWI_MEMORY_URL': url, 'LESWI_MEMORY_TOKEN': token},
             'tools': [], 'approve': True}
    if tools.english:
        entry['env']['LESWI_MEMORY_ENGLISH'] = '1'
    if tools.home or tools.life:
        entry['env']['LESWI_MEMORY_SCOPE'] = 'home' if tools.home else 'life'
    elif tools.forked:
        entry['env']['LESWI_MEMORY_SCOPE'] = 'fork-review' if tools.offers_review else 'fork'
        # Codex can otherwise send the first request before the local tools are ready.
        entry['required'] = True
    elif getattr(tools, 'planner', False):
        entry['env']['LESWI_MEMORY_SCOPE'] = 'plan-review' if tools.review_project else 'plan'
    elif tools.review_project:
        entry['env']['LESWI_MEMORY_SCOPE'] = 'review'
    try:
        yield {'leswi-memory': entry}
    finally:
        channel.close(token)
