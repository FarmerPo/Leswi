"""Settings for how much each member is sent, and the per-round numbers to tune them by."""
import pathlib
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk
from tkinter.scrolledtext import ScrolledText

FIELDS = [('recent_rounds', '最近聊天：轮数', '每轮带给成员最近几轮的原话（你一句加大家的回答算一轮）。0 = 不带。'),
          ('recent_chars', '最近聊天：总字数上限', '0 = 不限。超出时从最新的往前装，最新一条一定会带上。'),
          ('message_chars', '单条聊天：字数上限', '超过的单条只带开头，并注明可按原话编号取全文。0 = 不截断。'),
          ('memory_chars', '记忆：案板常规大小', '一直亮着的记忆最多带多少字。'),
          ('memory_chars_max', '记忆：案板最大', '这一轮新找到、正在用的记忆，可以把案板撑到多大。'),
          ('fetch_rounds', '自己取记忆：每轮次数', '接口连接按回复计数；一次回复调用多个记忆工具只算 1 次。0 = 不让取。'),
          ('fetch_cli_calls', '自己取记忆：命令行工具次数', '命令行连接每轮最多调用几次记忆工具，每次调用算 1 次；与接口连接的每轮次数分开。0 = 不让调用。'),
          ('fetch_search', '自己取记忆：每次搜索', '每次最多搜索几个词。'),
          ('fetch_originals', '自己取记忆：原话条数', '每个成员每轮最多读几条完整原话。')]


class SettingsView:
    def __init__(self, parent, chat, on_import=None, on_mode=lambda: None):
        self.chat, self.on_import, self.on_mode = chat, on_import, on_mode
        self.parent = parent
        self.win = tk.Toplevel(parent)
        self.win.title('设置')
        dev = chat.developer_mode()
        self.win.geometry('980x880' if dev else '720x400')
        frame = ttk.Frame(self.win, padding=12)
        frame.pack(fill='both', expand=True)
        self.dev_var = tk.BooleanVar(value=dev)
        ttk.Checkbutton(frame, text='开发者模式（显示内部过程，仅供调试；普通用户请保持关闭）', variable=self.dev_var,
                        command=self.toggle_dev).pack(anchor='w', pady=(0, 8))
        self.vars = {}
        self.version_section(frame, dev)
        self.members_section(frame)
        if dev:
            self.developer_sections(frame)
        self.portable_section(frame)

    def version_section(self, frame, dev):
        from . import release
        from .version import VERSION
        state = release.read_state(release.app_home())
        text = f"当前版本：{VERSION if VERSION != 'dev' else '源码直接运行（开发中）'}"
        if state.get('pending'):
            text += f"；新版本 {state['pending']} 下次打开时生效"
        if state.get('failed'):
            last = state['failed'][-1]
            text += f"\n上次新版本 {last['version']} 没能打开，已自动退回。"
        row = ttk.Frame(frame)
        row.pack(fill='x', pady=(0, 8))
        ttk.Label(row, text=text, foreground='#555555', justify='left').pack(side='left')
        if dev and state.get('previous'):
            ttk.Button(row, text=f"下次打开时退回 {state['previous']}", command=self.roll_back).pack(side='right')

    def members_section(self, frame):
        from .members import PRESETS, Registry
        self.registry = Registry()
        ttk.Label(frame, text='成员', font=('Microsoft YaHei UI', 11, 'bold')).pack(anchor='w')
        ttk.Label(frame, foreground='#888888', wraplength=680, justify='left', text=(
            'Codex、Claude、GPT 用你自己的订阅账号登录（窗口上方的“登录”）。也可以添加通过 API 接入的成员，'
            '密钥只保存在这台电脑上并加密，按用量向那家付费。添加或删除后，重新打开软件生效。')).pack(anchor='w')
        self.member_rows = ttk.Frame(frame)
        self.member_rows.pack(fill='x', pady=4)
        self.show_members()
        row = ttk.Frame(frame)
        row.pack(anchor='w', pady=(0, 10))
        for preset, info in PRESETS.items():
            ttk.Button(row, text=f"添加 {info['label']}…", command=lambda p=preset: self.add_member(p)).pack(side='left', padx=(0, 8))

    def show_members(self):
        for child in self.member_rows.winfo_children():
            child.destroy()
        added = self.registry.added()
        if not added:
            ttk.Label(self.member_rows, text='还没有添加 API 成员。', foreground='#999999').pack(anchor='w')
        for item in added:
            line = ttk.Frame(self.member_rows)
            line.pack(fill='x', pady=1)
            has_key = self.registry.keys.load(item['id']) is not None
            ttk.Label(line, text=f"{item['label']}（{item['model']}）· " + ('已填密钥' if has_key else '缺密钥')).pack(side='left')
            ttk.Button(line, text='更换密钥…', command=lambda p=item.get('preset', item['id']): self.add_member(p)).pack(side='left', padx=8)
            ttk.Button(line, text='删除', command=lambda i=item['id'], n=item['label']: self.remove_member(i, n)).pack(side='left')

    def add_member(self, preset):
        from .members import PRESETS
        info = PRESETS[preset]
        key = simpledialog.askstring(f"添加 {info['label']}", f"粘贴你的 {info['label']} API 密钥：\n（{info['key_hint']}）",
                                     show='*', parent=self.win)
        if not key:
            return
        try:
            self.registry.add_preset(preset, key)
        except (ValueError, KeyError) as exc:
            messagebox.showerror('没有添加', str(exc), parent=self.win)
            return
        self.show_members()
        messagebox.showinfo('已保存', f"{info['label']} 的密钥已加密保存。重新打开软件后，它会出现在成员里。", parent=self.win)

    def remove_member(self, member_id, label):
        if messagebox.askyesno('删除成员', f'删除 {label}，同时删掉保存的密钥吗？它说过的话和记忆不会删除。', parent=self.win):
            self.registry.remove(member_id)
            self.show_members()

    def roll_back(self):
        from . import release
        try:
            version = release.roll_back()
        except RuntimeError as exc:
            messagebox.showerror('没有退回', str(exc), parent=self.win)
            return
        messagebox.showinfo('已安排退回', f'下次打开软件时会换回 {version}。', parent=self.win)

    def toggle_dev(self):
        self.chat.net.set_setting('dev_mode', int(self.dev_var.get()))
        self.on_mode()
        self.win.destroy()
        SettingsView(self.parent, self.chat, self.on_import, self.on_mode)

    def developer_sections(self, frame):
        chat = self.chat
        ttk.Label(frame, text='每轮发给成员的内容', font=('Microsoft YaHei UI', 11, 'bold')).pack(anchor='w')
        self.vars = {}
        for key, label, hint in FIELDS:
            row = ttk.Frame(frame)
            row.pack(fill='x', pady=3)
            ttk.Label(row, text=label, width=20).pack(side='left')
            var = tk.StringVar(value=str(chat.net.setting(key)))
            self.vars[key] = var
            ttk.Entry(row, textvariable=var, width=10).pack(side='left')
            ttk.Label(row, text=hint, foreground='#888888').pack(side='left', padx=8)
        ttk.Button(frame, text='保存设置', command=self.save).pack(anchor='w', pady=(4, 12))

        ttk.Label(frame, text='每个成员的实际数据（用来找最合适的条数和字数）', font=('Microsoft YaHei UI', 11, 'bold')).pack(anchor='w')
        bar = ttk.Frame(frame)
        bar.pack(fill='x', pady=4)
        self.scope = tk.StringVar(value='全部')
        ttk.Combobox(bar, textvariable=self.scope, state='readonly', width=10, values=['全部', '最近 20 轮', '最近 100 轮']).pack(side='left')
        ttk.Button(bar, text='刷新', command=self.refresh).pack(side='left', padx=6)
        columns = (('member', '成员', 70), ('n', '轮数', 50), ('recent', '平均带聊天(条/字)', 130), ('mem', '平均记忆字数', 90),
                   ('prompt', '平均提示字数', 90), ('secs', '平均用时(秒)', 90), ('fetch', '要取记忆的比例', 100),
                   ('fail', '失败比例', 70), ('limit', '撞上限比例', 80), ('corrected', '下一句被纠正的比例', 130),
                   ('repeats', '重犯次数', 70))
        self.table = ttk.Treeview(frame, columns=[c for c, _, _ in columns], show='headings', height=6)
        for col, name, width in columns:
            self.table.heading(col, text=name)
            self.table.column(col, width=width, anchor='center')
        self.table.pack(fill='x')
        ttk.Label(frame, foreground='#888888', wraplength=680, justify='left', text=(
            '"下一句被纠正"是粗略信号：你下一句话里出现"不对 / 错了 / 不要用"之类时记为被纠正，算在上一轮所有回答过的成员身上。'
            '改设置之后，新一轮的数据会记下当时的设置，可以前后对比。'
            '"撞上限"是成员想多取记忆却被上限挡住的轮数比例，偏高就该放宽上限。'
            '"重犯"是你的纠正和已有的教训或规矩很像，说明它又犯了你说过的错；算在被纠正那一轮回答过的成员身上。')).pack(anchor='w', pady=6)
        ttk.Button(frame, text='断开与错误记录…', command=self.show_errors).pack(anchor='w')
        self.refresh()

    def show_errors(self):
        rows = self.chat.recent_errors(50)
        win = tk.Toplevel(self.win)
        win.title('断开与错误记录（最近 50 条）')
        win.geometry('860x480')
        text = ScrolledText(win, wrap='word', font=('Microsoft YaHei UI', 9))
        text.pack(fill='both', expand=True)
        stage = {'chat': '聊天', 'build': '动手', 'catchup': '补看'}
        for r in rows:
            text.insert('end', f"{r['created']}  {self.chat.label(r['member'])}  {stage.get(r['stage'], r['stage'])}  第 {r['attempt']} 次"
                               + ('，已自动重试' if r['retried'] else '') + '\n' + r['text'].strip() + '\n\n')
        if not rows:
            text.insert('end', '还没有出过错。')
        text.configure(state='disabled')

    def portable_section(self, frame):
        ttk.Label(frame, text='带到另一台电脑', font=('Microsoft YaHei UI', 11, 'bold')).pack(anchor='w', pady=(10, 0))
        ttk.Label(frame, foreground='#888888', wraplength=680, justify='left', text=(
            '聊天和记忆保存在这台电脑上（目前没有加密）。要带到另一台电脑，用导出：会用你设的口令加密成一个文件，'
            '在新电脑上用同一个口令导入。口令忘了就再也打不开，没有任何找回办法。')).pack(anchor='w')
        row = ttk.Frame(frame)
        row.pack(anchor='w', pady=6)
        ttk.Button(row, text='导出可携带文件…', command=self.export).pack(side='left')
        ttk.Button(row, text='导入…', command=self.import_).pack(side='left', padx=8)

    def ask_passphrase(self, confirm):
        first = simpledialog.askstring('口令', '输入口令（至少 8 个字符）：', show='*', parent=self.win)
        if not first:
            return None
        if confirm and simpledialog.askstring('口令', '再输入一次：', show='*', parent=self.win) != first:
            messagebox.showerror('口令', '两次输入不一致。', parent=self.win)
            return None
        return first

    def export(self):
        from .portable import export
        path = filedialog.asksaveasfilename(parent=self.win, title='导出记忆', defaultextension='.mnx',
                                            initialfile='我的记忆.mnx', filetypes=[('Leswi 记忆导出', '*.mnx')])
        if not path:
            return
        passphrase = self.ask_passphrase(confirm=True)
        if not passphrase:
            return
        try:
            counts = export(self.chat.net, path, passphrase)
        except (ValueError, OSError) as exc:
            messagebox.showerror('没有导出', str(exc), parent=self.win)
            return
        messagebox.showinfo('已导出', f"已导出 {counts['originals']} 条原话、{counts['nodes']} 章到：\n{path}\n\n请记住口令。", parent=self.win)

    def import_(self):
        if not self.on_import:
            return
        path = filedialog.askopenfilename(parent=self.win, title='导入记忆', filetypes=[('Leswi 记忆导出', '*.mnx')])
        if not path:
            return
        passphrase = self.ask_passphrase(confirm=False)
        if passphrase and messagebox.askyesno('导入', '导入会替换当前的记忆。当前的容器不会删除，会改名留作备份。导入后软件会关闭，需要重新打开。继续吗？', parent=self.win):
            self.on_import(path, passphrase)

    def save(self):
        try:
            for key, var in self.vars.items():
                self.chat.net.set_setting(key, int(var.get().strip() or 0))
        except ValueError as exc:
            messagebox.showerror('没有保存', '请填写不小于 0 的整数。' + (f'（{exc}）' if str(exc) else ''), parent=self.win)
            return
        messagebox.showinfo('已保存', '从下一轮开始生效。', parent=self.win)

    def refresh(self):
        last = {'全部': None, '最近 20 轮': 20, '最近 100 轮': 100}[self.scope.get()]
        self.table.delete(*self.table.get_children())
        for r in self.chat.stats_summary(last):
            pct = lambda v: '—' if v is None else f'{v * 100:.0f}%'
            self.table.insert('', 'end', values=(
                self.chat.label(r['member']), r['n'], f"{r['recent_n']:.0f} / {r['recent_c']:.0f}", f"{r['mem']:.0f}",
                f"{r['prompt']:.0f}", f"{r['secs']:.1f}", pct(r['fetch_rate']), pct(r['fail_rate']),
                pct(r['limit_rate']), pct(r['corrected_rate']) + (f"（{r['judged']} 轮）" if r['judged'] else ''), r['repeats']))


def ask_computer_use(root, on_tk, gate, name, executable):
    """Ask in a Leswi window whether this member may see and operate one app for this round (Codex computer use)."""
    cancelled = gate.cancelled
    if cancelled.is_set():
        return False
    who = f'{gate.chat.label(gate.member)}（{pathlib.Path(gate.project).name}）'
    finished = threading.Event()
    accepted = False

    def show():
        if finished.is_set() or cancelled.is_set():
            finished.set()
            return
        win = tk.Toplevel(root)
        win.title('Leswi · 电脑操作授权')
        win.resizable(False, False)
        win.attributes('-topmost', True)

        def close(allow=False):
            nonlocal accepted
            accepted = allow
            finished.set()
            win.destroy()

        def check():
            if finished.is_set() or cancelled.is_set():
                close()
            else:
                win.after(200, check)

        win.protocol('WM_DELETE_WINDOW', close)
        win.bind('<Escape>', lambda _: close())
        ttk.Label(win, text=f'{who} 想查看和操作 {name}（{executable}）。\n\n'
                  '允许后，成员可以读取整个应用的内容、点击和输入，包括浏览器的其他标签页。'
                  '授权只在本轮有效，点击停止可提前结束。', wraplength=400, justify='left').pack(padx=24, pady=20)
        ttk.Button(win, text='本轮允许', command=lambda: close(True)).pack(side='right', padx=(8, 24), pady=(0, 18))
        deny = ttk.Button(win, text='拒绝', command=close)
        deny.pack(side='right', pady=(0, 18))
        deny.focus_set()
        check()

    try:
        on_tk(show)
        return finished.wait(60) and accepted and not cancelled.is_set()
    except (tk.TclError, RuntimeError):
        return False
    finally:
        finished.set()
