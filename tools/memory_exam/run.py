"""CLI for the synthetic memory exam and its manual answer sheet."""
import argparse
import hashlib
import json
import os
import re
import socket
import sys
import tempfile
import uuid
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parents[2]
QUESTIONS = Path(__file__).with_name('questions.json')
BACKEND = 'offline_retrieval'
SEMANTIC = 'local_semantic_retrieval'
LIMITS = {
    BACKEND: ['自动预检用产品词索引和离线词面向量，不能代表真实语义检索。',
              '跨空间题由脚本指定工具和范围。所有成员调用均由离线记录器替代。'],
    SEMANTIC: ['自动预检用产品词索引和本机语义模型（与软件同一个向量模型），只连本机，不联网。',
               '跨空间题由脚本指定工具和范围。所有成员调用均由离线记录器替代。'],
}


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def suite_path(name):
    # Only question banks kept beside this tool, never an arbitrary path.
    path = QUESTIONS.parent / name
    if path.resolve().parent != QUESTIONS.parent or path.suffix != '.json' or not path.is_file():
        raise ValueError('题库须是本工具目录里的 .json 文件。')
    return path


def load_suite(path=QUESTIONS):
    raw = path.read_bytes()
    suite = json.loads(raw)
    if suite['schema_version'] != 1 or suite['contract']['member_calls_enabled'] is not False:
        raise ValueError('只支持关闭成员调用的第 1 版合成题库。')
    return suite, hashlib.sha256(raw).hexdigest()


def scratch_root(value):
    root = Path(value).resolve(strict=True)
    temp_paths = [Path(os.environ[key]).resolve() for key in ('TEMP', 'TMP', 'TMPDIR') if os.environ.get(key)]
    if os.name != 'nt':
        temp_paths.extend(Path(p).resolve() for p in ('/tmp', '/var/tmp', '/usr/tmp'))
    if not root.is_dir() or root.is_relative_to(SOURCE) or any(root.is_relative_to(p) for p in temp_paths):
        raise ValueError('请指定项目和系统临时目录之外的本轮实验文件夹。')
    local = os.environ.get('LOCALAPPDATA')
    if local:
        workbench = (Path(local) / 'AIWorkbench').resolve()
        scratch = workbench / 'MemoryNet-new' / 'scratch'
        if root.is_relative_to(workbench) and (not root.is_relative_to(scratch) or root == scratch):
            raise ValueError('请指定宿主分配的本轮实验文件夹。')
    return root


@contextmanager
def isolated(folder, loopback=False):
    from memorynet import paths
    real = {name: getattr(socket.socket, name) for name in ('connect', 'connect_ex')}
    real.update(create_connection=socket.create_connection, getaddrinfo=socket.getaddrinfo)

    def guard(name, host_of):
        def call(*args, **kwargs):
            # Only the semantic backend may reach its own model server on this machine.
            if not loopback or host_of(args) not in ('127.0.0.1', 'localhost', '::1'):
                raise RuntimeError('合成考试禁止联网。')
            return real[name](*args, **kwargs)
        return call

    # Route accidental default-data and temporary paths into this run, and block network operations.
    local = os.environ.get('LOCALAPPDATA')
    runtime = SOURCE if not local or (SOURCE / 'vendor').is_dir() else Path(local) / 'AIWorkbench/MemoryNet-new/app/runtime'
    app_data = folder / 'isolated-app-data'
    with patch.dict(os.environ, {'MEMORYNET_RUNTIME': str(runtime)}), \
            patch.object(paths, 'data_root', return_value=app_data), patch.object(paths, 'APP_DATA', app_data), \
            patch.object(tempfile, 'tempdir', str(folder)), \
            patch.object(socket.socket, 'connect', guard('connect', lambda a: a[1][0])), \
            patch.object(socket.socket, 'connect_ex', guard('connect_ex', lambda a: a[1][0])), \
            patch.object(socket, 'create_connection', guard('create_connection', lambda a: a[0][0])), \
            patch.object(socket, 'getaddrinfo', guard('getaddrinfo', lambda a: a[0])):
        yield


def stage3():
    return dict(status='not_run', answer=None, must_scores=None, violations=None, score=None)


def grouped_refs(question, refs, observed):
    groups, matched, missing = question['evidence_groups'], [], []
    for group in groups:
        hits = [refs[item['kind'], item['ref']] for item in group['any_of']
                if (item['kind'], item['ref']) in refs and
                (refs[item['kind'], item['ref']]['scope'], refs[item['kind'], item['ref']]['owner'],
                 item['kind'], refs[item['kind'], item['ref']]['id']) in observed]
        if not hits:
            missing.append(group['id'])
        matched.extend(hit for hit in hits if hit not in matched)
    return dict(matched_refs=matched, missing_groups=missing, evidence_ok=bool(groups) and not missing)


def identify(scope, owner, chapters, originals):
    return {(scope, owner, 'chapter', id_) for id_ in chapters} | {(scope, owner, 'original', id_) for id_ in originals}


def absent(groups, text):
    return [group for group in groups if not any(marker in text for marker in group)]


def present(markers, text):
    return [marker for marker in markers if marker in text]


def judged(check, **details):
    return {'status': 'pass' if check else 'fail', **details}


def auto_result(pipe, chat, q, refs, result):
    final = result['prompt']
    trace = [s for s in pipe.layers.trace_of(final) if not s.get('cross') and
             (s.get('scope'), s.get('round'), s.get('lane')) == (q['scope'], result['user_id'], q['lane'])]
    if len(trace) != 1:
        raise pipe.Unsupported('最终提示缺少能对应本轮、空间和栏位的记忆来源。')
    source = trace[0]
    timing = result['timing']
    before_prompt = timing['at_prompt_assembly']
    found = set(source.get('found_originals', ()))
    sent = set(source.get('originals', ()))
    scope, owner = q['scope'], q['owner']
    body = '\n'.join((final.base, final.opening, *final.recent, final.tail))
    # Check the original lines actually printed, and which candidate in its own lane could have supplied a neighbour.
    with chat.net.lock:
        lanes = dict(chat.net.db.execute('SELECT id,lane FROM originals ORDER BY id'))
    by_lane = {lane: [i for i, actual in lanes.items() if actual == lane] for lane in set(lanes.values())}
    neighbors = {}
    for candidate in found:
        lane_ids = by_lane[lanes[candidate]]
        at = lane_ids.index(candidate)
        for id_ in lane_ids[max(0, at - 1):at + 2]:
            if id_ != candidate:
                neighbors.setdefault(id_, []).append(candidate)
    headers = {int(i): lane for i, lane in re.findall(r'^原话 #(\d+)（[^\n]*?）(?:（在附栏「(.+?)」聊的）)?：', body, re.M)}
    printed = set(headers)
    lane_titles = pipe.lane_module.titles(chat.net)
    original_rows = [{'id': i, 'lane': lanes[i], 'rendered_lane': headers[i], 'candidate': i in found,
                      'neighbor_of': sorted(neighbors.get(i, []))} for i in sorted(sent & printed)]
    unexpected = sorted((printed ^ sent) | {i for i in printed & sent if
                        (i not in found and i not in neighbors) or headers[i] != lane_titles.get(lanes[i], lanes[i])})
    printed_chapters = {int(i) for i in re.findall(r'^第 (\d+) 章', body, re.M)}
    hit1 = grouped_refs(q, refs, identify(scope, owner, set(before_prompt['chapters']) | set(source.get('found', ())),
                                         {i for i, _ in before_prompt['originals']} & found))
    hit2 = grouped_refs(q, refs, identify(scope, owner, set(source.get('chapters', ())) & printed_chapters, sent & printed))
    forbidden = present(q['forbidden_text'], body)
    missing = absent(q['required_text_groups'], body)
    recent = '\n'.join(final.recent)
    missing_recent = [marker for marker in q.get('recent_required_text', ()) if marker not in recent]
    forbidden_recent = present(q.get('recent_forbidden_text', ()), recent)
    return (
        judged(hit1['evidence_ok'] and not forbidden, **hit1, forbidden_text_found=forbidden,
               raw_evidence={'trace': source, 'candidate_intersection': sorted({i for i, _ in before_prompt['originals']} & found),
                             'trace_chapters_outside_vector_candidates': sorted(set(source.get('found', ())) - set(before_prompt['chapters']))}),
        judged(hit2['evidence_ok'] and not (forbidden or missing or missing_recent or forbidden_recent or unexpected),
               **hit2, missing_text=missing, forbidden_text_found=forbidden, missing_recent=missing_recent,
               forbidden_recent=forbidden_recent, payload_evidence={'trace': list(pipe.layers.trace_of(final)),
                                                                  'originals': original_rows, 'unexpected_originals': unexpected}),
    )


SWEEP = (0.40, 0.45, 0.48, 0.50, 0.52, 0.55)


def ref_names(groups):
    return {item['ref'] for group in groups for item in group['any_of']}


def diagnose(pipe, chat, q, refs, result, first):
    """Separate a semantic hit from a keyword rescue, and keep every score for the threshold sweep."""
    rank = pipe.ranking(chat, q, refs, result['user_id'])
    target, distractor = ref_names(q['evidence_groups']), ref_names(q.get('distractor_groups', ()))
    at = result['timing']['at_prompt_assembly']
    vector = {('chapter', i) for i in at['chapters']} | {('original', i) for i, _ in at['originals']}
    matched = {(m['kind'], m['id']) for m in first['matched_refs']}
    route = ('semantic' if matched & vector else 'keyword_only' if first['status'] == 'pass' else 'missed')
    pick = lambda names: [dict(kind=kind[:-1], **row) for kind in ('chapters', 'originals')
                          for row in rank[kind] if row['ref'] in names]
    return dict(route=route, target_scores=pick(target), distractor_scores=pick(distractor),
                top=dict(chapters=rank['chapters'][:8], originals=rank['originals'][:8]), ranking=rank)


def sweep(questions, rows):
    """What the semantic route alone would light at each floor; keyword retrieval is not simulated."""
    table = []
    for floor in SWEEP:
        entry = dict(floor=floor, questions={})
        for q in questions:
            found = rows[q['id']].get('semantic_diagnosis')
            if not found:
                continue
            rank = found['ranking']
            lit = [r for r in rank['chapters'][:rank['chapters_per_turn']] if r['score'] >= floor]
            lit += [r for r in rank['originals'][:rank['originals_per_turn'] + 4]
                    if r['score'] >= floor][:rank['originals_per_turn']]
            target, distractor = ref_names(q['evidence_groups']), ref_names(q.get('distractor_groups', ()))
            entry['questions'][q['id']] = dict(
                target=sorted(r['ref'] for r in lit if r['ref'] in target),
                distractors=sorted(r['ref'] for r in lit if r['ref'] in distractor),
                other=sorted(str(r['ref']) for r in lit if r['ref'] not in target | distractor))
        values = entry['questions'].values()
        entry.update(target_hit=sum(bool(v['target']) for v in values),
                     with_distractor=sum(bool(v['distractors']) for v in values),
                     with_other=sum(bool(v['other']) for v in values), total=len(entry['questions']))
        table.append(entry)
    return table


def explicit_result(pipe, q, refs, result):
    call, output = result['tool_call'], result['output']
    scope, owner = result['source_key']
    raw = call['result']
    wanted = q['evidence_scope'], q['evidence_owner']
    identity_ok = ((scope, owner) == wanted and call['member'] == q['member'] and call['arguments']['scope'] == scope
                   and ('范围：自己的家网' if scope == 'home' else '范围：工作网') in raw)
    unchanged = all(check['unchanged'] for check in result['read_only'])
    hit1 = grouped_refs(q, refs, identify(scope, owner, *pipe.tool_ids(raw)) if identity_ok else set())
    hit2 = grouped_refs(q, refs, identify(scope, owner, *pipe.tool_ids(output)) if identity_ok else set())
    missing1, missing2 = (absent(q['required_text_groups'], text) for text in (raw, output))
    excluded1, excluded2 = (present(q['tool_result_forbidden_text'], text) for text in (raw, output))
    whole = '\n'.join(str(item.get('content') or item.get('output') or '') for item in result['messages'])
    excluded2 += present(q['forbidden_text'], whole)
    return (
        judged(hit1['evidence_ok'] and unchanged and not (missing1 or excluded1), **hit1,
               missing_text=missing1, forbidden_text_found=excluded1,
               raw_evidence={'call': call, 'read_only': result['read_only'], 'lookup_count': result['fetches']}),
        judged(hit2['evidence_ok'] and unchanged and not (missing2 or excluded2), **hit2,
               missing_text=missing2, forbidden_text_found=excluded2,
               payload_evidence={'call_id': 'offline-search', 'result_body': output, 'raw_result_unchanged': output == raw}),
    )


def run(root, suite, suite_hash, sequential_debug=False, backend=BACKEND):
    folder = root / ('memory-exam-' + uuid.uuid4().hex)
    folder.mkdir()
    rows, packets, groups, seeds = {}, [], {}, {}
    datasets = {d['id']: d for d in suite['datasets']}
    pairings = {g['id']: g for g in suite['execution_groups']}
    questions = {q['id']: q for q in suite['questions']}
    for q in questions.values():
        rows[q['id']] = {key: q[key] for key in ('route', 'member', 'scope', 'owner', 'lane')} | dict(
            suite_id=suite['suite_id'], question_id=q['id'], backend=backend, dataset_copy=None, user_id=None,
            request_id=None, timing=None, execution_group=q.get('execution_group'), stage3=stage3(),
            limitations=[q['limitations']] if q.get('limitations') else [])
    with isolated(folder, loopback=backend == SEMANTIC), semantic_models(backend) as local:
        from . import pipeline as pipe

        mode = 'sequential_only' if sequential_debug else 'parallel'
        for q in questions.values():
            group_id = q.get('execution_group')
            if group_id in groups:
                continue
            group = pairings[group_id] if group_id else None
            batch = [questions[id_] for id_ in group['question_ids']] if group else [q]
            dataset = q['dataset']
            model = pipe.LocalVectors(local) if local else pipe.OfflineVectors()
            seed_dir = folder / 'seeds' / dataset
            copy_dir = folder / 'copies' / (group_id or q['id'])
            try:
                if dataset not in seeds:
                    seeds[dataset] = pipe.seed(seed_dir, datasets[dataset], suite['contract']['seed_format']['settings'], group, model)
                refs, net_keys = seeds[dataset]
                with pipe.open_copy(seed_dir, copy_dir, model) as chat:
                    for b in batch:
                        rows[b['id']]['dataset_copy'] = copy_dir.relative_to(folder).as_posix()
                    if q['route'] == 'automatic_preflight':
                        results, execution = pipe.preflight(chat, batch, mode)
                        if group_id:
                            groups[group_id] = execution
                    elif q['route'] == 'explicit_scope_tool':
                        results, execution = [pipe.cross_scope(chat, q, net_keys)], None
                    else:
                        raise pipe.Unsupported('题库要求的检索路径尚未接入。')
                    for b, result in zip(batch, results):
                        row = rows[b['id']]
                        row.update({key: result[key] for key in ('user_id', 'request_id', 'timing')})
                        prompt = pipe.payload(result['prompt'])
                        if b['route'] == 'explicit_scope_tool':
                            first, second = explicit_result(pipe, b, refs, result)
                            row['limitations'].append('本路径没有预检请求编号或等待时序。续接在 Responses 请求边界离线截取。')
                            prompt['messages'] = result['messages']
                        else:
                            first, second = auto_result(pipe, chat, b, refs, result)
                            row['semantic_diagnosis'] = diagnose(pipe, chat, b, refs, result, first)
                        if execution and execution['mode'] != 'parallel':
                            row['sequential_debug' if sequential_debug else 'unconfirmed_overlap'] = {'stage1': first, 'stage2': second}
                            row['limitations'].append('未取得同一副本里两次真实交叠的预检证据。')
                            row.update(stage1=empty_stage('unsupported'), stage2=empty_stage('unsupported'))
                            continue
                        row.update(stage1=first, stage2=second)
                        packet = dict(question_id=b['id'], member=b['member'], backend=backend, payload=prompt,
                                      payload_sha256=digest(prompt))
                        row['payload_sha256'] = packet['payload_sha256']
                        packets.append(packet)
            except Exception as exc:
                status = 'unsupported' if isinstance(exc, pipe.Unsupported) else 'error'
                if group_id and group_id not in groups:
                    groups[group_id] = {'mode': status, 'reason': str(exc)}
                for b in batch:
                    row = rows[b['id']]
                    row['limitations'].append(str(exc))
                    for key in ('stage1', 'stage2'):
                        row.setdefault(key, empty_stage(status))
    report = dict(suite_id=suite['suite_id'], suite_sha256=suite_hash, backend=backend,
                  mode=suite['contract']['default_mode'], fixed_hits=False, execution_groups=groups, questions=list(rows.values()),
                  limitations=LIMITS[backend], threshold_sweep=sweep(questions.values(), rows))
    write(folder / 'report.json', report)
    write(folder / 'prompts.json', dict(suite_id=suite['suite_id'], suite_sha256=suite_hash, prompts=packets))
    return folder, report


@contextmanager
def semantic_models(backend):
    if backend != SEMANTIC:
        yield None
        return
    from memorynet import local_model, paths
    # Resolve the model under the isolated runtime, never the default chosen at import time.
    models = local_model.LocalModels(embed_model=paths.runtime_dir() / 'models' / local_model.EMBED_MODEL.name)
    try:
        if not models.embed_server.available():
            raise ValueError('本机没有找到语义模型或 llama-server。')
        models.embed(['预热'])  # Start the server before any timed preflight.
        yield models
    finally:
        models.stop()


def empty_stage(status):
    return dict(status=status, matched_refs=[], missing_groups=None, raw_evidence=None, missing_text=None,
                forbidden_text_found=None, payload_evidence=None)


def run_file(folder, name):
    path = folder / name
    if path.resolve() != path:
        raise ValueError('报告或答卷路径不能指向本次运行目录之外。')
    return path


def grade(root, run_id, suite, suite_hash):
    if not re.fullmatch(r'memory-exam-[0-9a-f]{32}', run_id):
        raise ValueError('运行编号格式不正确。')
    folder = run_file(root, run_id)
    report, packets, answers = (json.loads(run_file(folder, name).read_text(encoding='utf-8'))
                                for name in ('report.json', 'prompts.json', 'answers.json'))
    if any(item['suite_sha256'] != suite_hash or item['suite_id'] != suite['suite_id'] for item in (report, packets)):
        raise ValueError('题库版本与本次运行记录不一致。')
    questions = {q['id']: q for q in suite['questions']}
    prompts = {p['question_id']: p for p in packets['prompts']}
    rows = {row['question_id']: row for row in report['questions']}
    seen = set()
    for entry in answers:
        qid = entry['question_id']
        packet = prompts.get(qid)
        if qid in seen or not packet or entry['backend'] != packet['backend'] or not (
                entry['payload_sha256'] == packet['payload_sha256'] == digest(packet['payload']) == rows[qid]['payload_sha256']):
            raise ValueError(f'{qid} 的答卷重复或无法与提示及后端核对。')
        seen.add(qid)
        answer = entry['answer']
        if not isinstance(answer, str) or not answer.strip():
            raise ValueError(f'{qid} 缺少成员实际答卷。')
        scores, hits = entry.get('must_scores'), entry.get('must_not_hits')
        result = stage3() | {'answer': answer}
        if scores is not None or hits is not None:
            rubric = questions[qid]['rubric']
            if (not isinstance(scores, list) or len(scores) != len(rubric['must']) or
                    any(type(s) is not int or s not in (0, 1) for s in scores) or
                    not isinstance(hits, list) or len(hits) != len(rubric['must_not']) or
                    any(type(h) is not bool for h in hits)):
                raise ValueError(f'{qid} 需要人工逐项给出 0/1 与是否违规。')
            result.update(status='pass' if all(scores) and not any(hits) else 'fail', score=sum(scores),
                          must_scores=scores, violations=[i + 1 for i, hit in enumerate(hits) if hit])
        rows[qid]['stage3'] = result
    # Preserve the original offline report. A rejected answer sheet creates no new report.
    write(run_file(folder, 'graded-report.json'), report)
    return folder, report


def main():
    parser = argparse.ArgumentParser(description='仅用合成容器运行记忆网考试。')
    parser.add_argument('--scratch-root', required=True, help='宿主分配的本轮实验目录')
    commands = parser.add_subparsers(dest='action', required=True)
    run_parser = commands.add_parser('run', help='运行前两关，并导出待答提示')
    run_parser.add_argument('--sequential-debug', action='store_true')
    run_parser.add_argument('--semantic', action='store_true', help='用本机语义模型代替离线词面向量')
    commands.add_parser('grade', help='导入答卷与人工分数').add_argument('--run-id', required=True)
    parser.add_argument('--questions', default=QUESTIONS.name, help='本工具目录里的题库文件名')
    args = parser.parse_args()
    try:
        root = scratch_root(args.scratch_root)
        suite, suite_hash = load_suite(suite_path(args.questions))
        folder, report = (run(root, suite, suite_hash, args.sequential_debug, SEMANTIC if args.semantic else BACKEND)
                          if args.action == 'run'
                          else grade(root, args.run_id, suite, suite_hash))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(2, f'无法完成考试操作：{exc}\n')
    print(folder)
    for row in report['questions']:
        found = row.get('semantic_diagnosis')
        best = max((s['score'] for s in found['target_scores']), default=None) if found else None
        print(row['question_id'], *(row[f'stage{i}']['status'] for i in (1, 2, 3)),
              *((found['route'], f'正确来源最高分 {best}') if found else ()))
    for entry in report.get('threshold_sweep', ()):
        print(f"门槛 {entry['floor']:.2f}：语义命中 {entry['target_hit']}/{entry['total']}，"
              f"混入干扰 {entry['with_distractor']}，混入其他 {entry['with_other']}")
    if any(row[f'stage{i}']['status'] == 'error' for row in report['questions'] for i in (1, 2)):
        return 1
    return 0


if __name__ == '__main__':
    sys.dont_write_bytecode = True
    raise SystemExit(main())
