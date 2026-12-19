"""MemoryNet group chat window (phase 3, chat only). Run: python -m memorynet.app"""
import pathlib
import queue
import threading
import tkinter as tk
from tkinter import messagebox, ttk
from tkinter.scrolledtext import ScrolledText

from . import attachments, markdown_view, modes, winio
from .groupchat import GroupChat

COLORS = {'codex': '#0b7a43', 'claude': '#b4531a', 'gpt': '#1d5fbf'}
FONT = ('Microsoft YaHei UI', 10)
MAX_SHOWN = 150  # messages kept in the main window; older ones are in the side history
TITLE = 'Leswi（新架构）'  # the copy, told apart from the daily Leswi; product name (user, 2026-10-27); MemoryNet is only the code name
# User decision: ordinary users see a group of AIs that simply remember. How memory is lit, fetched and
# organised is shown only in developer mode (settings), for debugging.


def local_time(stamp):
    """Originals are stamped in UTC; show the user's own clock."""
    import datetime
    try:
        return datetime.datetime.fromisoformat(stamp).astimezone().strftime('%Y-%m-%d %H:%M')
    except (TypeError, ValueError):
        return str(stamp)[:16]


class App:
    def __init__(self, root, chat=None):
        self.root = root
        self.events = queue.Queue()
        self.discussion_cards = {}
        self.chat = chat or GroupChat(on_event=lambda kind, data: self.events.put((kind, data)))
        if chat:
            chat.on_event = lambda kind, data: self.events.put((kind, data))
        self.rounds = 0  # messages still being answered; several can run at once
        root.title(TITLE)
        root.geometry('1180x780')
        root.minsize(900, 560)

        top = ttk.Frame(root, padding=(10, 8))
        top.pack(fill='x')
        self.member_vars, self.member_status, self.login_status = {}, {}, {}
        extra = iter(['#7b3fa0', '#a0522d', '#2f6f8f', '#8a6d00', '#5a5a5a'])
        for m in self.chat.members:  # members added later (API) get their own colour
            if m not in COLORS:
                COLORS[m] = next(extra, '#5a5a5a')
        for m in self.chat.members:
            box = ttk.Frame(top)
            box.pack(side='left', padx=(0, 18))
            var = tk.BooleanVar(value=True)
            self.member_vars[m] = var
            ttk.Checkbutton(box, text=self.chat.label(m), variable=var, command=self.sync_members).pack(side='left')
            self.member_status[m] = ttk.Label(box, text='检查中…', foreground='#888888')
            self.member_status[m].pack(side='left', padx=4)
            ttk.Button(box, text='登录', width=5, command=lambda m=m: self.login(m)).pack(side='left')
            ttk.Button(box, text='停', width=3, command=lambda m=m: self.chat.stop_round(m)).pack(side='left', padx=(2, 0))
        ttk.Button(top, text='全部停止', command=self.chat.stop_round).pack(side='right')
        # Default way of answering when a message does not say; @ is how to talk to one member (user decision 2026-11-19).
        self.mode_names = {label: m for m, label in modes.MODES.items()}
        self.mode_var = tk.StringVar(value=next(k for k, v in self.mode_names.items() if v == self.chat.mode()))
        mode_box = ttk.Combobox(top, textvariable=self.mode_var, state='readonly', width=7, values=list(self.mode_names))
        mode_box.pack(side='right', padx=(0, 10))
        mode_box.bind('<<ComboboxSelected>>', self.select_mode)
        ttk.Label(top, text='回答方式：').pack(side='right')
        self.rollback_btn = ttk.Button(top, text='退回上次改动', command=self.rollback, state='disabled')
        self.rollback_btn.pack(side='right', padx=8)

        project_row = ttk.Frame(root, padding=(10, 0))
        project_row.pack(fill='x')
        if self.chat.spaces:  # memory spaces: each with its own memory and chat history
            ttk.Label(project_row, text='空间：').pack(side='left')
            self.space_var = tk.StringVar()
            self.space_box = ttk.Combobox(project_row, textvariable=self.space_var, state='readonly', width=16)
            self.space_box.pack(side='left')
            self.space_box.bind('<<ComboboxSelected>>', self.on_space_selected)
            ttk.Button(project_row, text='新建空间…', command=self.new_space).pack(side='left', padx=(6, 0))
            ttk.Button(project_row, text='改名…', command=self.rename_space).pack(side='left', padx=(4, 18))
            self.refresh_spaces()
        self.project_label = ttk.Label(project_row, foreground='#666666')
        self.project_label.pack(side='left')
        ttk.Button(project_row, text='选择项目…', command=self.choose_project).pack(side='left', padx=8)
        ttk.Button(project_row, text='解除绑定', command=lambda: self.set_project('')).pack(side='left')
        self.show_project()
        last = self.chat.last_build()
        if last and last['git'] and last['after'] and not last['rolled_back'] and not self.chat.mixed_with(last):
            self.rollback_btn.configure(state='normal')
        ttk.Button(top, text='设置', command=self.open_settings).pack(side='right')
        ttk.Button(top, text='历史', command=self.toggle_history).pack(side='right', padx=(0, 8))

        self.body = body = ttk.PanedWindow(root, orient='horizontal')
        body.pack(fill='both', expand=True, padx=10)
        left = ttk.Frame(body)
        self.right = right = ttk.Frame(body, padding=(8, 0, 0, 0))
        body.add(left, weight=3)

        self.log = ScrolledText(left, wrap='word', font=FONT, state='disabled', padx=10, pady=8, relief='flat', background='#fbfbfb')
        self.log.pack(fill='both', expand=True)
        self.log.tag_configure('user', foreground='#222222', font=FONT + ('bold',))
        self.log.tag_configure('system', foreground='#888888')
        self.log.tag_configure('error', foreground='#c0392b')
        for m, c in COLORS.items():
            self.log.tag_configure(m, foreground=c, font=FONT + ('bold',))
        markdown_view.setup(self.log, FONT)
        self.marks, self.next_mark = [], 0
        self.build_history_pane(body)

        ttk.Label(right, text='本轮翻开的章节', font=FONT + ('bold',)).pack(anchor='w')
        self.memory = ScrolledText(right, wrap='word', font=('Microsoft YaHei UI', 9), state='disabled', height=20, relief='flat', background='#f6f6f6')
        self.memory.pack(fill='both', expand=True, pady=(4, 8))
        self.care_label = ttk.Label(right, text='管家：启动中', foreground='#666666', wraplength=260, justify='left')
        self.care_label.pack(anchor='w')
        ttk.Label(right, text='容器：' + str(self.chat.net.folder), foreground='#999999', wraplength=260, justify='left').pack(anchor='w', pady=(6, 0))

        self.pending = []  # attachments waiting for the next message
        self.strip = ttk.Frame(root, padding=(10, 6, 10, 0))
        self.strip.pack(fill='x')
        self.discussion_btn = ttk.Button(root, command=lambda: self.pick_discussion(edit=True))
        bottom = ttk.Frame(root, padding=10)
        bottom.pack(fill='x')
        self.input = tk.Text(bottom, height=4, wrap='word', font=FONT)
        self.input.pack(side='left', fill='x', expand=True)
        self.input.bind('<Return>', self.on_enter)
        self.input.bind('<<Paste>>', self.paste)
        self.show_discussion()
        side = ttk.Frame(bottom)
        side.pack(side='right', padx=(8, 0), fill='y')
        self.send_btn = ttk.Button(side, text='发送', command=self.send)
        self.send_btn.pack(fill='both', expand=True)
        ttk.Button(side, text='附件…', command=self.choose_files).pack(fill='x', pady=(4, 0))
        self.dropper = winio.enable_drop(root, lambda paths: root.after(0, self.add_paths, paths))
        ttk.Label(root, text='Enter 发送，Shift+Enter 换行。文件和图片可以拖进窗口、粘贴或点"附件"。点名某个成员时只有它回答。绑定项目后，说"开始制作 / 动手 / 帮我改"等，AI 会直接修改项目；只是讨论时不会改。',
                  foreground='#999999').pack(anchor='w', padx=10, pady=(0, 6))

        self.dev = False
        self.apply_mode()
        self.chat.start()
        self.load_history()
        threading.Thread(target=self.check_members, daemon=True).start()
        root.protocol('WM_DELETE_WINDOW', self.close)
        root.after(800, self.mark_healthy)
        root.after(100, self.poll)
        root.after(1000, self.refresh_care)

    def mark_healthy(self):
        """Tell the launcher the window really opened, so a new version can become current."""
        import os
        flag = os.environ.get('MEMORYNET_HEALTH')
        if flag:
            try:
                with open(flag, 'w', encoding='utf-8') as f:
                    f.write('ok')
            except OSError:
                pass

    # ----- display ---------------------------------------------------------------------------
    def apply_mode(self):
        """Show or hide everything that reveals how memory works."""
        dev = self.chat.developer_mode()
        if dev and not self.dev:
            self.body.add(self.right, weight=1)
        elif not dev and self.dev:
            self.body.forget(self.right)
        self.dev = dev
        space = self.chat.space()['name'] if self.chat.spaces and len(self.chat.spaces.all()) > 1 else ''
        self.root.title(TITLE + (' · ' + space if space else '') + (' · 开发者模式' if dev else ''))

    def write(self, who, text, tag, decision=None, original=None):
        self.log.configure(state='normal')
        # One mark per message, so the window can drop the oldest ones and stay fast all day.
        mark = f'msg{self.next_mark}'
        self.next_mark += 1
        self.log.mark_set(mark, 'end-1c')
        self.log.mark_gravity(mark, 'left')
        self.marks.append(mark)
        if len(self.marks) > MAX_SHOWN:
            self.log.delete('1.0', self.marks[-MAX_SHOWN])
            for old in self.marks[:-MAX_SHOWN]:
                self.log.mark_unset(old)
            del self.marks[:-MAX_SHOWN]
            self.log.insert('1.0', '（更早的消息可以点右上角“历史”查看）\n\n', ('system', 'trim_hint'))
        if who:
            self.log.insert('end', who + '\n', tag)
        if decision is not None:
            self.log.window_create('end', window=self.decision_card(text, decision, original))
            self.log.insert('end', '\n\n')
        elif tag in COLORS:  # AI replies come as Markdown: show the formatting, not the symbols
            markdown_view.show(self.log, text.strip())
            self.log.insert('end', '\n')
        else:
            self.log.insert('end', text.strip() + '\n\n', 'system' if tag in ('system',) else ('error' if tag == 'error' else ''))
        self.log.see('end')
        self.log.configure(state='disabled')

    def clear_log(self):
        self.log.configure(state='normal')
        self.log.delete('1.0', 'end')
        self.log.configure(state='disabled')
        for mark in self.marks:
            self.log.mark_unset(mark)
        self.marks = []

    # ----- side history ------------------------------------------------------------------------
    def build_history_pane(self, body):
        self.hist = frame = ttk.Frame(body, padding=(8, 0, 0, 0))
        self.hist_shown = False
        bar = ttk.Frame(frame)
        bar.pack(fill='x')
        self.hist_view = tk.StringVar(value='全部消息')
        self.hist_box = box = ttk.Combobox(bar, textvariable=self.hist_view, state='readonly', width=14)
        self.sync_hist_views()
        box.pack(side='left')
        box.bind('<<ComboboxSelected>>', lambda _e: self.reload_history())
        ttk.Button(bar, text='刷新', command=self.reload_history).pack(side='left', padx=6)
        ttk.Button(bar, text='×', width=3, command=self.toggle_history).pack(side='right')
        self.hist_text = ScrolledText(frame, wrap='word', font=('Microsoft YaHei UI', 9), state='disabled', relief='flat',
                                      background='#f7f7f7', padx=8, pady=6, width=46)
        self.hist_text.pack(fill='both', expand=True, pady=(4, 4))
        self.hist_text.tag_configure('who', font=('Microsoft YaHei UI', 9, 'bold'))
        self.hist_text.tag_configure('when', foreground='#999999')
        markdown_view.setup(self.hist_text, ('Microsoft YaHei UI', 9))
        self.more_btn = ttk.Button(frame, text='加载更早的', command=self.more_history)
        self.more_btn.pack(fill='x')
        self.hist_items = []

    def toggle_history(self):
        if self.hist_shown:
            self.body.forget(self.hist)
        else:
            self.body.add(self.hist, weight=2)
            self.reload_history()
        self.hist_shown = not self.hist_shown

    def sync_hist_views(self):
        """Who spoke can grow while the window is open (review 2026-12-10): read again on opening and on 刷新."""
        self.hist_views = {'全部消息': 'all', **{self.chat.label(m) + ' 说的': m for m in self.chat.spoken_members()}, '决定卡': 'joint'}
        self.hist_box.configure(values=list(self.hist_views))
        if self.hist_view.get() not in self.hist_views:
            self.hist_view.set('全部消息')

    def reload_history(self):
        self.sync_hist_views()
        self.hist_items = []
        self.more_history()

    def more_history(self):
        view = self.hist_views.get(self.hist_view.get(), 'all')
        before = self.hist_items[0]['id'] if self.hist_items else None
        page = self.chat.history_page(view, before=before, limit=50)
        first_old = self.hist_items[0]['id'] if self.hist_items else None
        self.hist_items = list(reversed(page)) + self.hist_items
        self.more_btn.configure(state='normal' if len(page) == 50 else 'disabled',
                                text='加载更早的' if len(page) == 50 else '没有更早的了')
        t = self.hist_text
        t.configure(state='normal')
        t.delete('1.0', 'end')
        for item in self.hist_items:
            if item['id'] == first_old:
                t.mark_set('hist_keep', 'end-1c')
                t.mark_gravity('hist_keep', 'left')
            who = '你' if item['member'] is None else self.chat.label(item['member'])
            who += {'joint': '（合作结论）', 'catchup': '（忙完补看）'}.get(item['session'], '')
            t.insert('end', who, ('who',))
            t.insert('end', '  ' + local_time(item['created']) + '\n', ('when',))
            if item['member'] is None:
                t.insert('end', item['text'].strip() + '\n')
            else:
                markdown_view.show(t, item['text'].strip())
            t.insert('end', '\n')
        if not self.hist_items:
            t.insert('end', '这里还没有消息。')
        t.see('hist_keep' if first_old else 'end')
        t.configure(state='disabled')

    def load_history(self):
        shown = self.chat.history_page(limit=30)
        for item in reversed(shown):
            member = item['member']
            self.write('你' if member is None else self.chat.label(member), item['text'], member or 'user',
                       item.get('decision'), item['id'])
        if not shown:
            self.write('', '你们聊过的内容会保存在这台电脑上，下次打开还在。', 'system')
            return
        if not self.dev:
            return  # ordinary users simply continue; the memory state is not shown
        r = self.chat.resume()
        import datetime
        try:
            when = datetime.datetime.fromisoformat(r['last']).astimezone().strftime('%Y-%m-%d %H:%M')
        except (TypeError, ValueError):
            when = '未知'
        scene = {'coding': '写代码', 'chat': '闲聊'}.get(r['scene'], r['scene'] or '未判断')
        parts = [f'从上次的记忆点继续（上次聊天：{when}，场景：{scene}）']
        parts.append('正在点亮：' + ('；'.join(f'#N{n} {t}' for n, t in r['lit']) if r['lit'] else '无'))
        if r['tasks']:
            parts.append('未完成的事：' + '；'.join(f'#N{n} {t}' for n, t in r['tasks']))
        self.write('', '\n'.join(parts), 'system')

    def show_memory(self, data):
        self.memory.configure(state='normal')
        self.memory.delete('1.0', 'end')
        head = f"语义预点亮：{'赶上了' if data['caught_up'] else '没赶上，本轮用关键词'}（等待 {data['waited_ms']} 毫秒）\n\n"
        if trace := data.get('trace'):
            found = '\n'.join(f'{self.chat.label(member)} · {refs}' for member, refs in trace['members'].items())
            head += f'本轮检索 #{trace["round"] or "—"}\n{found}\n\n'
        first = next(iter(data['contexts'].values()), '')
        self.memory.insert('end', head + '\n'.join(first.splitlines()[1:]) or head + '（没有点亮的记忆）')
        self.memory.configure(state='disabled')

    def poll(self):
        try:
            while True:
                kind, data = self.events.get_nowait()
                if kind == 'user':
                    self.write('你', data['text'] + ('\n（附件：' + '、'.join(data['files']) + '）' if data.get('files') else ''), 'user')
                    if data.get('way') == 'discussion_interjection':
                        self.write('', data['route'], 'system')
                elif kind == 'memory':
                    self.show_memory(data)
                elif kind == 'memory_delivery' and self.dev:
                    round_name = '家园' if data['home'] else f'本轮 #{data["round"]}' if data['round'] else '本次'
                    status = '已递给' if data['confirmed'] else '未确认送达'
                    heading = f'{round_name} · {status} {self.chat.label(data["member"])}'
                    lines = [heading, f'检索 · {data["found"]}' if data['found'] else '', data['summary']]
                    self.memory.configure(state='normal')
                    self.memory.insert('end', '\n\n' + '\n'.join(line for line in lines if line))
                    self.memory.configure(state='disabled')
                elif kind == 'thinking':
                    state = '汇总中…' if data.get('summarising') else '回答中…'
                    self.member_status[data['member']].configure(text=state, foreground='#b58900')
                elif kind == 'discussion':
                    self.mode_var.set(modes.MODES[self.chat.mode('')])
                    self.show_discussion()
                elif kind == 'call_held' and data.get('discussion_since'):
                    self.discussion_card(data)
                elif kind == 'call_resumed' and (box := self.discussion_cards.pop(data['id'], None)):
                    box.destroy()
                elif kind == 'fetch':
                    m = data['member']
                    if self.dev:
                        self.write('', f"{self.chat.label(m)} 在翻记忆：{data['request']}" + ('（请求有问题：' + '；'.join(data['problems']) + '）' if data['problems'] else ''), 'system')
                    self.member_status[m].configure(text='翻记忆中…' if self.dev else '回答中…', foreground='#b58900')
                elif kind == 'build_start':
                    m = data['member']
                    note = ('已建存档点，改坏了可以点"退回上次改动"。' if data['checkpoint']
                            else '没有找到 git，这次没有存档点，不能一键退回；改动的文件会列出来。')
                    if data.get('skipped'):
                        note += f"（{len(data['skipped'])} 个超过 20 MB 的大文件不在存档点里）"
                    self.write('', f"{self.chat.label(m)} 开始修改项目 {data['project']}（因为你说了「{data['trigger'][:40]}」）。{note}", 'system')
                    self.member_status[m].configure(text='修改项目中…', foreground='#b58900')
                elif kind == 'build_done':
                    c = data['changes']
                    parts = [f'{name} {len(c[key])} 个：' + '、'.join(c[key][:15]) + ('…' if len(c[key]) > 15 else '')
                             for key, name in (('added', '新增'), ('modified', '修改'), ('deleted', '删除')) if c[key]]
                    self.write('', f"{self.chat.label(data['member'])} 的实际改动（软件记录）：" + ('；'.join(parts) if parts else '没有文件变化')
                               + (f"\n{data['problem']}" if data.get('problem') else '')
                               + (f"\n{data['mixed']}" if data.get('mixed') else ''), 'system')
                    self.rollback_btn.configure(state='normal' if data['git'] and data.get('after') and not data.get('mixed') else 'disabled')
                elif kind == 'release_start':
                    self.write('', '源码已改动，正在自动跑测试并准备新版本（需要几分钟，不影响继续聊天）…', 'system')
                elif kind == 'release_done':
                    if data.get('ok'):
                        t = data.get('tests', {})
                        tests = f"，{t.get('count', 0)} 项测试通过" if t.get('ran') else ''
                        self.write('', f"新版本 {data['version']} 已准备好{tests}。下次打开软件时自动换上；如果新版打不开，会自动退回现在这一版。", 'system')
                    else:
                        stage = {'tests': '测试没通过', 'import': '新版本载入失败', 'verify': '文件核对失败', 'lock': '上一次发布太久没结束',
                                 'source': '不是源码文件夹', 'version': '版本号冲突'}.get(data.get('stage'), '发布出错')
                        from . import release
                        detail = release.short_detail(data.get('detail', ''))
                        self.write('没有发布新版本', f"{stage}，现在用的版本不受影响。" + (('\n' + detail) if self.dev else ''), 'error')
                elif kind == 'reply':
                    m = data['member']
                    extra = f"\n（记下自己 {data['notes']} 条）" if data['notes'] and self.dev else ''
                    who = self.chat.label(m)
                    if data.get('joint'):
                        who = f"合作结论（{'、'.join(self.chat.label(x) for x in data['joint'])} 一起想，{self.chat.label(m)} 汇总）"
                    self.write(who, data['text'] + extra, m, data.get('decision'), data['id'])
                    self.member_status[m].configure(text='已回答', foreground='#2e7d32')
                elif kind == 'busy':
                    for m in data['members']:
                        task = data['tasks'].get(m, '')
                        self.write('', f"{self.chat.label(m)} 正在忙" + (f"（在做：{task[:40]}）" if task else '')
                                   + ('，这条先排着，她忙完就来回。' if m in data.get('queued', ()) else '，这条消息它先不回。'), 'system')
                elif kind == 'retry':
                    m = data['member']
                    self.write('', f"{self.chat.label(m)} 连接断开了，{data['wait']} 秒后自动重试（第 {data['attempt']} 次）。"
                               + ('\n' + data['text'][:200] if self.dev else ''), 'system')
                    self.member_status[m].configure(text='重试中…', foreground='#b58900')
                elif kind == 'build_blocked':
                    self.write('', data['text'], 'system')
                elif kind == 'free':
                    m = data['member']
                    ok, text = self.login_status.get(m, (True, ''))
                    if text:  # back to the login status once this member is free
                        self.member_status[m].configure(text=text, foreground='#2e7d32' if ok else '#c0392b')
                elif kind == 'error':
                    m = data['member']
                    note = ''
                    if data.get('attempts', 1) > 1:
                        note += f"\n（已自动重试 {data['attempts'] - 1} 次）"
                    if data.get('resumable'):
                        note += '\n改动做到一半停了。软件记下了已经改过的文件：说"接着做"会交给它继续完成，也可以点"退回上次改动"。'
                    if data.get('stopped'):  # the user pressed stop: not an error
                        self.write(self.chat.label(m), data['text'] + note, 'system')
                        self.member_status[m].configure(text='已停止', foreground='#666666')
                    else:
                        self.write(self.chat.label(m) + ' 未能回答', data['text'] + note, 'error')
                        self.member_status[m].configure(text='出错', foreground='#c0392b')
                elif kind == 'done':
                    self.rounds = max(0, self.rounds - 1)
                elif kind == 'status':
                    m, ok, text = data
                    self.login_status[m] = (ok, text)
                    self.member_status[m].configure(text=text, foreground='#2e7d32' if ok else '#c0392b')
                elif kind == 'notice':
                    self.write('', data, 'system')
                elif kind == 'failed':
                    self.write('本轮没有完成', data, 'error')
                    self.rounds = max(0, self.rounds - 1)
        except queue.Empty:
            pass
        self._poll_job = self.root.after(100, self.poll)

    def refresh_care(self):
        s = self.chat.caretaker.status
        model = {'unknown': '未检查', 'ok': '正常'}.get(s.get('model'), s.get('model', ''))
        self.care_label.configure(text=f"管家：{'运行中' if s['state'] == 'running' else '已停止'} · 本地模型 {model}\n"
                                       f"已完成 {s['done']} · 失败 {s['failed']} · 排队 {self.chat.caretaker.jobs.qsize()}"
                                       + ('\n最近问题：' + s['errors'][-1][:120] if s['errors'] else ''))
        self._care_job = self.root.after(2000, self.refresh_care)

    # ----- actions -----------------------------------------------------------------------------
    def show_project(self):
        project = self.chat.project()
        self.project_label.configure(text=('项目：' + project + '（说"开始制作 / 动手 / 帮我改"等，Codex 或 Claude 会直接修改它）')
                                     if project else '项目：未绑定（只聊天，AI 不会修改任何文件）')

    # ----- memory spaces -------------------------------------------------------------------------
    def refresh_spaces(self):
        spaces = self.chat.spaces.all()
        self.space_box.configure(values=[s['name'] for s in spaces])
        self.space_var.set(self.chat.space()['name'])

    def on_space_selected(self, _event=None):
        chosen = next((s for s in self.chat.spaces.all() if s['name'] == self.space_var.get()), None)
        if chosen and chosen['id'] != self.chat.space()['id']:
            self.switch_space(chosen['id'])
        self.refresh_spaces()

    def switch_space(self, space_id):
        if self.working():
            messagebox.showinfo('稍等', '还有成员在回答，等它们结束再切换空间。')
            return
        self.care_label.configure(text='正在保存当前空间…')
        self.root.config(cursor='watch')
        self.root.update_idletasks()
        try:
            space = self.chat.switch_space(space_id)
        except (RuntimeError, KeyError) as exc:
            messagebox.showerror('没有切换', str(exc))
            return
        finally:
            self.root.config(cursor='')
        self.clear_log()
        if self.hist_shown:
            self.reload_history()
        self.write('', f"已切换到空间「{space['name']}」。这里的记忆和聊天记录与其他空间互不相通。", 'system')
        self.apply_mode()
        self.load_history()
        self.show_project()
        self.mode_var.set(modes.MODES[self.chat.mode()])
        self.show_discussion()
        for card in self.chat.held_call_cards():
            if card.get('discussion_since'):
                self.discussion_card(card)
        last = self.chat.last_build()
        self.rollback_btn.configure(state='normal' if last and last['git'] and last['after'] and not last['rolled_back']
                                   and not self.chat.mixed_with(last) else 'disabled')

    def new_space(self):
        from tkinter import simpledialog
        name = simpledialog.askstring('新建空间', '新空间的名字（比如项目名）：\n新空间是完全空白的：没有记忆，也没有聊天记录。', parent=self.root)
        if not name:
            return
        try:
            space = self.chat.spaces.create(name)
        except ValueError as exc:
            messagebox.showerror('没有新建', str(exc))
            return
        self.refresh_spaces()
        if messagebox.askyesno('新建空间', f"空间「{space['name']}」已建好。现在切换过去吗？"):
            self.switch_space(space['id'])
            self.refresh_spaces()

    def rename_space(self):
        from tkinter import simpledialog
        current = self.chat.space()
        name = simpledialog.askstring('改名', '空间的新名字：', initialvalue=current['name'], parent=self.root)
        if not name:
            return
        try:
            self.chat.spaces.rename(current['id'], name)
        except ValueError as exc:
            messagebox.showerror('没有改名', str(exc))
            return
        self.refresh_spaces()
        self.apply_mode()

    def set_project(self, folder):
        try:
            self.chat.set_project(folder)
        except ValueError as exc:
            messagebox.showerror('没有绑定', str(exc))
        self.show_project()

    def choose_project(self):
        from tkinter import filedialog
        folder = filedialog.askdirectory(title='选择要让 AI 修改的项目文件夹')
        if folder:
            self.set_project(folder)

    def rollback(self):
        last = self.chat.last_build()
        if not last or not messagebox.askyesno('退回', f"把 {self.chat.label(last['member'])} 在 {last['created']} 对 {last['project']} 的改动全部退回吗？\n"
                                                        '只会撤销那一次改动的文件，之后你自己改过的同名文件也会被覆盖。'):
            return
        try:
            changed = self.chat.rollback(last['id'])
        except (KeyError, RuntimeError) as exc:
            messagebox.showerror('没有退回', str(exc))
            return
        self.rollback_btn.configure(state='disabled')
        n = sum(len(v) for v in changed.values())
        self.write('', f'已退回上次改动：恢复或删除了 {n} 个文件。', 'system')

    def open_settings(self):
        from .settings_view import SettingsView
        self.settings_view = SettingsView(self.root, self.chat, on_import=self.import_container, on_mode=self.apply_mode)

    def import_container(self, path, passphrase):
        """Verify first; only then close, keep the current container as a backup, and unpack."""
        import datetime
        from . import portable
        try:
            portable.read(path, passphrase)
        except (ValueError, OSError) as exc:
            messagebox.showerror('没有导入', str(exc))
            return
        if self.working():
            messagebox.showinfo('稍等', '还有成员在回答，请等它们都结束再导入。')
            return
        folder = self.chat.net.folder
        self.chat.close()
        backup = folder.with_name(folder.name + '.before-import-' + datetime.datetime.now().strftime('%Y%m%d-%H%M%S'))
        folder.rename(backup)
        try:
            manifest = portable.install(path, passphrase, folder, self.chat.net.protector)
        except Exception as exc:
            if folder.exists():
                import shutil
                shutil.rmtree(folder, ignore_errors=True)
            backup.rename(folder)
            messagebox.showerror('导入失败', f'{exc}\n\n原来的记忆已经放回原处。')
            self.root.destroy()
            return
        messagebox.showinfo('导入完成', f"已导入 {manifest['counts']['originals']} 条原话、{manifest['counts']['nodes']} 章。\n"
                                        f"原来的记忆留在：{backup}\n\n请重新打开软件。")
        self.root.destroy()

    def sync_members(self):
        self.chat.enabled = {m for m, v in self.member_vars.items() if v.get()}

    def check_members(self):
        for m, connector in self.chat.members.items():
            try:
                ok, text = connector.status()
            except Exception as exc:
                ok, text = False, str(exc)[:80]
            self.events.put(('status', (m, ok, text[:40])))

    def login(self, member):
        if not hasattr(self.chat.members[member], 'login'):  # an API member: its key is managed in settings
            self.open_settings()
            return

        def work():
            try:
                result = self.chat.members[member].login(**({'emit': lambda t: self.events.put(('notice', t))} if member == 'gpt' else {}))
                if member != 'gpt':
                    self.events.put(('notice', f'这台电脑还没装 {self.chat.label(member)}，已打开窗口先装官方程序，装好接着登录，完成后回到这里。'
                                     if result is True else f'已打开 {self.chat.label(member)} 的官方登录窗口，完成后回到这里。'))
                self.check_members()
            except Exception as exc:
                self.events.put(('notice', f'{self.chat.label(member)} 登录没有完成：{exc}'))
        threading.Thread(target=work, daemon=True).start()

    # ----- attachments -------------------------------------------------------------------------
    def choose_files(self):
        from tkinter import filedialog
        paths = filedialog.askopenfilenames(title='选择附件', filetypes=[
            ('支持的文件', ' '.join('*' + s for s in sorted(attachments.TEXT | attachments.IMAGES | set(attachments.VIDEOS) | attachments.DOCUMENTS | {'.zip'}))), ('所有文件', '*.*')])
        if paths:
            self.add_paths(paths)

    def add_paths(self, paths):
        problems = []
        for path in paths:
            if any(str(path) == getattr(a, 'path', None) for a in self.pending):
                continue
            try:
                item = attachments.load(path, sum(len(a.text) for a in self.pending))
                item.path = str(path)
                attachments.check_limits(self.pending + [item])
                self.pending.append(item)
            except (ValueError, OSError) as exc:
                problems.append(f'{pathlib.Path(path).name}：{exc}')
        self.show_pending()
        if problems:
            messagebox.showwarning('有附件没加上', '\n'.join(problems[:10]))

    def add_image(self, name, raw):
        try:
            item = attachments.Attachment(name, raw, attachments.image_kind(raw))
            attachments.check_limits(self.pending + [item])
        except ValueError as exc:
            messagebox.showwarning('图片没加上', str(exc))
            return
        self.pending.append(item)
        self.show_pending()

    def paste(self, _event=None):
        """Pasted files or a pasted picture become attachments; plain text pastes as usual."""
        try:
            found = winio.clipboard()
        except Exception:
            found = None
        if not found:
            return None
        kind, data = found
        if kind == 'files':
            self.add_paths(data)
        else:
            try:
                raw = data if kind == 'png' else attachments.png_from_dib(data)
            except ValueError as exc:
                messagebox.showwarning('图片没加上', str(exc))
                return 'break'
            self.add_image(f'粘贴的图片{sum(a.is_image for a in self.pending) + 1}.png', raw)
        return 'break'

    def show_pending(self):
        for child in self.strip.winfo_children():
            child.destroy()
        if not self.pending:
            return
        ttk.Label(self.strip, text='附件：', foreground='#666666').pack(side='left')
        for i, a in enumerate(self.pending):
            box = ttk.Frame(self.strip)
            box.pack(side='left', padx=(0, 10))
            size = f'{len(a.raw) // 1024 or 1} KB' if a.is_image or a.kind == 'video' else f'{len(a.text)} 字'
            ttk.Label(box, text=('🖼 ' if a.is_image else '📄 ') + a.name + f'（{size}）').pack(side='left')
            ttk.Button(box, text='×', width=2, command=lambda i=i: self.remove_pending(i)).pack(side='left')

    def remove_pending(self, index):
        del self.pending[index]
        self.show_pending()

    def on_enter(self, event):
        if event.state & 0x1:  # Shift+Enter: new line
            return None
        self.send()
        return 'break'

    def working(self):
        return self.rounds > 0 or bool(self.chat.busy_members())

    def select_mode(self, _event):
        mode = self.mode_names[self.mode_var.get()]
        self.chat.set_mode(mode)
        if mode == 'discuss' and not self.chat.discussion_state().get('', {}).get('since'):
            self.pick_discussion()

    def show_discussion(self):
        state = self.chat.discussion_state().get('', {})
        if state.get('since'):
            names = '、'.join(self.chat.label(m) for m in state['members'])
            self.discussion_btn.configure(text='合作讨论中：' + names, state='disabled' if state.get('concluding') else 'normal')
            self.discussion_btn.pack(anchor='w', padx=10, after=self.strip)
        else:
            self.discussion_btn.pack_forget()

    def pick_discussion(self, edit=False):
        state = self.chat.discussion_state().get('', {})
        selected = list(state.get('members', ()) if edit else self.chat.joint_members())
        enabled = [m for m in self.chat.members if m in self.chat.enabled]
        if not enabled:
            return messagebox.showinfo('选择讨论成员', '请先勾选可用的成员。')
        selected = [m for m in selected if m in enabled] if selected else enabled.copy()
        box = tk.Toplevel(self.root)
        box.title('调整讨论成员' if edit else '选择讨论成员')
        box.transient(self.root)
        box.grab_set()
        def toggle(member, checked):
            if checked:
                selected.append(member)
            else:
                selected.remove(member)
        for m in enabled:
            on = tk.BooleanVar(box, m in selected)
            ttk.Checkbutton(box, text=self.chat.label(m), variable=on,
                            command=lambda m=m, on=on: toggle(m, on.get())).pack(anchor='w', padx=12, pady=2)
        def save():
            try:
                self.chat.select_discussion('', selected, state.get('since') if edit else None)
            except ValueError as exc:
                messagebox.showinfo('没有保存', str(exc), parent=box)
            else:
                box.destroy()
        ttk.Button(box, text='保存' if edit else '开始', command=save).pack(side='left', padx=8, pady=8)
        ttk.Button(box, text='取消', command=box.destroy).pack(side='right', padx=8, pady=8)

    def discussion_card(self, card):
        if card['id'] in self.discussion_cards:
            return
        box = tk.Toplevel(self.root)
        self.discussion_cards[card['id']] = box
        retry = card.get('retry_decision')
        box.title('重写决定卡' if retry else '讨论停下')
        box.transient(self.root)
        ttk.Label(box, text=card['text'], wraplength=300).pack(padx=10, pady=8)
        def answer(choice, member=None):
            try:
                self.chat.resume_call(card['id'], choice, member)
            except ValueError as exc:
                return messagebox.showinfo('没有发送', str(exc), parent=box)
        if not retry:
            ttk.Button(box, text='继续讨论', command=lambda: answer('continue')).pack(fill='x')
            ttk.Button(box, text='到此结束', command=lambda: answer('end')).pack(fill='x')
        box.protocol('WM_DELETE_WINDOW', lambda: answer('end'))
        people = tk.Menubutton(box, text='重写决定卡' if retry else '请她写决定卡', relief='raised')
        menu = tk.Menu(people, tearoff=False)
        def choices():
            menu.delete(0, 'end')
            members = [m['id'] for m in card['discuss']] if retry else self.chat.discussion_state().get('', {}).get('members', ())
            for m in members:
                if m in self.chat.enabled:
                    menu.add_command(label=self.chat.label(m), command=lambda m=m: answer('conclude', m))
        menu.configure(postcommand=choices)
        people.configure(menu=menu)
        people.pack(fill='x')

    def decision_card(self, text, card, original):
        box = ttk.Frame(self.log, padding=8, relief='groove')
        ttk.Label(box, text=text, wraplength=420, justify='left').pack(anchor='w')
        space = self.chat.space_id

        def pending_plan():
            return next((plan for plan in self.chat.build_request_cards() if plan.get('reply_id') == original), None)

        def answer(choice):
            if space != self.chat.space_id:
                return
            try:
                card.update(self.chat.answer_decision(original, choice))
                if choice == 'convert' and (plan := pending_plan()):
                    start = messagebox.askyesnocancel('确认开工', plan['what'] + '\n\n确认开工？',
                                                      parent=self.root)
                    if start is not None:
                        self.chat.answer_build(plan['id'], start)
            except (ValueError, KeyError) as exc:
                messagebox.showinfo('决定卡', str(exc), parent=self.root)
            refresh()

        def refresh():
            confirm.configure(text='已确认' if card['confirmed'] else '确认',
                              state='disabled' if card['confirmed'] else 'normal')
            if convert:
                pending = pending_plan() if card['converted'] else None
                convert.configure(text='查看接力单' if pending else '已转成接力单' if card['converted'] else '转成接力单',
                                  state='disabled' if card['converted'] and not pending else 'normal')

        confirm = ttk.Button(box, command=lambda: answer('confirm'))
        confirm.pack(side='left', padx=(0, 8), pady=(6, 0))
        convert = None
        if card['steps'] and not self.chat.in_life():
            convert = ttk.Button(box, command=lambda: answer('convert'))
            convert.pack(side='left', pady=(6, 0))
        refresh()
        return box

    def send(self):
        # Never locked: while one member works, the user keeps talking with the others (user decision).
        text = self.input.get('1.0', 'end').strip()
        if not text and self.pending:
            text = '请看附件。'
        if not text:
            return
        if self.chat.mode() == 'discuss' and self.chat.preview(text).get('pick_discussion'):
            self.pick_discussion()
            return
        self.input.delete('1.0', 'end')
        attached, self.pending = self.pending, []
        self.show_pending()
        self.rounds += 1

        def work():
            try:
                self.chat.send(text, attachments=attached)
            except Exception as exc:
                self.events.put(('failed', str(exc)))
        threading.Thread(target=work, daemon=True).start()

    def close(self):
        if self.working() and not messagebox.askyesno('还在回答', '还有成员在回答。现在关闭会停止它们，已收到的回复会保留。确定关闭吗？'):
            return
        self.chat.stop_round()
        for job in (getattr(self, '_poll_job', None), getattr(self, '_care_job', None)):
            if job:
                self.root.after_cancel(job)
        self.care_label.configure(text='正在保存记忆…')
        self.root.update_idletasks()
        try:
            self.chat.close()
        finally:
            self.root.destroy()


def main():
    # The window is a web page in Edge's app mode (web.py, user decision 2026-10-27).
    # LESWI_TK=1 opens this older Tk window instead, as a fallback.
    import os
    if os.environ.get('LESWI_TK') != '1':
        from . import web
        return web.main()
    from . import backup
    from .paths import data_dir
    with backup.session(data_dir()) as acquired:
        if not acquired:
            return 3
        try:
            backup.recover(data_dir())
        except Exception:
            return 3  # never fall back into a partially replaced container
        root = tk.Tk()
        App(root)
        root.mainloop()


if __name__ == '__main__':
    raise SystemExit(main())  # the launcher reads the exit code (web.ALREADY_OPEN)
