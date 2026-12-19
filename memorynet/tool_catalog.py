"""Freeze native basics in full; only MCP plugins use the round-local on-demand directory."""
from copy import deepcopy
import json
from .gpt_tools import PROJECT_WRITE_TOOLS
from .textindex import purpose_score

DIRECTORY_LIMIT = 2400
DEFINITION_LIMIT = 6000
PAGE_ROWS = 8
GET_TOOL = 'get_tool_instructions'
CALL_TOOL = 'call_tool'
APPROVAL_TOOL = 'call_tool_with_approval'
NAME_SEPARATORS = str.maketrans('_.-', '   ')
# A service that hands back a job id and finishes minutes later (drawing, video): call_tool may wait first, so the
# member can look again a while later in the same round instead of asking at once and again (user 2026-11-19).
WAIT_EACH, WAIT_ROUND = 120, 600


def _function(name, description, properties, required):
    return {'type': 'function', 'name': name, 'strict': False, 'description': description,
            'parameters': {'type': 'object', 'properties': properties, 'required': required,
                           'additionalProperties': False}}


ENTRIES = [
    _function(GET_TOOL, '查 MCP 插件和工具：不填筛选则列插件；填 plugin 列工具，填 query 按名称或用途搜索，填完整 name 查定义。'
              '大定义用 path 查某部分，如 /parameters/properties/width；在 /parameters/properties 用 keys=true 可先看参数名。'
              '返回 next_offset 时填 offset 继续。',
              {'name': {'type': 'string'}, 'plugin': {'type': 'string'}, 'query': {'type': 'string'},
               'path': {'type': 'string'}, 'keys': {'type': 'boolean'},
               'offset': {'type': 'integer', 'minimum': 0}}, []),
    _function(CALL_TOOL, '执行本轮已取过说明的 MCP 工具。name 是完整工具名；arguments 按工具参数格式填写。'
              f'插件给了任务号、说还在做时，查结果可填 wait_seconds 先等一会儿（每次最多 {WAIT_EACH} 秒，'
              f'本轮合计 {WAIT_ROUND // 60} 分钟）；等不到就把任务号告诉用户，下次再查。',
              {'name': {'type': 'string'}, 'arguments': {'type': 'object', 'additionalProperties': True},
               'wait_seconds': {'type': 'integer', 'minimum': 0, 'maximum': WAIT_EACH}},
              ['name', 'arguments']),
]


def dumps(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


def name_words(text):
    return ' '.join(text.casefold().translate(NAME_SEPARATORS).split())


def directory(heading, rows, limit):
    if not rows:
        return ''
    guide = heading + '\n用 get_tool_instructions 按名称或用途查找。\n'
    full = guide + '\n'.join(rows)
    if len(full) <= limit:
        return full
    more = '还有插件未列出，可用 get_tool_instructions 分页查看。'
    lines, used = [], len(guide) + len(more)
    for row in rows:
        if used + len(row) + 1 > limit:
            break
        lines.append(row + '\n')
        used += len(row) + 1
    return guide + ''.join(lines) + more


def definition_page(value, offset):
    encoded = dumps(value)
    if offset == 0 and len(encoded) <= DEFINITION_LIMIT:
        return encoded
    if offset >= len(encoded):
        return '错误：offset 超出定义长度。'
    def fragment(end):
        return dumps({'offset': offset, 'next_offset': end if end < len(encoded) else None,
                      'json_fragment': encoded[offset:end]})

    low, high = offset + 1, min(len(encoded), offset + DEFINITION_LIMIT)
    while low < high:
        middle = (low + high + 1) // 2
        if len(fragment(middle)) <= DEFINITION_LIMIT:
            low = middle
        else:
            high = middle - 1
    return fragment(low)


def list_page(rows, offset):
    shown = []
    used = 0
    for row in rows[offset:offset + PAGE_ROWS]:
        if used + len(row) + 1 > DEFINITION_LIMIT - 100:
            break
        shown.append(row)
        used += len(row) + 1
    if not shown:
        return '没有更多结果。'
    if offset + len(shown) < len(rows):
        shown.append(f'另有 {len(rows) - offset - len(shown)} 个，offset={offset + len(shown)} 继续查看。')
    return '\n'.join(shown)


class Catalog:
    def __init__(self, tools, run_tool, cancelled=None):
        self._run_tool = run_tool
        self.fetched = set()
        self.executed = False
        self.cancelled = cancelled  # the round's stop: a wait ends with it
        self.waited, self.polled, self._wait = 0, False, (0, 0)
        functions, native, hosted, names, plugins, work_only = {}, {}, [], set(), {}, set()
        # Snapshot nested schemas too: lazy plugin startup must never rewrite this round's request prefix.
        for raw in deepcopy(list(tools)):
            if raw.get('type') != 'function':
                hosted.append(raw)
                continue
            definition = raw.get('function', raw)
            name = definition['name']
            if name in names or name in (GET_TOOL, CALL_TOOL):
                raise ValueError('工具重复登记：' + name)
            names.add(name)
            value = {'type': 'function', **definition}
            if name.startswith('mcp__'):
                plugin = name.split('__', 2)[1]
                if plugin not in plugins:
                    plugins[plugin] = (' '.join(str(raw.get('plugin_purpose') or '').split()), [])
                    if raw.get('plugin_work_only'):
                        work_only.add(plugin)
                value.pop('plugin_purpose', None)
                value.pop('plugin_work_only', None)
                value['description'] = str(definition.get('description') or '')
                plugins[plugin][1].append(name)
                functions[name] = value
            else:
                # Native schemas stay complete; write tools follow the shared part of the request.
                native[name] = value
        self.functions = {name: json.loads(json.dumps(value, ensure_ascii=False, sort_keys=True))
                          for name, value in sorted(functions.items())}
        self.plugins = {plugin: sorted(members) for plugin, (_, members) in sorted(plugins.items())}
        basic = [value for name, value in sorted(native.items()) if name not in PROJECT_WRITE_TOOLS]
        write = [value for name, value in sorted(native.items()) if name in PROJECT_WRITE_TOOLS]
        exposed = sorted(hosted, key=lambda t: (t.get('type', ''), dumps(t))) + basic + (ENTRIES if functions else []) + write
        self._wire = json.dumps(exposed, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
        rows, work_rows = [], []
        self.purposes = {}
        for plugin, members in self.plugins.items():
            purpose = plugins[plugin][0]
            if not purpose:
                summaries = dict.fromkeys(self._summary(name) for name in members)
                summaries.pop('', None)
                purpose = '；'.join(list(summaries)[:2]) or '可按插件名找工具'
            self.purposes[plugin] = purpose[:120]
            (work_rows if plugin in work_only else rows).append(f'{plugin}：{self.purposes[plugin]}')
        # A fixed split keeps the shared directory identical when only work plugins change.
        self.directory = directory('[MCP 插件工具目录]', rows, DIRECTORY_LIMIT * 2 // 3)
        self.round_directory = directory('[本轮工作插件]', work_rows, DIRECTORY_LIMIT // 3)

    def _summary(self, name):
        return ' '.join(self.functions[name]['description'].split()).split('。', 1)[0][:80]

    def _definition(self, name, path='', offset=0, keys=False):
        value = self.functions[name]
        if path:
            if not isinstance(path, str) or not path.startswith('/'):
                return '错误：path 要使用 /parameters/properties/参数名 这样的写法。'
            try:
                for part in path[1:].split('/'):
                    key = part.replace('~1', '/').replace('~0', '~')
                    value = value[int(key)] if isinstance(value, list) and key.isdecimal() else value[key]
            except (KeyError, TypeError, IndexError, ValueError):
                return '错误：这个定义没有该 path。'
        if keys:
            if not isinstance(value, dict):
                return '错误：这个 path 没有可列出的字段。'
            value = list(value)
        result = definition_page(value, offset)
        if not result.startswith('错误：'):
            self.fetched.add(name)
        return result

    def _find(self, args, offset):
        plugin, query = (args.get(key, '') for key in ('plugin', 'query'))
        if not isinstance(plugin, str) or not isinstance(query, str):
            return '错误：插件名和用途关键词要用文字。'
        plugin, query = plugin.strip(), query.strip()[:200]
        if plugin and plugin not in self.plugins:
            return '错误：本轮没有这个插件。'
        if not (plugin or query):
            return list_page([f'{name}：{purpose}' for name, purpose in self.purposes.items()], offset)
        names = self.plugins[plugin] if plugin else self.functions
        ranked = []
        query_words = name_words(query)
        for name in names:
            qualified = name_words(name.removeprefix('mcp__'))
            short_name = name_words(name.split('__', 2)[-1])
            match = 2 if query_words in (qualified, 'mcp ' + qualified) else int(query_words == short_name)
            summary = self.purposes[name.split('__', 2)[1]]
            score = purpose_score(query_words, f'{qualified} {self.functions[name]["description"]} {summary}') if query else 1
            if match or score:
                ranked.append((-match, -score, name))
        if not ranked:
            return '没有找到相关工具。可换关键词或按插件名查看。'
        ranked.sort()
        best, _, name = ranked[0]
        if best < 0 and (len(ranked) == 1 or ranked[1][0] != best):
            return self._definition(name, offset=offset)
        return list_page([f'{name}：{self._summary(name)}' for _, _, name in ranked], offset)

    @property
    def tools(self):
        # Never expose the snapshot itself to a transport or a plugin.
        return json.loads(self._wire)

    @property
    def made_progress(self):
        # Looking again at a job after a wait is not a stuck repeat; the round's wait budget bounds it.
        return self.polled or self.executed and bool(getattr(getattr(self._run_tool, '__self__', None), 'made_progress', False))

    def __getattr__(self, name):
        return getattr(getattr(self._run_tool, '__self__', None), name)

    def resolve(self, name, arguments):
        """Unwrap before the common loop's command watcher, progress reset and result compaction."""
        if name != CALL_TOOL:
            return name, arguments, None
        try:
            args = json.loads(arguments) if isinstance(arguments, str) else arguments
            target, body = args['name'], args['arguments']
            if not isinstance(target, str) or not isinstance(body, dict):
                raise ValueError
            wait = int(args.get('wait_seconds') or 0)
        except (ValueError, TypeError, KeyError):
            return name, arguments, '错误：执行工具需要 name 和 JSON 对象 arguments。'
        if target not in self.functions:
            return name, arguments, '错误：没有这个工具：' + target
        if target not in self.fetched:
            return name, arguments, '错误：请先用 get_tool_instructions 取这个工具的说明。'
        wait = max(0, wait)
        self._wait = wait, min(wait, WAIT_EACH, max(0, WAIT_ROUND - self.waited))  # taken by the run() that follows
        return target, dumps(body), None

    def _pause(self):
        """The wait call_tool asked for, before its tool runs: '' or a note when the round's budget cut it short."""
        import threading
        import time
        (asked, seconds), self._wait = self._wait, (0, 0)
        self.polled = seconds > 0
        if seconds:
            started = time.monotonic()
            if (self.cancelled or threading.Event()).wait(seconds):
                raise RuntimeError('已停止。')
            self.waited += round(time.monotonic() - started)
        if asked > seconds and self.waited >= WAIT_ROUND:
            return f'\n（本轮能等的 {WAIT_ROUND // 60} 分钟已用完，这次没再等。还没好就把任务号告诉用户，下次再查。）'
        return ''

    def run(self, name, arguments):
        result, note = self.run_with_note(name, arguments)
        return str(result) + note if note else result

    def run_with_note(self, name, arguments):
        self.executed = False
        note = self._pause()
        return self.run_now(name, arguments), note

    def run_now(self, name, arguments):
        if name == GET_TOOL:
            try:
                args = json.loads(arguments) if isinstance(arguments, str) else arguments
            except ValueError:
                args = None
            if not isinstance(args, dict):
                return '错误：请给工具名、插件名或用途关键词。'
            offset = args.get('offset', 0)
            if type(offset) is not int or offset < 0:
                return '错误：offset 要是非负整数。'
            if 'name' not in args:
                return self._find(args, offset)
            target = args.get('name')
            if not isinstance(target, str) or target not in self.functions:
                return '错误：请提供查到的完整工具名。'
            return self._definition(target, args.get('path', ''), offset, args.get('keys', False))
        # Native basics go straight to the original dispatcher's permission checks.
        # call_tool, unwrapped by resolve(), accepts only this round's frozen MCP catalog.
        if self._run_tool is None:
            return '错误：这一轮没有这个可用的工具：' + str(name)
        self.executed = True
        return self._run_tool(name, arguments)
