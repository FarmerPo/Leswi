"""Members looking further in the record themselves: a text request the host fulfils.

The member answers with only  <取记忆>{"章节":[12],"搜索":["存档 备份"],"原话":[3]}</取记忆>
The host fetches exactly that (bounded, logged, quota-checked), appends what it really got, and
asks again. Members never touch the container; every limit is enforced here, not trusted to the AI.
"展开" (opening a card by its number) went with the card net on 2026-10-31.
"""
import json
import re

from .tags import request_tag

_BLOCK = request_tag('取记忆')  # not one written in backticks as an example
KEYS = {'搜索': 'search', 'search': 'search', '原话': 'originals', 'originals': 'originals',
        '章节': 'chapters', 'chapters': 'chapters',  # open a chapter: its words as they were said (chapters.py)
        '技能': 'skills', 'skills': 'skills',  # a skill's full instructions (skills.py), read the same way
        '技能搜索': 'skill_search', 'skill_search': 'skill_search',
        '范围': 'scope', 'scope': 'scope',
        '工作区': 'work', 'work': 'work'}  # the old look into other spaces: now only answered "这里不能看别的空间"
GONE = {'展开': '"展开"已经没有了（以前的卡片已删除），请用"搜索"或打开章节。'}
MAX_SEARCH, SEARCH_K = 2, 5  # defaults; the user can change them (settings fetch_*)


def how(search=MAX_SEARCH):
    # version 0.2: one tool line (user 2026-10-31: "要改就大刀阔斧的改")
    return ('[翻记录] 只输出 <取记忆>{"章节":[编号],"搜索":["词或一句话"],"原话":[编号]}</取记忆>，各项可省略，'
            f'翻到的会接着给我。每次最多搜索 {search} 次、打开 3 章。工作记录章节填 "工12"，先看开头和结论，再按返回的写法翻过程；"工12:结束" 直接看结尾。普通搜索不搜工作记录。拿不准就打开那一章看原话。'
            '可加 "范围":"home" 翻自己的家网，"范围":"work" 翻工作网；另一边只读，不自动搬运，编号只在所选网内有效。'
            '你在家也有记忆，那边的事也算你的；问到你不在场的经历，先翻家网再答。')


HOW = how()


def archive_hint(net, text):
    from .work_archive import FILENAME
    folder = getattr(net, 'folder', None)
    if folder is not None and (folder / FILENAME).is_file():
        return (text.replace('普通搜索不搜工作记录。', '归档工作可按任务关键词搜索。')
                .replace('Ordinary search excludes work logs.', 'Search archived work by task keywords.'))
    return text


def parse(reply):
    """None when the reply is an answer; otherwise ({'search':[], 'originals':[], 'skills':[]}, problems)."""
    found = _BLOCK.findall(reply)
    if not found:
        return None
    request, problems = {'search': [], 'originals': [], 'skills': []}, []  # 'chapters' only when asked
    for raw in found:
        try:
            value = json.loads(raw.strip())
            if not isinstance(value, dict):
                raise ValueError
        except ValueError:
            problems.append('取记忆请求不是有效的 JSON 对象。')
            continue
        for key, items in value.items():
            target = KEYS.get(str(key).strip())
            if not target:
                problems.append(GONE.get(str(key).strip(), '不认识的取记忆项：' + str(key)))
                continue
            if target == 'scope':
                if items not in ('work', 'home'):
                    problems.append('范围只能是 work（工作）或 home（自己的家）。')
                    request['scope'] = ''
                else:
                    request['scope'] = items
                continue
            for item in items if isinstance(items, list) else [items]:
                if target in ('search', 'skills', 'skill_search', 'work'):
                    if str(item).strip():  # 'work' appears only when asked, so ordinary requests look as before
                        request.setdefault(target, []).append(str(item).strip()[:200])
                else:
                    if target == 'chapters' and re.fullmatch(r'工\d+(?::\d+|:结束)?(?::\d+)?|导入[0-9]{1,15}', str(item).strip()):
                        request.setdefault(target, []).append(str(item).strip())
                        continue
                    match = re.search(r'\d+', str(item))
                    if match:
                        request.setdefault(target, []).append(int(match.group()))
    for key in request:
        if key != 'scope':
            request[key] = list(dict.fromkeys(request[key]))
    return request, problems


def context_originals(request, delivered):
    if request.get('scope', 'work') != 'work':
        return []
    return [original for original in request['originals'] if original in delivered]


def search_groups(net, query, label, reader, bookmarks, *, meanings=()):
    """Keep bookmark positions first, then add up to SEARCH_K other locations by original rank."""
    from . import chapters  # The MCP forwarder imports fetch without importing the storage layer.

    ranked = chapters.original_ranked_hits(net, query, reader, meanings=meanings)
    # Keep the previews the flat result used to show, as well as one for each newly visible location.
    preview_ids = {row['id'] for _, row in ranked[:SEARCH_K]}
    groups = {chapter: [] for chapter in bookmarks}
    limit = len(groups) + SEARCH_K
    for priority, row in ranked:
        # Unplaced originals have no chapter in common, so each keeps its own position.
        key = row['chapter'] or ('original', row['id'])
        if key in groups or len(groups) < limit:
            groups.setdefault(key, []).append((priority, row))
    lines = []
    for key, matches in groups.items():
        if key in bookmarks:
            priority, bookmark = bookmarks[key]
            parts = [bookmark]
        else:
            priority = matches[0][0]
            parts = []
        if matches:
            priority = min(priority, matches[0][0])
            rows = [row for _, row in matches]
            previews = [rows[0]] + [row for row in rows[1:] if row['id'] in preview_ids]
            parts.extend(chapters.original_search_preview(net, row, query, label, reader) for row in previews)
            more = [f'#{row["id"]}' for row in rows[1:] if row['id'] not in preview_ids]
            if more:
                parts.append('  同章另有原话 ' + ' '.join(more))
        lines.append((priority, '\n'.join(parts)))
    return lines


def search_memory(chat, net, member, query, readonly):
    from . import chapters, chat_archive, own, work_archive
    from .textindex import identifier, literal_pattern
    from .vectors import stored_hits

    care = chat.caretaker
    vec = care.search_vector(query, member)
    by_chapter, by_original = [], []
    if vec is not None:
        if net is care.net:
            by_chapter = [c for c, _ in care.chapter_vectors.search(vec, k=40, minimum=care.lit_score)]
            by_original = [i for i, _ in care.original_vectors.search(vec, k=64, minimum=care.original_score)]
        else:
            by_chapter = stored_hits(net, 'chapter_vectors', vec, 40)
            by_original = stored_hits(net, 'original_vectors', vec, 64)
    found = chapters.search_hits(net, query, SEARCH_K, meanings=by_chapter, visible=True)
    mine_words = chapters.own_words(net, member, chat.label)
    bookmarks = {c: (priority, f'第 {c} 章{chapters.days(net, c)}：{chapters.as_mine(chapters.title(net, c), mine_words)}'
                               f'{chapters.lanes_where(chapters.lane_of_chapter(net, c), net)}（可以打开）')
                 for c, priority in found.items()}
    groups = search_groups(net, query, chat.label, member, bookmarks, meanings=by_original)
    mine = own.note_search_hits(net, member, query, SEARCH_K, vector=vec)
    imported = chat_archive.search_hits_for(chat, net, member, readonly, query, vector=vec)
    combined = imported + groups + mine
    exact_query = identifier(query)
    if exact_query:
        pattern = literal_pattern(query)
        combined.sort(key=lambda hit: (not pattern.search(hit[1]), hit[0]))
    else:
        combined.sort(key=lambda hit: hit[0])
    limit = SEARCH_K * 2
    hits = combined[:limit]
    if mine and not exact_query and mine[0][0] <= hits[-1][0] and not any(note in hits for note in mine):
        hits[-1] = mine[0]
    lines = [line for _, line in hits]
    if len(combined) > len(lines):
        lines[-1] += f'\n另有{len(combined) - len(lines)}条未送，可换词搜索。'
    if not readonly and (folder := getattr(net, 'folder', None)) is not None:
        lines.extend(work_archive.search(folder, query))
    return lines


def describe_parts(request):
    """The request in pieces for the window: say is ours; names are ours (chapter numbers) or as she wrote them
    (search words, skill names), so the English window never cuts a search word apart."""
    parts = []
    if request.get('chapters'):
        parts.append({'say': '打开 ', 'ours': True, 'sep': '、', 'names': [
            f'工作记录 {n}' if str(n).startswith('工') else f'第 {n} 章' for n in request['chapters']]})
    if request['search']:
        parts.append({'say': '搜索 ', 'sep': '、', 'names': [f'“{q}”' for q in request['search']]})
    if request['originals']:
        parts.append({'say': '读原话 ', 'ours': True, 'sep': ' ', 'names': [f'#{n}' for n in request['originals']]})
    if request.get('skills'):
        parts.append({'say': '读技能 ', 'sep': '、', 'names': list(request['skills'])})
    if request.get('skill_search'):
        parts.append({'say': '找技能 ', 'sep': '、', 'names': list(request['skill_search'])})
    if request.get('work'):
        parts.append({'say': '只读看工作区 ', 'sep': '、', 'names': list(request['work'])})
    return parts or [{'say': '空请求', 'names': []}]


def said_as(parts):
    """The fetch event's words: the joined text (older readers) and the pieces (the window)."""
    return {'request': '；'.join(p['say'] + p.get('sep', '').join(p['names']) for p in parts), 'parts': parts}


def describe(request):
    return said_as(describe_parts(request))['request']
