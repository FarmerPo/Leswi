"""Draw for a member without taking the Codex member's task slot."""

import concurrent.futures
from copy import copy
import threading

from . import layers, modes, prompt_locale as en, worklog
from .accounting import Accounting
from .attachments import image_kind
from .connectors import CLIConnector
from .secret_scrub import scrub


def available(chat, requester, drawers):
    return (not chat.in_life() and requester in chat.members
            and not getattr(chat.members[requester], 'can_draw', False)
            and 'codex' in drawers and isinstance(chat.members['codex'], CLIConnector))


def update(chat, req, status, **fields):
    with chat.busy_lock:
        req.update(status=status, **fields)
        if status not in ('queued', 'drawing', 'choose'):
            chat.skill_requests.pop(req['id'], None)
        chat.on_event('skill_update', {k: v for k, v in req.items() if k != 'project'})


def run(chat, req):
    """Use the one-shot drawing transport and a journal scoped to the original task."""
    cancel = threading.Event()
    job = {'id': req['id'], 'member': 'codex', 'stopped': False, 'cancel': cancel, 'background': True}
    with chat.draw_ready:
        if chat.call_stop.is_set():
            update(chat, req, 'cancelled')
            return {}
        chat.draw_queue.append(job)
    journal = None
    try:
        with chat.draw_ready:
            def ready():
                return cancel.is_set() or next(item for item in chat.draw_queue if item.get('background')) is job
            if not ready():
                update(chat, req, 'queued')
                chat.draw_ready.wait_for(ready)
            if cancel.is_set():
                update(chat, req, 'cancelled')
                return {}
            if req['status'] == 'queued':
                update(chat, req, 'drawing')
        engine = chat.members.get('codex')
        if not isinstance(engine, CLIConnector) or 'codex' not in chat.enabled or engine.billing != 'subscription':
            raise RuntimeError('后台生图需要 Codex 的 ChatGPT 订阅连接。')
        engine = copy(engine)
        engine.subscription_draw = True
        references = chat._skill_references(req)
        names = '、'.join(image.name for image in references)
        images = [(image.name, image.raw, image.kind) for image in references]
        journal = worklog.Journal(chat.net, req['member'], req.get('project'), chat.net.turn)
        journal.append('后台生图', {'请求': req['request'], '参考图': names, '张数': req['count'],
                                 '原消息': req['user_id'], '附栏': req['lane']})

        english = chat.prompt_english()

        def draw(index):
            drawn = []
            description = req['request']
            if names:
                description += ('\n[Attached images: ' if english else '\n[附图：') + names + ']'
            if req['count'] > 1:
                description += (f'\nThis is variation {index + 1} of {req["count"]}. Generate only one image.'
                                if english else f'\n这是第 {index + 1}/{req["count"]} 张候选图，本次只生成一张。')
            prompt = layers.Layered(en.DRAW_NOTE if english else modes.DRAW_NOTE, user=description, english=english)
            Accounting(chat.net, 'codex', 'draw').send(engine, prompt, cancel, images=images, drawn=drawn)
            return drawn[:1]

        outcomes, errors = [], []
        with concurrent.futures.ThreadPoolExecutor(max_workers=req['count']) as pool:
            for future in [pool.submit(draw, i) for i in range(req['count'])]:
                try:
                    outcomes.extend(future.result())
                except Exception as exc:
                    errors.append(exc)
        with chat.busy_lock:
            if cancel.is_set():
                update(chat, req, 'cancelled')
                return {}
        if not outcomes:
            raise errors[0] if errors else RuntimeError('生图工具没有返回图片。')
        lane = req['lane']
        count = len(outcomes)
        text = f'后台生图完成，已生成 {count} 张。'
        if count < req['count']:
            text += f'另有 {req["count"] - count} 张未生成。'
        text += '请先选一张样图。' if req['choose'] else ''
        task = chat.gallery.start_task(req['request'], req['user_id'], req['request'])
        reply = chat.net.record('ai', text, member='codex', session='draw', lane=lane)
        items = chat.gallery.add(task, reply, [(name, raw) for name, raw, _ in outcomes], text)
        journal.append('后台生图结果', {'画廊': [item['id'] for item in items], '未生成': req['count'] - count})
        journal.finish(text)
        journal = None
        chat.on_event('reply', {'id': reply, 'member': 'codex', 'text': text, 'gallery': items, 'lane': lane,
                               'standalone': True, 'background_draw': True})
        req.update(reply=reply, results=[item['id'] for item in items])
        if not req['choose']:
            deliver(chat, req, req['results'])
        update(chat, req, 'choose' if req['choose'] else 'done')
        return {'codex': {'id': reply, 'text': text, 'gallery': items}}
    except Exception as exc:
        reason = scrub(str(exc))[:300]
        if journal:
            journal.finish('', exc)
            journal = None
        update(chat, req, 'cancelled' if cancel.is_set() else 'failed', reason=reason)
        return {}
    finally:
        if journal and cancel.is_set():
            journal.finish('', RuntimeError('后台生图已停止。'))
        with chat.draw_ready:
            chat.draw_queue.remove(job)
            chat.draw_ready.notify_all()


def deliver(chat, req, ids):
    member, lane = req['member'], req['lane']
    project = req.get('project')
    if (member not in chat.members or member not in chat.enabled or chat.call_stop.is_set()
            or project and not chat.registered(project)):
        raise RuntimeError('原图已保存，原任务暂时无法继续。')
    images = []
    for ident in ids:
        raw, _ = chat.gallery.picture(ident)
        images.append((chat.gallery.item(ident)['name'], raw, image_kind(raw)))
    refs = '、'.join(f'画廊{ident}' for ident in ids)
    line = '用户已选中' if req['choose'] else '你申请的后台生图已完成，原图为'
    with chat.busy_lock:
        chat.lane_waiting(member).append({'user_id': req['reply'], 'text': '请继续原任务。', 'lane': lane,
            'images': images, 'shared': 0, 'project': project, 'has_files': True,
            'progress_parent': req.get('origin'),
            'attached': f'[软件交回的画图结果]\n{line} {refs}。原图已附上。此次画图要求：{req["request"]}',
            'project_action': 'at_tool' if chat._supports_project_routing(member) else None})
        chat._deliver_lane_waiting(member)
