"""Durable handoffs for the existing file-assignment scheduler.

The scheduler owns execution; this journal never replays an interrupted write.
Only explicit picture numbers are handed over, never the latest gallery item.
"""
import copy
import json
import pathlib
import re
import threading
import uuid

from .secret_scrub import scrub
from .tags import outside_code

MAX_STEPS = 32
RESULT = outside_code(r'<接力结果>\s*(.*?)\s*</接力结果>', re.S)
PLAN = outside_code(r'<接力单>\s*(.*?)\s*</接力单>', re.S)
DECISION = outside_code(r'<决定卡>\s*(.*?)\s*</决定卡>', re.S)
CHOICE = outside_code(r'<团队选择>\s*(.*?)\s*</团队选择>', re.S)
HOW = ('[接力交出] 完成后可另写 <接力结果>{"图片":["画廊7"],"文件":["相对路径"],'
       '"需拍板":false}</接力结果>。只填本次实际交出的内容；需用户决定时填 true，软件会停止接力并显示“交给用户等决定”。正文仅 @用户 时也会暂停，已有成员交接或有效审核结论时只作汇报。并行任务仍用 <分工>；逐棒交接用 <交给>{"成员":"成员标识","做什么":"交代"}</交给>，正文提到成员不派发。')
HOW += '如果确实需要额外修改未认领的文件，先停下，在 <接力结果> 里填 "扩展文件":["项目相对路径"]，只列需要增加的文件，等用户确认。'
HOW += '长活纸条不在本棒文件里时，把要补进「过程」的那一行填 "过程":"…"，软件带给验收人和下一棒。'
PROCESS_MAX = 500

def pictures(value):
    if not isinstance(value, list) or any(not isinstance(p, str) or not re.fullmatch(r'画廊[1-9]\d*', p) for p in value):
        raise ValueError('接力图片必须逐个填写明确的画廊编号。')
    return list(dict.fromkeys(value))


def take_result(text):
    found = RESULT.findall(text)
    if not found:
        return text, {}
    if len(found) != 1:
        raise ValueError('每棒只能交出一份接力结果。')
    value = json.loads(found[0])
    if not isinstance(value, dict) or not isinstance(value.get('需拍板', False), bool):
        raise ValueError('接力结果格式不正确。')
    images = pictures(value.get('图片', []))
    files = value.get('文件', [])
    if not isinstance(files, list) or any(not isinstance(p, str) for p in files):
        raise ValueError('交出文件必须是相对路径列表。')
    extra = value.get('扩展文件', [])
    if not isinstance(extra, list) or any(not isinstance(p, str) for p in extra):
        raise ValueError('扩展文件必须逐个填写项目内的相对路径。')
    process = value.get('过程', '')
    if not isinstance(process, str):
        raise ValueError('过程必须是一行文字。')
    result = {'图片': images, '文件': files, '需拍板': value.get('需拍板', False)}
    if extra:
        result['扩展文件'] = extra
    if process.strip():
        result['过程'] = scrub(' '.join(process.split()))[:PROCESS_MAX]
    return RESULT.sub('', text).strip(), result


def take_plan(text):
    found = PLAN.findall(text)
    if not found:
        return text, None
    if len(found) != 1:
        raise ValueError('一次只能安排一张接力单。')
    return PLAN.sub('', text).strip(), _plan_items(json.loads(found[0]))


def _plan_items(items):
    if not isinstance(items, list) or not 0 < len(items) <= MAX_STEPS:
        raise ValueError(f'接力单必须安排 1 至 {MAX_STEPS} 棒。')
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get('成员'), str) or not item.get('做什么'):
            raise ValueError('接力单每棒必须写明成员和要做什么。')
        item['接力'] = True
    return items


def take_decision(text):
    found = DECISION.findall(text)
    if len(found) != 1:
        raise ValueError('请提交一张决定卡。')
    try:
        card = json.loads(found[0])
    except ValueError:
        raise ValueError('决定卡格式不正确。') from None
    if (not isinstance(card, dict) or any(not isinstance(card.get(key), str)
            for key in ('定了什么', '还没定什么')) or not isinstance(card.get('谁去做'), list)):
        raise ValueError('决定卡需要写明定了什么、还没定什么、谁去做。')
    items = _plan_items(card['谁去做']) if card['谁去做'] else []
    steps = []
    for item in items:
        step = {'接力': True}
        for key in ('编号', '成员', '做什么', '验收人', '文件', '新建', '等谁', '图片', '只读'):
            if key not in item:
                continue
            value = item[key]
            if key in ('编号', '成员', '做什么', '验收人') and isinstance(value, str) and value.strip():
                step[key] = scrub(value.strip())
            elif key in ('文件', '新建', '等谁', '图片') and isinstance(value, list) and all(isinstance(v, str) for v in value):
                step[key] = [scrub(v) for v in value]
            elif key == '只读' and type(value) is bool:
                step[key] = value
            else:
                raise ValueError('决定卡里的任务格式不正确：' + key)
        steps.append(step)
    return DECISION.sub('', text).strip(), {
        'agreed': scrub(card['定了什么'].strip()), 'open': scrub(card['还没定什么'].strip()), 'steps': steps}


def decision_items(text):
    """Only a full hyphen list is rendered as a list; old cards keep their prose."""
    items = []
    for line in filter(None, (line.strip() for line in text.splitlines())):
        match = re.fullmatch(r'-[ \t]+(.+)', line)
        if not match:
            return []
        items.append(match[1])
    return items


def take_choice(text):
    found = CHOICE.findall(text)
    if not found:
        return text, None
    if len(found) != 1:
        raise ValueError('一次请给出一个需要用户确认的问题。')
    value = json.loads(found[0])
    question = value.get('问题') if isinstance(value, dict) else None
    options = value.get('选项') if isinstance(value, dict) else None
    if isinstance(value, dict) and value.get('项目') is True:
        return CHOICE.sub('', text).strip(), {'kind': 'project'}
    if not isinstance(question, str) or not question.strip() or not isinstance(options, list) or not 2 <= len(options) <= 6:
        raise ValueError('选择卡需要填写问题和两个至六个选项。')
    cleaned = []
    for option in options:
        label = option.get('标题') if isinstance(option, dict) else None
        detail = option.get('说明', '') if isinstance(option, dict) else None
        if not isinstance(label, str) or not label.strip() or not isinstance(detail, str):
            raise ValueError('每个选项需要填写标题，说明可以省略。')
        cleaned.append({'label': label.strip()[:60], 'detail': detail.strip()[:300]})
    if len({item['label'] for item in cleaned}) != len(cleaned):
        raise ValueError('选项标题不能重复。')
    return CHOICE.sub('', text).strip(), {'question': question.strip()[:400], 'options': cleaned}


class Relay:
    def __init__(self, path):
        self.path = pathlib.Path(path)
        self.lock = threading.RLock()
        self.state = json.loads(self.path.read_text(encoding='utf-8')) if self.path.exists() else {'runs': {}}
        changed = False
        for run in self.state['runs'].values():
            for step in run['steps']:
                if step['status'] in ('等待', '进行中'):
                    step['status'] = '待核实'
                    run['halted'] = True
                    changed = True
        if changed:
            self._save()
        self.recovered = changed

    def _save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix('.tmp')
        temp.write_text(json.dumps(self.state, ensure_ascii=False, indent=2), encoding='utf-8')
        temp.replace(self.path)

    def create(self, project, items, *, scoped_lane=None, lane=None, user_id=None, resume=None):
        if not 0 < len(items) <= MAX_STEPS:
            raise ValueError(f'每次接力必须安排 1 至 {MAX_STEPS} 棒。')
        with self.lock:
            restored = []
            ordinals = {}
            if resume:
                previous = self.state['runs'].get(resume['run'])
                if not previous or not previous['halted']:
                    raise ValueError('原接力单的状态已变，请查看当前任务。')
                ids = {s['id'] for s in items}
                restored = [s for s in previous['steps'] if s['id'] in ids]
                if len(restored) != len(items) or any(
                        s.get('resumed_to') or s['status'] not in ('失败', '停止', '待核实') for s in restored):
                    raise ValueError('这一棒已经恢复或完成，请查看后续任务。')
                ordinals = {s['id']: s.get('ordinal', i + 1) for i, s in enumerate(previous['steps']) if s['id'] in ids}
            readonly = all(step.get('readonly') for step in items)
            active = (r for r in self.state['runs'].values()
                      if any(s['status'] in ('等待', '进行中') for s in r['steps']))
            for run in active:
                if scoped_lane is not None and run.get('scoped_lane') not in (None, scoped_lane):
                    steps = run['steps']
                    if readonly or all(s.get('readonly') for s in steps) or all(
                            s.get('readonly') or s.get('files') for s in (*items, *steps)):
                        continue
                raise ValueError('已有接力未结束，请先完成或全停，再重新安排。')
            rid = uuid.uuid4().hex
            # a leg with a 验收人 counts as passed only when she says so; its dependants wait for that
            steps = [dict(copy.deepcopy(item), status='等待', delivered=[], attempted=[], output={},
                          **({'review': '待验收', 'rework': 0} if item.get('reviewer') else {})) for item in items]
            run = {'project': project, 'halted': False, 'failure_discussed': False, 'steps': steps}
            if scoped_lane is not None:
                run['scoped_lane'] = scoped_lane
            if lane is not None:
                run.update(lane=lane, user_id=user_id)
            if resume:
                run['resumed_from'] = resume['run']
                for step in steps:
                    step['ordinal'] = ordinals[step['id']]
                for step in restored:
                    step['resumed_to'] = rid
            self.state['runs'][rid] = run
            self._save()
            return rid

    def update(self, rid, index, **values):
        with self.lock:
            self.state['runs'][rid]['steps'][index].update(values)
            self._save()

    def step(self, rid, index):
        """(that leg, whether its run is halted), read under the lock; (None, True) when it is gone."""
        with self.lock:
            run = self.state['runs'].get(rid)
            if not run or not 0 <= index < len(run['steps']):
                return None, True
            return dict(run['steps'][index]), run['halted']

    def start(self, rid, index):
        with self.lock:
            run = self.state['runs'][rid]
            if run['halted'] or run['steps'][index]['status'] != '等待':
                return False
            run['steps'][index]['status'] = '进行中'
            self._save()
            return True

    def halt(self, rid, reason):
        with self.lock:
            run = self.state['runs'][rid]
            run['halted'], run['reason'] = True, reason
            for step in run['steps']:
                if step['status'] in ('等待', '进行中'):
                    step['status'] = '停止'
            self._save()

    def discuss_failure(self, rid):
        """Reserve at most one automatic discussion; it never authorizes another write."""
        with self.lock:
            run = self.state['runs'][rid]
            if not run['halted'] or run['failure_discussed']:
                return False
            run['failure_discussed'] = True
            self._save()
            return True

    def snapshot(self):
        with self.lock:
            return copy.deepcopy(self.state)
