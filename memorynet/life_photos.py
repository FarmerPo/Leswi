"""Private reference albums, delayed life photos and praise from the user."""
import datetime
import json
import threading

from . import chapters, life_experiences, modes, own, persona_biography, private_media, prompt_locale as en
from .accounting import Accounting
from .attachments import image_kind
from .secret_scrub import scrub


class LifeGone(RuntimeError):
    """The user removed the life area: a late write into it is dropped, the area is never made again for it."""

    def __init__(self):
        super().__init__('陪伴区已经删除了。')


class PhotosMixin:
    def _photo_folder(self, member):
        private = self.spaces.single_of(member) if self.spaces and member in self.companions else None
        return self._life_folder(private['id']) / 'reference-photos' if private else None

    def _photo_album(self, member):
        folder = self._photo_folder(member)
        files = sorted(
            (p for p in folder.iterdir() if p.is_file() and private_media.REFERENCE_PHOTO.fullmatch(p.name)),
            key=lambda p: int(p.stem)) if folder and folder.is_dir() else []
        marker = folder / 'original.txt' if files else None
        primary = marker.read_text(encoding='utf-8').strip() if marker and marker.is_file() else None
        return files, next((p for p in files if p.name == primary), files[0] if files else None)

    def _append_reference_photo(self, member, files, raw, *, generated=False):
        kind = image_kind(raw)
        # Zero identifies the automatic reference without changing the album or export formats.
        index = 0 if generated else int(files[-1].stem) + 1 if files else 1
        target = self._photo_folder(member) / f'{index}.{kind}'
        target.parent.mkdir(parents=True, exist_ok=True)
        private_media.write(target, raw)
        return target

    @staticmethod
    def _set_original_photo(chosen):
        marker = chosen.parent / 'original.txt'
        pending = marker.with_suffix('.tmp')
        pending.write_text(chosen.name, encoding='utf-8')
        pending.replace(marker)

    def _import_photo_reference(self, member, raw, *, deduplicate=False):
        with self.life_lock:
            files, primary = self._photo_album(member)
            if primary and private_media.read(primary) == raw:
                return
            if deduplicate and any(private_media.read(file) == raw for file in files):
                return
            # A previous confirmation may have saved the file before failing to update the marker.
            chosen = files[-1] if files and private_media.read(files[-1]) == raw else self._append_reference_photo(member, files, raw)
            if primary:
                self._set_original_photo(chosen)

    def photo_album(self, member, *, upload=None, original=None, read=None):
        if (not self.in_life() or self.space().get('life') != 'single'
                or self.space().get('members') != [member] or member not in self.companions):
            raise ValueError('请在这位成员的生活单聊里打开照片。')
        with self.life_lock:
            files, primary = self._photo_album(member)
            if upload is not None:
                target = self._append_reference_photo(member, files, upload)
                files.append(target)
                if primary and primary.stem == '0':
                    self._set_original_photo(target)
                    primary = target
                primary = primary or target
            if original is not None or read is not None:
                chosen = next((p for p in files if p.name == (original if read is None else read)), None)
                if chosen is None:
                    raise ValueError('找不到这张照片。')
                if read is not None:
                    return private_media.read(chosen), 'image/png' if chosen.suffix == '.png' else 'image/jpeg'
                self._set_original_photo(chosen)
                primary = chosen
            return {'photos': [p.name for p in files], 'original': primary.name if primary else ''}

    def _photo_setup(self, member, net):
        appearance = self.pulse.photo_appearance(member)
        if appearance and appearance['style']:
            return appearance
        persona = self.companions[member].persona
        store = own.store(self.root, True)
        with store.lock:
            profile = persona_biography.load(store.db, persona_biography.member_key(member, persona.folder))
        if not (profile and profile['entries']) and appearance is None:
            return {}  # Ordinary companions use photos in a realistic style.
        with self.pulse.photo_setup_lock:
            appearance = self.pulse.photo_appearance(member)
            if appearance and appearance['style']:
                return appearance
            if self.pulse.photo_setup_failure_day(member) == datetime.date.today().isoformat():
                return {}
            companion = self.companions[member]
            task = persona_biography.photo_prompt(persona.name, persona.core(), profile or {})
            reply = self._life_json(self._life_background(net, member, companion.base, task, self._cancel(member),
                                                          '识别角色画风', text_only=True))
            result = persona_biography.photo_appearance(reply.get('appearance') if isinstance(reply, dict) else None)
            if result:
                try:
                    return self.pulse.photo_appearance(member, result, only_if_unset=True)
                except OSError as exc:
                    self.log_error(member, '识别角色画风', 1, False, exc)
            try:
                self.pulse.photo_setup_failure_day(member, day=datetime.date.today().isoformat())
            except OSError as exc:
                self.log_error(member, '识别角色画风', 1, False, exc)
            appearance = self.pulse.photo_appearance(member)
            return appearance if appearance and appearance['style'] else {}

    def _photo_records(self, net, member, lane, original=None):
        where = ' AND id=?' if original is not None else ' ORDER BY id DESC LIMIT 24'
        with net.lock:
            rows = net.db.execute(
                "SELECT id,speaker,member,session,created FROM originals WHERE member=? AND lane=? AND speaker='ai' "
                "AND session IN ('selfie','photo')" + where,
                (member, lane, original) if original is not None else (member, lane)).fetchall()
        found = []
        for row in chapters.visible_rows(net, rows):
            oid = row['id']
            saved = net.care_original(oid)
            if not saved or not any(file['index'] == 1 and file['image'] for file in self.files_for(oid, net=net)):
                continue
            info = saved.get('photo_details') or {}
            if original is None and (info.get('来源') == '旧照' or '重发自' in info):
                continue
            date = datetime.datetime.fromisoformat(row['created']).astimezone().strftime('%Y-%m-%d %H:%M')
            found.append((oid, row['session'], date, info))
        return found

    def _photo_basis(self, net, member, lane, event):
        if event is None:
            return None
        with net.own.lock:
            row = net.own.db.execute(
                "SELECT * FROM life_experiences WHERE id=? AND member=? AND status='done' AND correction='' "
                "AND ((source='own' AND private=0) OR (source='user' AND space=?))",
                (event, member, net.own_space)).fetchone()
        if row and row['source'] == 'user':
            ref = row['ref']
            with net.lock:
                source = net.db.execute('SELECT id,speaker,member,session,lane FROM originals WHERE id=?', (ref,)).fetchone()
            private = self.spaces.get(net.own_space).get('life') == 'single'
            if not source or source['lane'] != lane or (row['private'] and not private) or not chapters.visible_rows(net, [source]):
                return None
        return life_experiences.describe(row) if row else None

    def _photo_prompt(self, member, ratio, net, *, lane='', english=False):
        album = self._photo_records(net, member, lane)
        archive = ''
        if album:
            archive = (('\n- [Existing photos in this chat] When asked for a specific older photo, identify it by the '
                        'date and description and resend it with <拍照片>{"来源":"旧照","编号":photo_ID}</拍照片>. '
                        'Ask if you cannot identify it.\n' if english else '\n- [本处已有照片] 用户明确要以前发过的某张、且能确认是哪张时，重发已有图片，填写'
                       ' <拍照片>{"来源":"旧照","编号":照片的数字编号}</拍照片>。只按这里的日期与描述匹配，别猜一张。\n')
                       + json.dumps([[oid, date, info.get('来源', '生活照片'),
                                      info.get('经历时间', ''), info.get('场景', '')[:160]]
                                     for oid, _, date, info in album], ensure_ascii=False))
        appearance = self._photo_setup(member, net) if self.pulse.allows('enabled') and self.drawers() else None
        if appearance is None or not (appearance.get('source_work') or any(p.stem != '0' for p in self._photo_album(member)[0])):
            return (('\n- Taking a new photo is unavailable. Reply in your own voice; avoid promising one later.' if english else
                     '\n- 目前无法拍照。按自己的语气回应，别答应稍后拍新的。') + archive)
        count = self.pulse.photos_today(member, datetime.date.today().isoformat())
        if english:
            habit = (f' Imported chat used photos about {ratio:.0%} of the time. Use this only as context for sharing.'
                     if ratio is not None else ' There is too little history to infer a habit. Share when it fits.')
            limit = (' Today you have sent ten photos. Before sharing another on your own, ask if they want to see it. '
                     'Skip the photo action for this reply.' if count >= 10 else f' You can send {10 - count} more directly today.')
            return ('\n- [Photos] You can share a selfie or everyday photo, or decline if that suits the situation. '
                    'Reply naturally, then append <拍照片>{"场景":"what to photograph","当时":"known place, clothes, '
                    'time and activity","取景":"camera position, pose and framing","应邀":false,"自拍":true}</拍照片>. '
                    'A new photo should match current and recent messages that fit the time and actual lived events. '
                    'Plans alone do not establish location or activity. Stay at the office after saying you are working '
                    'there, or at home if working remotely. Keep unclear details minimal or ask naturally. Avoid inventing '
                    'a transition. Album dates are send dates. Recreated memories have a separate event time. Do not use '
                    'old photos to infer the current setting. Vary pose and framing and use "沿用取景":true only if asked '
                    'for similar framing. Prefer an older photo for a memory. If there is no photo but a recorded '
                    'experience matches, add "来源":"往事重现" and its "编号" and say it is a recreation. For an explicitly '
                    'requested different scene add "来源":"指定场景". Use the time and place of that memory or scene. '
                    'Set 自拍 to false if you are absent. If someone else took it, name them in 场景. Set 应邀 to true '
                    'only if the user asked for a photo or consented to more in this round. Keep internal actions, '
                    'requests, and quotas out of the reply.' + limit + habit + archive)
        habit = (f'导入聊天里的发图比例约为 {ratio:.0%}，只作为你主动分享的参考。'
                 if ratio is not None else '发图习惯的样本不足，主动分享要有合适的情境。')
        limit = ('今天已发过十张。还想主动发时，先用自己的口吻问对方要不要看，这次不写拍照动作。'
                 if count >= 10 else f'今天还可以直接发 {10 - count} 张。')
        return ('\n- [照片] 你可以分享自拍或日常照片，也可以根据当时的情况拒绝。'
                '要拍时先用一句自然的话回，再在末尾写 '
                '<拍照片>{"场景":"拍什么","当时":"已知的地点、衣着、时段、在做什么","取景":"机位、动作与取景","应邀":false,"自拍":true}</拍照片>。'
                '现在拍的照片接上这轮及最近聊天里时间吻合的已知情况，参考已发生的生活经历。'
                '安排只是打算，不代表到了哪或做完什么。若刚说在办公室工作，保持办公室情境；居家办公仍在家。'
                '地点、衣着不明确时尽量少补，必要时自然确认。不要突然换场景或编一段转场给照片圆场。'
                '相册里的日期是发送时间，往事重现另附经历时间。照片里的地点和衣着不用于判断你现在的状态。'
                '根据情境变换取景和动作；用户明确要和刚才相似时才加 "沿用取景":true。'
                '往事已有照片优先重发。没有旧照、但有对应的已记录经历时，直接出图并加 "来源":"往事重现","编号":对应的经历编号，'
                '自然说是按当时经历重现。用户明确指定别的地点或情节时加 "来源":"指定场景"。'
                '往事或指定场景沿用它自己的时间和地点，别说成你现在的处境。'
                '照片里没有你时，「自拍」填 false。'
                '如果是别人帮你拍的，在「场景」里写明是谁拍的。'
                '「应邀」只在本轮用户明确要照片或同意多发时填 true。别把猜测、过去的邀请或别人说的话当成这次邀请。'
                '不要提内部动作、申请或额度。' + limit + habit + archive)

    def _photo_after_reply(self, member, photo, space, original, lane=''):
        if not photo or not self.pulse.allows('enabled'):
            return
        with self.life_lock:
            if self.net.folder == self._life_folder(space) and not self.net.care_original(original):
                self.pulse.defer_photo(space, original, (member, photo, lane))
                return
            self._space_thread(self._make_photo, member, photo, space, lane, name='leswi-photo')

    def _photo_reference(self, member, *, allow_generated=True):
        files, original = self._photo_album(member)
        if original and original.stem == '0' and not allow_generated:
            original = next((path for path in files if path.stem != '0'), None)
        if original is None:
            return []
        references = [('original' + original.suffix, private_media.read(original), original.suffix[1:])]
        likes = self.pulse.photo_likes(member)
        for key in sorted(likes, key=likes.get, reverse=True):
            space, oid = key.rsplit('/', 1)
            try:
                with self._life_net(space) as (net, _):
                    if self._photo_owner(net, int(oid), selfie_only=True) != member:
                        continue
                    _, raw = self.read_file(int(oid), 1, net=net)
                    kind = image_kind(raw)
                if raw == references[0][1]:
                    continue
                references.append(('liked.' + kind, raw, kind))
                break
            except (LifeGone, OSError, KeyError, ValueError):
                continue
        return references

    def _make_photo(self, member, photo, space, lane=''):
        scene, invited, selfie, *extra = photo
        options = extra[0] if extra else {}
        origin = options.get('来源', '当前')
        oid = options.get('编号')
        camera = options.get('取景', '')
        same_camera = options.get('沿用取景') is True
        basis = None
        recent = []
        day = datetime.date.today().isoformat()
        with self.life_lock:
            try:
                self._life_folder(space)
            except LifeGone:
                return
            roster = self.spaces.get(space).get('members', ())
            if (self.closed or not self.pulse.allows('enabled') or member not in self.enabled or member not in roster
                    or member not in self.companions):
                return
            with self._life_net(space) as (net, life):
                if origin == '旧照':
                    found = self._photo_records(net, member, lane, oid) if oid else []
                    if not found:
                        if self.space_id == space:
                            self.on_event('notice', {'text': '这张旧照片没找到。'})
                        return
                    try:
                        name, raw = self.read_file(oid, 1, net=net)
                    except (OSError, KeyError, ValueError):
                        if self.space_id == space:
                            self.on_event('notice', {'text': '这张旧照片没能打开。'})
                        return
                    source_id, session, _, info = found[0]
                    # Older resends stored only a link to the source photo.
                    while info.get('来源') == '旧照':
                        previous = info.get('编号')
                        if (type(previous) is not int or not 0 < previous < source_id
                                or not (source := self._photo_records(net, member, lane, previous))):
                            break
                        source_id, _, _, info = source[0]
                    caption = {'往事重现': '重发一张按当时经历重现的照片。',
                               '指定场景': '重发一张之前按你指定的场景画的照片。'}.get(info.get('来源'), '')
                    details = info | {'重发自': oid} if caption else {'来源': origin, '编号': oid}
                    (life or self)._life_record(net, member, caption, None, session, bool(life and life.viewed()),
                                               space, reason='photo', photo=(name, raw), lane=lane, photo_details=details)
                    return
                if origin == '往事重现':
                    basis = self._photo_basis(net, member, lane, oid)
                    if not basis:
                        if self.space_id == space:
                            self.on_event('notice', {'text': '没找到这段经历，没能重现照片。'})
                        return
                if selfie:
                    recent = [item for item in self._photo_records(net, member, lane) if item[1] == 'selfie'][:3]
                framing = False
                drawers = self.drawers()
                appearance = self.pulse.photo_appearance(member) or {}
                work = appearance.get('source_work')
                references = self._photo_reference(member, allow_generated=bool(work))
                if same_camera and recent:
                    try:
                        _, raw = self.read_file(recent[0][0], 1, net=net)
                        kind = image_kind(raw)
                        references.append(('framing.' + kind, raw, kind))
                        framing = True
                    except (OSError, KeyError, ValueError):
                        pass
            if not drawers or not (references or work) or not self.pulse.reserve_photo(member, day, invited):
                return
        drawer, drawn, sent = ('codex' if 'codex' in drawers else drawers[0]), [], False
        style = {'anime': '画成角色世界里的动画或漫画画面，按所属版本的二次元画风，人物和场景都不画成真人或真人扮演。',
                 'game_cg': '画成角色世界里的游戏 CG，沿用角色所属版本的游戏美术风格。',
                 'realistic': '画成一张自然的真人写实生活照片。'}[appearance.get('style') or 'realistic']
        identity = f'角色设定：{self.label(member)}，出自《{work}》。' if work else ''
        anchor = ('人物参考图仅用于保持脸、发型、外观和画风，别照搬衣着、光线、姿势、角度和构图。'
                  if references else '')
        if framing:
            anchor += 'framing 文件是用户特意要求沿用的拍法，只从那张参考机位和动作，仍采用本次情境。'
        if selfie and not same_camera:
            anchor += '用符合情境的动作和机位，避免重复近期照片的姿势、角度和构图。'
            if shots := [shot for _, _, _, info in recent if (shot := info.get('取景') or info.get('场景'))]:
                anchor += '\n近期照片的拍法（仅用来避免重复）：' + ' / '.join(shots)
        situation = ('\n往事重现，以经历为依据：' + json.dumps(basis, ensure_ascii=False) if basis else
                     '\n用户指定的画面，以本次要求为准。' if origin == '指定场景' else
                     '\n这是当时的画面，保持已知的地点、衣着、时段和活动，信息缺失时不要自行更换场景。'
                     + ('\n已知情况：' + options['当时'] if options.get('当时') else ''))
        brief = (style + identity + anchor + '图上不要加字。'
                 + ('她本人出现在画面里。默认是她自己举着手机拍的自拍，画面来自她自己手里那部手机的前置镜头。'
                    '自拍时可以露出她伸出去的手臂，画面里不能出现她手里的手机，也不能从第二个拍摄者的角度取景。'
                    '只有场景明确写了别人帮她拍，才用那个人的拍摄视角。'
                    if selfie else '只拍场景，角色本人不出现在画面里。')
                 + situation + '\n这次的场景：' + scene + ('\n建议取景：' + camera if camera else ''))
        try:
            if drawer.startswith('plugin:'):
                drawn = list(self.plugins.engines('draw')[drawer[7:]].draw(brief, references, 1, True, threading.Event()))
            else:
                instruction = en.LIFE_DRAW_NOTE if self.prompt_english() else modes.LIFE_DRAW_NOTE
                Accounting(self.net, drawer, 'draw').send(self.work_members[drawer], instruction + '\n\n' + brief,
                                                            images=references, drawn=drawn)
            if not drawn:
                raise ValueError('这次没有画出照片。')
            raw = drawn[0][1]
            kind = image_kind(raw)
            with self._life_net(space) as (net, life):
                if not self.pulse.allows('enabled') or member not in self.enabled or member not in self.spaces.get(space).get('members', ()):
                    return
                caption = {'往事重现': '按当时的经历重现了一张。', '指定场景': '按你说的场景画了一张。'}.get(origin, '')
                details = {'来源': origin, '场景': scrub(scene), '取景': scrub(camera)}
                if basis:
                    details.update(编号=oid, 经历时间=basis['时间'])
                (life or self)._life_record(net, member, caption, None, 'selfie' if selfie else 'photo',
                                           bool(life and life.viewed()), space, reason='photo',
                                           photo=(f'生活照片.{kind}', raw), lane=lane, photo_details=details)
                sent = True
                if (work and selfie and appearance == self.pulse.photo_appearance(member)
                        and self._photo_folder(member) and not self._photo_album(member)[0]):
                    self._set_original_photo(self._append_reference_photo(member, [], raw, generated=True))
        except LifeGone:
            return
        except Exception as exc:
            self.log_error(drawer, 'photo', 1, False, exc)
            if self.space_id == space:
                self.on_event('notice', {'text': '照片已发出，参考图没保存。' if sent else '照片没发出来，等会儿再试。'})
        finally:
            if not sent:
                self.pulse.release_photo(member, day)

    @staticmethod
    def _photo_owner(net, original, *, selfie_only=False):
        with net.lock:
            row = net.db.execute("SELECT member,session FROM originals WHERE id=? AND speaker='ai' "
                                 "AND session IN ('selfie','photo')", (original,)).fetchone()
        if row and selfie_only and row['session'] != 'selfie':
            return None
        return row['member'] if row else None

    def like_life_photo(self, original):
        if not self.in_life() or type(original) is not int or not 0 < original < 2 ** 63:
            raise ValueError('找不到这张生活照片。')
        space = self.space_id
        member = self._photo_owner(self.net, original)
        if member not in self.companions or member not in self.space().get('members', ()) or not self.files_for(original):
            raise ValueError('找不到这张生活照片。')
        if self.pulse.like_photo(member, space, original) and member in self.enabled:
            self._space_thread(self._photo_like_reply, member, original, space, space=space, name='leswi-photo-like')
        return {'liked': True}

    def _photo_like_reply(self, member, original, space):
        with self.draw_ready:
            self.draw_ready.wait_for(lambda: self.closed or not self.busy)
        if not self.closed:
            self.companion_say(member, '用户刚给你发的生活照片点了「这张好」。按自己的感受回应这次点赞。',
                               'photo_like', space_id=space, lane=chapters.lane_of(self.net, original))
