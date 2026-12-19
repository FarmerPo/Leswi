"""Match a continuation to an approved relay and prepare its existing confirmation card."""
import json

from . import build, lanes, modes, relay


def _source(chat, rid, run):
    origin = getattr(chat, '_relay_origins', {}).get(rid)
    if origin:
        return origin
    original = run.get('user_id')
    if not original:  # Old journals did not keep the original ID.
        with chat.net.lock:
            row = chat.net.db.execute(
                "SELECT user_id FROM worklog.executions WHERE json_extract(metadata, '$.relay[0]')=? ORDER BY started LIMIT 1",
                (rid,)).fetchone()
        original = row[0] if row else None
    return (chat.net.care_original_text(original) or '', original) if original else ('', None)


def find(chat, text, lane, named):
    project = chat.project()
    runs = chat.relay.snapshot()['runs']
    for rid, run in reversed(list(runs.items())):
        if chat.project_key(run['project']) != chat.project_key(project):
            continue
        own_lane = run.get('lane', run.get('scoped_lane'))
        if own_lane is None:
            _, original = _source(chat, rid, run)
            if original is None:
                continue
            own_lane = lanes.lane_of(chat.net, original)
        if own_lane == lane:
            break
    else:
        return None
    candidates = {s.get('ordinal', i + 1): (i, s) for i, s in enumerate(run['steps']) if (not named or s['member'] in named)
                  and not s.get('resumed_to')
                  and s['status'] in ('等待', '进行中', '停止', '失败', '待核实')}
    if not candidates:
        return None
    rows = '\n'.join(f'第 {i} 步，{chat.label(s["member"])}，{s["status"]}，{modes.brief(s["what"], 200)}'
                     for i, (_, s) in candidates.items())
    prompt = ('判断用户是否明确要求开始或继续当前对话里一个已经确认的接力步骤。只输出 JSON，'
              '字段「续做」为布尔值。「步骤」填唯一对应的数字，无法唯一确定时填 0。'
              '「开始第二步」对应第 2 步；「你继续吧」只有唯一对应的任务时才填步号。'
              '询问状态或按钮位置、转述、讨论做法、让人别开工、另起任务，都填续做 false。'
              '候选：\n' + rows + '\n用户这句话：' + text[:1200])
    try:
        answer = chat.caretaker.models.chat_json(prompt, max_tokens=60)
    except Exception:
        return None
    if not isinstance(answer, dict) or answer.get('续做') is not True or type(answer.get('步骤')) is not int:
        return None
    number = answer['步骤']
    return rid, candidates[number][0] if number in candidates else None


def continue_message(chat, text, lane, named):
    match = find(chat, text, lane, named)
    if match is None:
        return False
    rid, index = match
    with chat.busy_lock:
        # Resolve again after classification, which runs outside the scheduler lock.
        run = chat.relay.snapshot()['runs'].get(rid)
        if not run or chat.project_key(run['project']) != chat.project_key(chat.project()):
            return False
        original = chat.net.record('user', text, lane=lane)
        chat.on_event('user', {'id': original, 'text': text, 'invited': [], 'files': [], 'way': 'resume', 'route': '',
                               'lane': lane})
        if index is None:
            note = '请说清楚要继续第几步。'
        else:
            if run['halted']:
                try:
                    offer(chat, rid, index, original, said=text)
                    note = ''
                except ValueError as exc:
                    note = str(exc)
            else:
                note = _step_status(chat, run, index)
        if note:
            chat.keep_notice(note, 'relay_feedback', after=original, lane=lane)
            chat.on_event('notice', {'kind': 'relay_feedback', 'text': note, 'lane': lane, 'after': original, 'kept': True})
        chat.on_event('done', {'results': {}})
    return True


def _step_status(chat, run, index):
    step = run['steps'][index]
    number = step.get('ordinal', index + 1)
    if step['status'] == '等待':
        for i, prior in enumerate(run['steps'], 1):
            if prior['id'] not in step.get('needs', ()):
                continue
            previous = prior.get('ordinal', i)
            if prior['status'] != '完成':
                return f'第 {number} 步已在接力单里排队，等第 {previous} 步完成。'
            if prior.get('review') not in (None, '通过'):
                return f'第 {number} 步已在接力单里排队，等 {chat.label(prior["reviewer"])} 验收第 {previous} 步。'
        return f'第 {number} 步已在接力单里排队，沿用已确认的文件范围。'
    if step['status'] == '进行中':
        return f'第 {number} 步正在做，沿用已确认的文件范围。'
    if step['status'] == '完成':
        return f'第 {number} 步已经交付，请查看它的验收状态。'
    return f'第 {number} 步当前状态为「{step["status"]}」，请查看原接力单。'


def _remaining(steps, index):
    selected = {steps[index]['id']}
    result = [steps[index]]
    for step in steps[index + 1:]:
        if step['status'] != '完成' and not step.get('resumed_to') and selected.intersection(step.get('needs', ())):
            selected.add(step['id'])
            result.append(step)
    return result, selected


def offer(chat, rid, index, user_id, *, added=(), said=''):
    """Restart the chosen leg and its unfinished dependants through the ordinary scoped scheduler."""
    run = chat.relay.snapshot()['runs'][rid]
    steps = run['steps']
    if not run['halted'] or steps[index].get('resumed_to') or steps[index]['status'] not in ('失败', '停止', '待核实'):
        raise ValueError('这一步的状态已变，请查看原接力单。')
    number = steps[index].get('ordinal', index + 1)
    if not added and any(card.get('resume', {}).get('run') == rid and card['resume']['step'] == number
                         for card in chat.build_requests.values()):
        return  # Keep a pending expansion card and its added files when the user asks to resume again.
    project = run['project']
    if project and not chat.registered(project):
        raise ValueError('原来的项目已不在清单里，请重新安排。')
    remaining, ids = _remaining(steps, index)
    items, missing, carried = [], set(), {}
    previous = {s['id']: s for s in steps}
    for step in remaining:
        needs = step.get('needs', [])
        prior = [previous[n] for n in needs if n not in ids]
        for dep in prior:
            if dep['status'] == '完成' and dep.get('review') in ('通过', None):
                if dep.get('output'):
                    carried[dep['id']] = dep['output']
            else:
                missing.add(dep['id'])
        item = {'编号': step['id'], '成员': step['member'], '验收人': step['reviewer'],
                '做什么': step.get('instruction') or step['what'], '等谁': [n for n in needs if n in ids],
                '图片': relay.pictures(list(dict.fromkeys([*step.get('pictures', []),
                          *(p for dep in prior if dep['id'] in carried for p in carried[dep['id']].get('图片', []))]))),
                '接力': True}
        if step.get('readonly'):
            item['只读'] = True
        elif step.get('files'):
            here = added if step is steps[index] else ()
            files = build.claim_paths(project, list(dict.fromkeys([*step['files'], *here])))
            item.update(文件=files, 新建=build.resume_new_paths(project, files, step.get('new'), here))
        items.append(item)
    brief, _ = _source(chat, rid, run)
    text = (brief or items[0]['做什么']) + '\n先核对项目里已经合回的改动，再接着做未完成的部分。'
    if carried:
        text += '\n已验收的前置交付：' + json.dumps(carried, ensure_ascii=False)
    if said:
        text += '\n用户本次要求：' + said
    info = {'step': number, 'added': list(added), 'unverified': sorted(missing), 'run': rid}
    with chat.pinned(project):
        chat._offer_assignments(items, list(chat.members), text, user_id, team=True, resume=info)
