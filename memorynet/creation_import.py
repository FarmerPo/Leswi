"""Validated edits to the creation assistant's draft, before any import is committed."""
from .secret_scrub import scrub


def _text(value, limit=500):
    return scrub(value.strip()[:limit]) if isinstance(value, str) else ''


def settings(value, ids):
    if not isinstance(value, dict):
        return {}
    result = {}
    if isinstance(picks := value.get('analysis'), list):
        result['analysis'] = list(dict.fromkeys(key for key in picks[:30] if isinstance(key, str) and key in ids))
    if isinstance(resume := value.get('resume'), dict):
        result['resume'] = {key: _text(resume.get(key)) for key in ('from', 'history', 'setting') if key in resume}
    if isinstance(rules := value.get('outreach'), dict):
        result['outreach'] = {key: _text(rules.get(key)) for key in ('allow', 'exclude') if key in rules}
    return result


def view_from_body(stage, body, members):
    picks, owners, card = body.get('selection'), body.get('owners'), body.get('card')
    roles = body.get('roles', {})
    intent, description = body.get('message'), body.get('description', '')
    if (not all(isinstance(value, dict) for value in (picks, owners, roles))
            or not isinstance(intent, str) or not isinstance(description, str)):
        raise ValueError('这次选择未能保存，请重试。')
    latest_card = stage.get('draft_card')
    if 'draft_card' in body and body['draft_card'] != latest_card and latest_card in stage['cards']:
        card = latest_card
    catalog = {row['id'] for row in (stage.get('direct_catalog') or {}).get('chats', ())}
    found = stage['found']
    view = {'selection': {key: picks[key] for key in found if type(picks.get(key)) is bool},
            'owners': {key: owners[key] for key in found if isinstance(owners.get(key), str) and owners[key] in members},
            'card': card if isinstance(card, str) and card in stage['cards'] else '',
            'message': scrub(intent[:2000]), 'description': scrub(description[:2000]),
            'draft_profile': body.get('draft_profile') is True}
    if isinstance(query := body.get('direct_query'), str):
        view['direct_query'] = scrub(query[:80])
    if isinstance(direct := body.get('direct_picks'), list):
        view['direct_picks'] = [key for key in direct if isinstance(key, str) and key in catalog][:30]
    if stage.get('creation') and stage['kind'] == 'card' and body.get('route') in ('records', 'virtual'):
        view['route'] = body['route']
    if stage.get('wizard') and body.get('wizard_way') in ('', 'chats', 'persona', 'setting', 'upload'):
        view['wizard_way'] = body['wizard_way']
    if stage.get('wizard') and stage['kind'] == 'card':
        view['more'] = _text(body.get('more'), 2000)
        review = stage.get('wizard_review') or {}
        if review and body.get('review_id') == review['id'] and isinstance(edits := body.get('checks'), list):
            view.update(review_id=review['id'], checks=[_text(line, 500) for line in edits[:len(review['checks'])]])
        view['world_accepted'] = body.get('world_accepted') is True
        view['look_name'] = _text(body.get('look_name'), 60)
    if roles:
        view['roles'] = {key: {field: scrub(role[field][:160]) for field in ('speaker', 'user')
                               if isinstance(role.get(field), str)}
                         for key, role in roles.items() if key in found and isinstance(role, dict)}
    if stage.get('creation'):
        if body.get('fill_seq', 0) == stage.get('fill_seq', 0):
            view['creation_settings'] = settings(body.get('creation_settings'), found)
        else:
            previous = stage.get('view') or {}
            for key in ('selection', 'owners', 'roles', 'creation_settings'):
                view[key] = previous.get(key, {})
    return view


def _paths(stage):
    for key in stage['found']:
        yield 'selection', key
        yield 'owners', key
        for role in ('speaker', 'user'):
            yield 'roles', key, role
    yield 'creation_settings', 'analysis'
    for field, keys in (('resume', ('from', 'history', 'setting')), ('outreach', ('allow', 'exclude'))):
        for key in keys:
            yield 'creation_settings', field, key


def replace_sources(stage):
    for field in ('fill_undo', 'fill_fields', 'fill_question'):
        stage.pop(field, None)
    if view := stage.get('view'):
        stage['view'] = dict(view, selection={}, owners={}, roles={}, direct_picks=[])
    if stage.get('creation'):
        if view:
            stage['view']['creation_settings'] = {k: v for k, v in view.get('creation_settings', {}).items() if k != 'analysis'}
        allowed = {key for key in manual_fields(stage, {}) if key.startswith('creation_settings/') and key != 'creation_settings/analysis'}
        stage['manual_fields'] = sorted(allowed)


def manual_fields(stage, body):
    allowed = {'/'.join(path) for path in _paths(stage)}
    previous = set(stage.get('manual_fields', ())) & allowed
    incoming = body.get('manual_fields')
    if stage.get('creation') and isinstance(incoming, list):
        previous.update(key for key in incoming[:160] if isinstance(key, str) and key in allowed)
    return sorted(previous)


def _at(view, path):
    for field in path:
        if field not in view:
            return None
        view = view[field]
    return view


def _set(view, path, value):
    for field in path[:-1]:
        view = view.setdefault(field, {})
    if value is None:
        view.pop(path[-1], None)
    else:
        view[path[-1]] = value


def apply(stage, data, ids, members):
    view = stage.setdefault('view', {})
    for field, default in (('selection', {}), ('owners', {}), ('message', ''), ('card', '')):
        view.setdefault(field, default)
    suggestion = data.get('fill')
    suggestion = suggestion if isinstance(suggestion, dict) else {}
    found = stage['found']
    proposed = {'creation_settings': settings(suggestion, found), 'roles': {}, 'owners': {}}
    picks = suggestion.get('selection', ids if ids else None)
    valid_picks = isinstance(picks, list) and len(picks) <= 30 and all(isinstance(key, str) and key in found for key in picks)
    if valid_picks:
        locked = stage.get('manual_fields', ())
        retained = [key for key in found if view['selection'].get(key) and f'selection/{key}' in locked]
        stage['suggested'] = list(dict.fromkeys([*retained, *picks]))[:30]
    visible = list(dict.fromkeys([*stage['suggested'], *found]))[:30]
    analysis = suggestion.get('analysis')
    if not isinstance(analysis, list) or len(analysis) > 30 or any(not isinstance(key, str) or key not in visible for key in analysis):
        proposed['creation_settings'].pop('analysis', None)
    if valid_picks:
        default = stage.get('direct_preview') or not stage.get('from_find') and stage['kind'] != 'card' and len(visible) == 1
        proposed['selection'] = {key: key in picks for key in dict.fromkeys([*visible, *view['selection']])
                                 if key in picks or view['selection'].get(key, default)}
    for key in visible:
        names = {row['speaker'] for row in found[key]['messages']}
        offered = suggestion.get('roles')
        if isinstance(offered, dict) and isinstance(role := offered.get(key), dict):
            current = view.get('roles', {}).get(key, {})
            locked = stage.get('manual_fields', ())
            possible = {field: role[field] for field in ('speaker', 'user') if isinstance(role.get(field), str)
                        and role[field] in names and f'roles/{key}/{field}' not in locked}
            combined = current | possible
            if not combined.get('speaker') or combined.get('speaker') != combined.get('user'):
                proposed['roles'][key] = possible
        offered = suggestion.get('owners')
        if (not found[key]['owner'] and isinstance(offered, dict) and isinstance(owner := offered.get(key), str)
                and owner in members):
            proposed['owners'][key] = owner
    before = {}
    for path in _paths(stage):
        key = '/'.join(path)
        if key not in stage.get('manual_fields', ()) and (value := _at(proposed, path)) is not None:
            previous = _at(view, path)
            if value != previous:
                before[key] = previous
                _set(view, path, value)
    if before:
        stage.update(fill_seq=stage.get('fill_seq', 0) + 1, fill_fields=list(before), fill_undo=before)
    offer_question(stage, data.get('question'))


def offer_question(stage, question):
    if isinstance(question, dict) and stage.get('fill_questions', 0) < 3:
        text = _text(question.get('text'), 180)
        answers = question.get('answers')
        if text and isinstance(answers, list):
            stage['fill_question'] = {'text': text,
                                      'answers': list(dict.fromkeys(a for item in answers[:4] if (a := _text(item, 100))))}
            stage['fill_questions'] = stage.get('fill_questions', 0) + 1
            return True
    return False


def undo(stage):
    before = stage.pop('fill_undo', {})
    keys = {key for key in before if key not in stage.get('manual_fields', ())}
    for key in keys:
        _set(stage['view'], key.split('/'), before[key])
    stage.update(fill_seq=stage.get('fill_seq', 0) + 1, fill_fields=[])


def confirmed(stage, found):
    saved = settings((stage.get('view') or {}).get('creation_settings'), found)
    saved['analysis'] = [{'id': key, 'title': found[key]['title']} for key in saved.get('analysis', found)]
    return saved
