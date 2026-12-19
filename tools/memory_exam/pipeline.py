"""Run the real memory and prompt paths against copies of synthetic nets."""
import copy
import datetime as dt
import json
import re
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from hashlib import blake2s
from shutil import copytree
from unittest.mock import patch

from memorynet import chapters, chatgpt_signin, lanes as lane_module, layers, net as net_module, own
from memorynet.connector_gpt import _MemoryRunner
from memorynet.groupchat import GroupChat, LABELS
from memorynet.homenet import Home
from memorynet.textindex import tokens
from memorynet.vectors import VectorIndex, np

QUERY_TIME = '2026-11-18T13:00:00+00:00'
FILLER_TIME = dt.datetime.fromisoformat('2026-11-18T12:00:00+00:00')
FILLERS = ('傍晚转晴，风小了一些。', '午餐吃了番茄汤。', '沿街散步走了两圈。',
           '电影散场后买了水。', '把空盒叠在门边收纳。')
WAIT = 0.5


class Unsupported(RuntimeError):
    pass


class OfflineVectors:
    """Hashed lexical cosine. Both index and query use only their own text."""

    def __init__(self):
        self.on_query = None

    def embed(self, texts, query=False):
        if query and self.on_query is not None:
            self.on_query()
        vectors = []
        for text in texts:
            vector = np.zeros(4096, dtype=np.float32)
            for word, count in Counter(tokens(text)).items():
                hashed = int.from_bytes(blake2s(word.encode(), digest_size=4).digest())
                vector[hashed % len(vector)] += count if hashed & 4096 else -count
            vectors.append(vector / max(1, np.linalg.norm(vector)))
        return vectors


class LocalVectors:
    """The product's own embedding model (LocalModels.embed) on a private local server."""

    def __init__(self, models):
        self.models = models
        self.on_query = None

    def embed(self, texts, query=False):
        if query and self.on_query is not None:
            self.on_query()
        return self.models.embed(texts, query)


def record(net, row):
    with patch.object(net_module, '_now', return_value=row['created']):
        return net.record(row['speaker'], row['text'], member=row.get('member', ''), lane=row['lane'])


def seed(folder, dataset, settings, group, model):
    work = net_module.MemoryNet(folder / 'work')
    home = Home(folder / 'home')
    refs, nets = {}, {('work', None): work}
    vectors = {}
    settings = settings | (group or {}).get('settings_override', {})

    def target(row):
        key = row['scope'], row['owner']
        if key not in nets:
            nets[key] = home.net(key[1])
        if key not in vectors:
            net = nets[key]
            for name, value in settings.items():
                net.set_setting('dev_mode' if name == 'developer_mode' else name, value)
            vectors[key] = [VectorIndex(net.db, net.lock, table) for table in ('original_vectors', 'chapter_vectors')]
        return nets[key], vectors[key]

    def remember(row, kind, id_):
        refs[kind, row['ref']] = dict(dataset=dataset['id'], scope=row['scope'], owner=row['owner'],
                                    lane=row['lane'], kind=kind, ref=row['ref'], id=id_)

    def original(row):
        net, (index, _) = target(row)
        id_ = record(net, row)
        if row['speaker'] == 'ai' and chapters.round_of(net, id_) != refs['original', row['round_ref']]['id']:
            raise ValueError('原话与题库指定轮次不一致。')
        index.put(id_, model.embed([row['text']])[0])
        remember(row, 'original', id_)

    def chapter(row):
        net, (_, index) = target(row)
        source = [refs['original', ref] for ref in row['original_refs']]
        if any((r['scope'], r['owner'], r['lane']) != (row['scope'], row['owner'], row['lane']) for r in source):
            raise ValueError('合成章节跨了容器或栏位。')
        rounds = sorted({chapters.round_of(net, r['id']) for r in source})
        created, updated = [net.db.execute('SELECT created FROM originals WHERE id=?', (i,)).fetchone()[0]
                            for i in (rounds[0], rounds[-1])]
        id_ = net.db.execute('INSERT INTO chapters(title,outcome,line,first_round,last_round,rounds,written,created,updated) '
                             'VALUES(?,?,?,?,?,?,?,?,?)', (row['title'], row['summary'], row['line'], rounds[0], rounds[-1],
                                                           len(rounds), len(rounds), created, updated)).lastrowid
        net.db.executemany('INSERT INTO chapter_rounds VALUES(?,?)', [(id_, rnd) for rnd in rounds])
        body = ' '.join(row[k] for k in ('title', 'summary', 'line'))
        net.db.execute('INSERT INTO chapter_index(rowid,words) VALUES(?,?)', (id_, chapters.index_text(body)))
        index.put(id_, model.embed([body])[0])
        remember(row, 'chapter', id_)

    try:
        for row in dataset['originals']:
            original(row)
        for row in dataset['chapters']:
            chapter(row)
        lanes = dict.fromkeys((r['scope'], r['owner'], r['lane']) for r in dataset['originals'])
        for n, (scope, owner, lane) in enumerate(lanes):
            for i, message in enumerate(FILLERS):
                ref = f'filler-{n}-{i}'
                created = (FILLER_TIME + dt.timedelta(minutes=n * len(FILLERS) + i)).isoformat()
                row = dict(ref=ref, scope=scope, owner=owner, lane=lane, created=created, speaker='user', text=message)
                original(row)
                chapter(dict(row, title=message, summary=message, line=message, original_refs=[ref]))
        for row in (group or {}).get('recent_seed_after_filler', []):
            original(row)
        for net in nets.values():
            chapters.index_originals(net)
        return refs, tuple(nets)
    finally:
        home.close()
        work.close()


def payload(prompt):
    if isinstance(prompt, layers.Layered):
        return {key: getattr(prompt, key) for key in ('base', 'opening', 'recent', 'user', 'tail', 'mark', 'said')} | {
            'text': str(prompt)}
    return {'text': str(prompt)}


def memory_snapshot(net):
    with net.lock:
        tables = {table: [list(row) for row in net.db.execute(f'SELECT * FROM {table} ORDER BY 1, 2')]
                  for table in ('originals', 'chapters', 'chapter_rounds')}
        tables['original_texts'] = [net.care_original_text(row[0]) for row in tables['originals']]
    store = own.of(net)
    with store.lock:
        tables['private_notes'] = [list(row) for row in store.db.execute(
            'SELECT id,member,title,body,source,created FROM self_notes ORDER BY id')]
        tables['private_pages'] = [list(row) for row in store.db.execute('SELECT * FROM identity_pages ORDER BY member')]
    return tables


class OfflineMember:
    def __init__(self, member):
        self.label = LABELS.get(member, {'deepseek': 'DeepSeek'}.get(member, member.title()))
        self.native_memory = False
        self.capture = None

    def send(self, prompt, cancelled, tool_session=None, **options):
        self.capture(prompt, cancelled, tool_session)
        return ''  # There is no member answer in this run.


@contextmanager
def open_copy(seed_dir, folder, model):
    copytree(seed_dir, folder)
    members = {m: OfflineMember(m) for m in ('claude', 'gpt', 'codex', 'deepseek')}
    chat = GroupChat(folder / 'work', members=members, models=model, wait=WAIT)
    chat.space_id = 'memory-exam'
    chat.release_home = folder
    chat.home_backend = Home(folder / 'home', label=chat.label)
    try:
        yield chat
    finally:
        chat.caretaker.stop(save=False, stop_models=False)
        chat.home_backend.close()
        chat.net.close()


def candidates(caretaker, user_id, done=None):
    with caretaker.turn_lock:
        at = time.perf_counter_ns()
        result = dict(captured_ns=at, chapters=caretaker.turn_chapters.get(user_id, [])[:],
                      originals=caretaker.turn_originals.get(user_id, [])[:])
        if done is not None:
            result['event_set_when_sampled'] = done.is_set()
        return result


def preflight(chat, questions, mode):
    """Start only the real prelight lanes. The caretaker and chapter writer stay stopped."""
    histories = [chat.history(q['lane'])[0] for q in questions]
    ids = [record(chat.net, dict(q, created=QUERY_TIME, speaker='user', text=q['query'])) for q in questions]
    caretaker = chat.caretaker
    snapshots, requests, overlap = {}, {}, {}
    original_wait = caretaker.wait_prelit
    parallel = len(questions) > 1 and mode == 'parallel'
    barrier = threading.Barrier(len(questions), timeout=WAIT * 4) if parallel else None
    if len(set(ids)) != len(ids) or len({q['member'] for q in questions}) != len(questions):
        raise Unsupported('并行题须能绑定独立轮次和成员。')

    def query_start():
        thread = threading.current_thread().name
        entered = time.perf_counter_ns()
        try:
            barrier.wait()
        except threading.BrokenBarrierError:
            return  # The group will be reported as unsupported even if retrieval later finishes.
        overlap[thread] = {'entered_ns': entered, 'released_ns': time.perf_counter_ns()}

    def wait(member, timeout, done):
        reached = original_wait(member, timeout, done)
        returned_ns = time.perf_counter_ns()
        user_id, _ = done.prelight_key
        snap = candidates(caretaker, user_id, done)
        snap.update(wait_returned_ns=returned_ns, event_reached=reached, request_id=done.prelight_id)
        snapshots[user_id], requests[user_id] = snap, done
        return reached

    def one(question, recent, user_id):
        member, text = question['member'], question['query']
        with chat.busy_lock:
            chat.busy[member] = {'since': user_id, 'lane': question['lane']}
        memory = chat._prepare(text, [member], user_id, isolated=True)[member]
        assembled = chat.prompt(member, [member], text, memory, recent)
        at_assembly = candidates(caretaker, user_id)
        sent = []
        chat.members[member].capture = lambda final, *_: sent.append(final)
        chat._converse_with_delivery(member, assembled)
        if len(sent) != 1 or not isinstance(sent[0], layers.Layered) or sent[0].user != text:
            raise Unsupported('无法在离线连接器核对最终分层提示。')
        return {'user_id': user_id, 'prompt': sent[0], 'assembled': at_assembly}

    for q in questions:
        member = q['member']
        caretaker._lane(member)
        with caretaker.lanes_lock:
            caretaker._start_lane(member, caretaker.lanes[member])
    if barrier is not None:
        chat.models.on_query = query_start
    try:
        with patch.object(caretaker, 'wait_prelit', side_effect=wait):
            if parallel:
                with ThreadPoolExecutor(max_workers=len(questions)) as pool:
                    futures = [pool.submit(one, q, recent, uid) for q, recent, uid in zip(questions, histories, ids)]
                    results = [future.result() for future in futures]
            else:
                results = [one(q, recent, uid) for q, recent, uid in zip(questions, histories, ids)]
        log = chat.net.folder / 'prelight_wait.jsonl'
        if not log.is_file():
            raise Unsupported('产品没有写出可核对的等待日志。')
        logs = [json.loads(line) for line in log.read_text(encoding='utf-8').splitlines()]
        for result, q in zip(results, questions):
            uid = result['user_id']
            deadline, done = snapshots[uid], requests[uid]
            lines = [line for line in logs if line['user_id'] == uid and any(
                m['member'] == q['member'] and m['request_id'] == done.prelight_id for m in line['members'])]
            if len(lines) != 1:
                raise Unsupported('缺少可与本轮请求编号相互核对的等待日志。')
            member_timing = next(m for m in lines[0]['members'] if m['request_id'] == done.prelight_id)
            finished = done.wait(WAIT * 4)
            completion = getattr(done, 'prelight_result', None) if finished else None
            result.update(request_id=done.prelight_id, timing={
                'wait_log': lines[0], 'at_wait_end': deadline, 'at_prompt_assembly': result.pop('assembled'),
                'completion_observed_after_assembly': completion,
                'over_500ms': (completion['total_ms'] > 500 if completion and completion['completed'] else None),
                'finished_after_wait': bool(completion and completion['completed'] and not member_timing['caught_up']),
            })
            thread = caretaker.lanes[q['member']]['thread'].name
            if thread in overlap:
                overlap[thread].update(member=q['member'], user_id=uid, request_id=done.prelight_id)
        proved = barrier is not None and len(overlap) == len(questions) and (
            max(t['entered_ns'] for t in overlap.values()) <= min(t['released_ns'] for t in overlap.values()))
        execution = None if len(questions) == 1 else dict(
            mode='parallel' if proved else 'unsupported' if parallel else 'sequential_only', intervals=overlap)
        return results, execution
    finally:
        chat.models.on_query = None


def ranking(chat, question, refs, user_id):
    """Every candidate's similarity to the query, ranked like prelight does but with no floor and no cut."""
    names = {(r['scope'], r['owner'], kind, r['id']): ref for (kind, ref), r in refs.items()}
    key = question['scope'], question['owner']
    vec = chat.models.embed([question['query']], query=True)[0]
    skip = chat.net.care_recent_rounds(chapters.lane_of(chat.net, user_id))
    care = chat.caretaker

    def rows(index, kind, exclude=()):
        return [dict(ref=names.get((*key, kind, id_)), id=id_, score=round(score, 4))
                for id_, score in index.search(vec, k=index.count, exclude=exclude)]
    return dict(chapters=rows(care.chapter_vectors, 'chapter'),
                originals=rows(care.original_vectors, 'original', skip),
                chapter_floor=care.lit_score, original_floor=care.original_score,
                chapters_per_turn=4, originals_per_turn=care.originals_per_turn)


def cross_scope(chat, question, net_keys):
    member, text = question['member'], question['query']
    plan = question['tool_plan']
    if len(plan) != 1 or plan[0]['name'] != 'memory_search':
        raise Unsupported('目前只支持一次显式的跨空间搜索。')
    args = plan[0]['arguments']
    source_key = (args.get('scope'), member if args.get('scope') == 'home' else None)
    if source_key not in net_keys or source_key[0] == question['scope']:
        raise Unsupported('题库没有对应的跨空间合成容器。')
    all_nets = {key: chat.net if key[0] == 'work' else chat.home_backend.net(key[1]) for key in net_keys}
    user_ids, requests, results, sent = [], [], [], []
    connector = chat.members[member]
    connector.native_memory = True

    def capture(prompt, cancelled, session):
        if session is None or session.member != member or session.home != (question['scope'] == 'home'):
            raise Unsupported('缺少目标成员本轮的记忆工具权限。')

        @contextmanager
        def record_request(_url, request, *_):
            requests.append(copy.deepcopy(request['input']))
            yield len(requests)

        def response(number, *_args, **_kwargs):
            if number == 1:
                return '', [{'type': 'function_call', 'call_id': 'offline-search', 'name': 'memory_search',
                             'arguments': json.dumps(args, ensure_ascii=False)}]
            if number == 2:
                return '离线记录结束', []  # Only stops the loop, never exported as a member answer.
            raise Unsupported('工具续接产生了额外请求。')

        def lookup(name, raw):
            result = runner.run(name, raw)  # Through the actual MemoryTools.run.
            results.append({'member': session.member, 'name': name, 'arguments': json.loads(raw), 'result': result})
            return result

        before = {key: memory_snapshot(net) for key, net in all_nets.items()}
        counters = {key: (net.db.total_changes, dict(net.reads)) for key, net in all_nets.items()}
        runner = _MemoryRunner(session)
        with patch.object(chatgpt_signin, '_sent', side_effect=record_request), \
                patch.object(chatgpt_signin, '_consume_items', side_effect=response):
            chatgpt_signin.respond_with_tools(prompt, 'memory-exam-offline', cancelled,
                                              tools=session.tools, run_tool=lookup)
        after = {key: memory_snapshot(net) for key, net in all_nets.items()}
        checks = [dict(scope=key[0], owner=key[1], unchanged=before[key] == after[key],
                       total_changes_delta=net.db.total_changes - counters[key][0], before_reads=counters[key][1],
                       after_reads=dict(net.reads)) for key, net in all_nets.items()]
        sent.append((prompt, checks, session.stats.get('fetches')))

    connector.capture = capture
    if question['scope'] == 'work':
        uid = record(chat.net, dict(question, created=QUERY_TIME, speaker='user', text=text))
        user_ids.append(uid)
        chat.busy[member] = {'since': uid, 'lane': question['lane']}
        # Explicit scope questions test search and continuation, not automatic preflight.
        memory = chat.memory_for(member, text, user_id=uid).text
        chat._converse_with_delivery(member, chat.prompt(member, [member], text, memory, []))
    else:
        home = chat.home_backend
        home.open_page()
        original = home.record_input
        errors = []
        chat.on_event = lambda name, event: errors.append(event['text']) if name == 'error' else None

        def record_input(*args, **kwargs):
            with patch.object(net_module, '_now', return_value=QUERY_TIME):
                uid = original(*args, **kwargs)
            user_ids.append(uid)
            return uid

        with patch.object(home, 'record_input', side_effect=record_input):
            chat._home_round(member, text)
        if errors:
            raise RuntimeError(errors[0])
    if len(sent) != 1 or len(requests) != 2 or len(results) != 1 or len(user_ids) != 1:
        raise Unsupported('无法核实搜索调用、提示续接与本轮输入一一对应。')
    prompt, checks, fetches = sent[0]
    outputs = [item['output'] for item in requests[-1] if item.get('type') == 'function_call_output'
               and item.get('call_id') == 'offline-search']
    if len(outputs) != 1:
        raise Unsupported('续接消息没有携带可对应本次调用的工具输出。')
    return dict(user_id=user_ids[0], request_id=None, timing=None, prompt=prompt, messages=requests[-1],
                tool_call=results[0], output=outputs[0], read_only=checks, fetches=fetches,
                source_key=source_key)


def tool_ids(text):
    originals, chapters_found = set(), set()
    for line in text.splitlines():
        original = re.match(r'^(?:第 \d+ 章(?:（在附栏「.*?」聊的）)?|还没分章(?:（在附栏「.*?」聊的）)?).*? · 原话 #(\d+)（', line)
        chapter = re.match(r'^第 (\d+) 章.*（可以打开）$', line)
        if original:
            originals.add(int(original[1]))
        elif chapter:
            chapters_found.add(int(chapter[1]))
    return chapters_found, originals
