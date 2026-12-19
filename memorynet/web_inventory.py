"""Read-only snapshot for the inventory tab in Settings."""

from . import gpt_tools, local_model, mcp_list, memory_tools, nohome, tool_catalog
from .connectors import GPTConnector
from .members import APIMember, NOT_SET_UP

NO_MEMBER = '没有已接入的成员支持这项工具'
UNCHECKED = '连接状态尚未核实'
MCP_TOOLS_UNCHECKED = ('尚未取得插件的工具清单', True)
MEMORY_DESCRIPTIONS = {
    'memory_search': '搜索记忆和以前的聊天',
    'memory_open': '翻看以前的聊天和工作记录',
    'memory_originals': '按编号读取聊天原文',
    'write_delivery_file': '把本轮的成品作为附件交给你',
}


def _row(name, description, reason='', *, source='', unchecked=False, authored=False):
    line = ' '.join(str(description or '').split()).split('。', 1)[0].split('. ', 1)[0]
    return {'name': str(name), 'description': line[:139] + '…' if len(line) > 140 else line,
            'status': '未核实' if unchecked else '不可用' if reason else '可用',
            'reason': reason, 'source': source, 'authored': authored}


def _connection(info):
    if info is None or info['ok'] is None:
        return UNCHECKED, True
    if info['ok']:
        return '', False
    reason = info['status']
    return (reason if reason in NOT_SET_UP else '连接检查未通过'), False


def _best_status(statuses, default_reason):
    # Prefer a working route, then one still awaiting a check.
    return min(statuses, key=lambda state: (bool(state[0]), not state[1]), default=(default_reason, False))


def _models(chat, info, connections):
    rows = {}
    hidden = {b['id'] for b in info['builtin'] if b['hidden']}

    def add(member, label, names, reason, unchecked):
        for name in dict.fromkeys(names):
            # A named model can be reached by more than one configured member.
            key = name or ('default', member)
            row = _row(name or label, '成员的聊天模型' if name else '使用渠道默认模型',
                       reason, source=label if name else '', unchecked=unchecked)
            old = rows.get(key)
            if old and (old['status'] == '可用' or row['status'] != '可用' and old['status'] == '未核实'):
                continue
            rows[key] = row

    for member, conn in chat.work_members.items():
        if not hasattr(conn, 'model'):
            continue
        reason, unchecked = _connection(connections.get(member))
        if member in hidden:
            reason, unchecked = '成员已停用', False
        names = [conn.model or '']
        if isinstance(conn, APIMember):
            names.append(conn.model_for(project=True))
        add(member, chat.label(member), names, reason, unchecked)
    for member in info['added']:
        if member['id'] not in chat.work_members:
            reason = ('成员已停用' if member['id'] in hidden else
                      '缺密钥' if not member['has_key'] else '重新打开后生效')
            add(member['id'], member['label'], [member['model']], reason, False)

    models = chat.models
    if isinstance(models, local_model.LocalModels):
        active, embed = models.chat_server, models.embed_server
        for model in dict.fromkeys([active.model, *local_model.chat_models(), embed.model]):
            server = embed if model == embed.model else active
            description = '本地语义搜索模型' if server is embed else '本地记忆整理模型'
            ready = server.weights_ready(cached_only=True) if server is embed else model.is_file()
            reason = ('缺少本地模型文件' if not ready else
                      '缺少本地模型运行程序' if not server.server.is_file() else '')
            rows.setdefault(model.name, _row(model.name, description, reason))
    return list(rows.values())


def _addon_reason(item, space):
    if item['state'] == 'off':
        return '已停用'
    if item['state'] != 'on':
        return '改动后待确认' if item.get('changed') else '待确认'
    spaces = item.get('spaces')
    if space is not None and spaces is not None and space not in spaces:
        return '当前空间未启用'
    return ''


def _plugin_status(chat, plugin, space, connections, drawers):
    reason = _addon_reason(plugin, space)
    if reason:
        return reason, False
    if plugin['problem']:
        return '插件加载或配置出错', False
    if any(not key['filled'] for key in plugin.get('keys', [])):
        return '缺密钥', False
    if plugin['type'] == 'mcp':
        if plugin.get('picked') == []:
            return '没有启用任何工具', False
        return '', False
    engine = chat.plugins.loaded.get(plugin['id'])
    if engine is None:
        return '插件尚未加载', False
    if plugin['type'] == 'persona':
        member = engine.model_member
        return _connection(connections.get(member)) if member in chat.work_members else ('缺少借用的模型', False)
    if plugin['type'] == 'capability':
        member = getattr(engine, 'member', None)
        if member and member not in chat.work_members:
            return '缺少提供此能力的成员', False
        if member:
            reason, unchecked = _connection(connections.get(member))
            if reason:
                return reason, unchecked
        if (member or 'plugin:' + plugin['id']) not in drawers:
            return '当前没有可用的画图连接', False
    return '', False


def _native_tools(chat, connections, life, catalog_status):
    ready = [conn for member, conn in chat.work_members.items()
             if member in connections and connections[member]['ok']]
    project = any(isinstance(conn, (GPTConnector, APIMember)) for conn in ready)
    change_reason = (NO_MEMBER if not project else '当前空间未绑定项目' if not chat.project() else
                     '仅在获准的动手轮可用')
    definitions = []
    for tool in memory_tools.TOOLS:
        if tool['name'] in memory_tools.LOOKUPS and life:
            reason = '' if chat.companions else '没有陪伴成员'
        elif life:
            reason = '仅在工作空间使用'
        else:
            reason = '' if any(memory_tools.enabled(conn, chat) for conn in ready) else NO_MEMBER
        definitions.append((dict(tool, description=MEMORY_DESCRIPTIONS.get(tool['name'], tool['description'])), reason))
    for tool in [*gpt_tools.PROJECT_TOOLS, gpt_tools.COMMAND_TOOL]:
        reason = ('仅在工作空间使用' if life else
                  ('' if project else NO_MEMBER) if tool in gpt_tools.READ_TOOLS else change_reason)
        definitions.append((tool, reason))
    definitions.append((dict(name=gpt_tools.WEB_SEARCH['type'], description='搜索公开网页'),
                        '' if any(isinstance(conn, GPTConnector) for conn in ready) else NO_MEMBER))
    rows = [_row(tool['name'], tool['description'], reason) for tool, reason in definitions]
    reason, unchecked = catalog_status
    rows.extend(_row(tool['name'], tool['description'], reason, unchecked=unchecked) for tool in tool_catalog.ENTRIES)
    if nohome.PRESENT:
        from . import homecall
        rows.extend(_row(tool['name'], tool['description'], '' if chat.companions else '没有陪伴成员')
                    for tool in homecall.tools())
    return rows


def listing(chat, info):
    life = chat.in_life()
    space = chat.space_id if not life and chat.spaces else None
    connections = {member['id']: member for member in info['connections']}
    # Companion rounds get chat plugins under the id of their model's member.
    candidates = []
    for member, connector in chat.members.items():
        if member not in chat.enabled:
            continue
        work = member not in chat.companions
        if not work:
            member, connector = connector.persona.model_member, connector.base
        if connector is not None:
            candidates.append((member, work, isinstance(connector, (GPTConnector, APIMember))))
    catalog_statuses = []
    skills, plugins, mcp_tools = [], [], []
    for s in info['skills']:
        skills.append(_row(s['name'], s['description'], _addon_reason(s, space), authored=True))
    other = chat.work_skills if life else chat.life_skills
    shown = {(s['id'], s['name'], s['description']) for s in info['skills']}
    for s in other.all():
        if (s['id'], s['name'], s['description']) not in shown:
            reason = _addon_reason(s, None) or ('仅在工作空间使用' if life else '仅在陪伴区使用')
            skills.append(_row(s['name'], s['description'], reason, authored=True))

    cache = mcp_list.path(chat.mcp_root).with_name(mcp_list.CACHE)
    old = mcp_list.load(chat.mcp_root) if any(p.get('old') for p in info['plugins']) else {}
    installed = {p['id']: p for p in chat.plugins.all()}
    drawers = {d['id'] for d in info['drawers']}
    seen = set()
    for p in info['plugins']:
        if p['id'] in seen:
            continue
        seen.add(p['id'])
        reason, unchecked = _plugin_status(chat, p, space, connections, drawers)
        if p['type'] == 'mcp':
            entry = old.get(p['id'])
            if not p.get('old') and (manifest := installed.get(p['id'])):
                entry = chat.plugins.mcp_entry(manifest, keys=False)
            if entry:
                known = mcp_list.known_tools(entry, cache)
                allowed = entry['tools']
                tools = ({t['name']: t['description'] for t in known if not allowed or t['name'] in allowed}
                         if known is not None else dict.fromkeys(allowed, ''))
                picked = p.get('picked')
                if not reason and known is not None and not any(picked is None or name in picked for name in tools):
                    reason = '没有启用任何工具'
                if not reason:
                    routes = [(_connection(connections.get(member)), has_catalog)
                              for member, work, has_catalog in candidates
                              if mcp_list.wanted({p['id']: entry}, work=work, member=member)]
                    reason, unchecked = _best_status((status for status, _ in routes), '没有可使用此插件的成员')
                    if not reason and known is None:
                        reason, unchecked = MCP_TOOLS_UNCHECKED
                    catalog_statuses.extend(status if status[0] or known is not None else MCP_TOOLS_UNCHECKED
                                            for status, has_catalog in routes if has_catalog)
                for name, description in tools.items():
                    off = picked is not None and name not in picked
                    mcp_tools.append(_row(name, description, '工具已停用' if off else reason,
                                          source=p['name'], unchecked=unchecked and not off, authored=True))
            elif not reason:
                reason = '插件加载或配置出错'
        plugins.append(_row(p['name'], p['description'], reason, unchecked=unchecked, authored=True))
    catalog_status = _best_status(catalog_statuses, '没有可用的 MCP 插件工具')
    return {'models': _models(chat, info, connections), 'skills': skills, 'plugins': plugins,
            'tools': _native_tools(chat, connections, life, catalog_status) + mcp_tools}
