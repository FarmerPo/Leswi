"""Progress panel actions at the window boundary."""
import json

from . import attachments, progress, worklog
from .notes import hide_internals, strip_tool_calls, visible_part
from .secret_scrub import scrub


def updates(net, eid, after=0):
    """Read only indexed public steps on demand, separate from the two-second progress poll."""
    with net.lock:
        row = progress.get(net, eid)
        if not row:
            raise ValueError('找不到这次任务。')
        meta = json.loads(row['metadata'])
        steps = net.db.execute('''SELECT s.id,s.created,s.kind,s.public FROM json_each(?) AS refs
            JOIN work_steps s ON s.id=refs.value WHERE refs.value>=? ORDER BY s.id''',
            (json.dumps(meta.get('update_steps', [])), after)).fetchall()
    out = []
    for step in steps:
        item = {'id': step['id'], 'at': step['created']}
        if step['kind'] == '截图':
            out.append(dict(item, image=True))
            continue
        text = worklog.update_text(step['kind'], json.loads(step['public']))
        text = scrub(hide_internals(visible_part(text)))
        if text and (not out or out[-1].get('text') != text):
            out.append(dict(item, text=text))
    # Some shells send an unlabelled last message again as the final reply.
    if out and out[-1].get('text') == hide_internals(visible_part(meta.get('reply') or '')):
        out.pop()
    return [item for item in out if item['id'] > after]


def update_picture(net, eid, step):
    with net.lock:
        row = net.db.execute("""SELECT s.image FROM executions e, json_each(e.metadata,'$.update_steps') refs
            JOIN work_steps s ON s.id=refs.value
            WHERE e.id=? AND s.id=? AND s.kind='截图' AND s.image IS NOT NULL""", (eid, step)).fetchone()
    if not row:
        raise ValueError('这次任务没有这张截图。')
    raw = row['image']
    return raw, 'image/png' if attachments.image_kind(raw) == 'png' else 'image/jpeg'


def act(chat, action, body, window=None):
    if action == 'progress_user_review':
        return chat.answer_user_review(body.get('relay'), body.get('index'), body.get('accepted'))
    if action == 'progress_stop':
        return chat.stop_execution(body.get('execution'), undo=body.get('undo') is True)
    if action == 'progress':
        return chat.progress_state()
    if action == 'progress_queue_cancel':
        return chat.cancel_lane_waiting(body.get('member'), body.get('user_id'))
    if action == 'progress_call_cancel':
        return chat.cancel_handoff(body.get('id'), handled=body.get('handled') is True)
    if action == 'progress_call_take':
        return chat.prioritize_handoff(body.get('id'))
    if action == 'progress_handoff':
        return chat.assign_missing_handoff(body.get('execution'), body.get('member') or None)
    if action == 'progress_handoff_dismiss':
        return chat.dismiss_missing_handoff(body.get('execution'))
    if action == 'progress_resume':
        return chat.resume_execution(body.get('execution'))
    if action == 'progress_interject':
        ids = body.get('attachments', [])
        if (not isinstance(ids, list) or not all(isinstance(i, str) for i in ids)
                or len(set(ids)) != len(ids)):
            raise ValueError('附件已失效，请重新添加。')
        if any(window.upload_spaces.get(i, chat.space_id) != chat.space_id for i in ids):
            raise ValueError('附件属于另一个空间，请切回原空间发送。')
        if any(window.upload_drafts.get(i) != body.get('interjection_draft') for i in ids if i in window.uploads):
            raise ValueError('附件已失效，请重新添加。')
        uploads = {i: window.uploads.get(i) for i in ids}
        result = chat.interject(body.get('member'), body.get('execution'), body.get('text'), body.get('request_id'),
                                uploads=uploads)
        if result['status'] != '普通消息':
            window.release_uploads(ids)
        return result
    if action == 'progress_inbox':
        if body.get('save_only') is True:
            if not chat.save_received_interjection(body.get('id')):
                raise ValueError('保存失败，插话已送到，稍后可重试保存。')
            return {'ok': True}
        return chat.resolve_interjection(body.get('id'), delete=body.get('delete') is True)
    if action == 'progress_dismiss':  # 不用了: a stopped task the user will not resume moves to 历史, nothing else changes
        row = progress.get(chat.net, body.get('execution'))
        if not row or row['ended'] is None:
            raise ValueError('这项任务还在进行，不能收起。')
        progress.metadata(chat.net, row['id'], dismissed=True)
        return {'ok': True}
    raise ValueError('没有这个进行中面板操作。')


def timing(chat, item):
    item['timing'] = timing = (progress.reply_timing(chat.net, item['id'], show_handoff=not chat.in_life())
                               if item.get('member') and item.get('id') else None)
    if timing and (text := timing.pop('handoff_detail', '')):
        item['handoff_detail'] = strip_tool_calls(text).strip()
