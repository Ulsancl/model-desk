"""Model Desk's native installer. All Tk calls stay on the main thread."""
from __future__ import annotations

import queue
import sys
import threading
import time
import tkinter as tk
from collections import deque
from tkinter import messagebox, ttk

from installer.system_info import DESK_SERIES

INK, MUTED, BORDER = "#1a2132", "#606b81", "#e0e5ef"
ACCENT, PAGE, WHITE = "#465dee", "#f5f7fc", "#ffffff"
WARN, ERROR, GREEN = "#96500e", "#b42336", "#087c68"
BADGES = {
    "desk": ("D", "#e8edff", ACCENT),
    "qwen": ("Q", "#eeeaff", "#7141d9"),
    "mistral": ("M", "#fff0e4", "#bf500d"),
    "glimmer": ("G", "#d9f8f1", GREEN),
}


def _size(count):
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if count < 1024 or unit == "TiB":
            return f"{count:,.0f} B" if unit == "B" else f"{count:,.1f} {unit}"
        count /= 1024


def _check_image(parent, size, selected):
    # Keep the tick legible on white backgrounds regardless of the OS theme.
    image = tk.PhotoImage(master=parent, width=size, height=size)
    edge = max(1, size // 10)
    image.put(ACCENT if selected else "#8b97ae", to=(0, 0, size, size))
    if selected:
        for x in range(round(size * .2), round(size * .84)):
            y = round(size * .68 - abs(x - size * .4))
            image.put(WHITE, to=(x, y - edge, x + 1, y + edge + 1))
    else:
        image.put(WHITE, to=(edge, edge, size - edge, size - edge))
    return image


class _Window:
    def __init__(self, root, engine, smoke=False):
        self.root, self.engine, self.smoke = root, engine, smoke
        self.events = queue.SimpleQueue()
        self.fatal = None
        self.closing = False
        self.state = "inspect"
        self.plan_timer = None
        self.revision = 0
        self.checked = {}
        self.consent = tk.BooleanVar(root, False)
        self.scale = max(1, root.winfo_fpixels("1i") / 96) if sys.platform == "win32" else 1
        self.face = "Malgun Gothic" if sys.platform == "win32" else "Noto Sans CJK KR"
        px = self.px
        root.title(f"Model Desk {DESK_SERIES} 설치")
        if sys.platform == "win32" and getattr(sys, "frozen", False):
            try:
                root.iconbitmap(sys.executable)
            except tk.TclError:
                pass
        root.configure(bg=PAGE)
        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        w, h = min(px(830), sw - 32), min(px(700), sh - px(100))
        root.geometry(f"{w}x{h}+{(sw-w)//2}+{max(0, (sh-h-px(50))//2)}")
        root.minsize(min(px(560), w), min(px(400), h))
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.report_callback_exception = self.callback_error

        self.off, self.on = [_check_image(root, px(17), tick) for tick in (False, True)]
        style = ttk.Style(root)
        style.configure("Desk.Horizontal.TProgressbar", background=ACCENT,
                        troughcolor="#e8edff", borderwidth=0, thickness=px(10))

        top = self.bar("top")
        self.brand(top)
        self.label(top, f"Model Desk {DESK_SERIES}", 19, bold=True).pack(side="left", padx=(px(10), px(12)))
        self.label(top, "설치 도우미", 13, MUTED).pack(side="left")
        self.steps = []
        for title in ("3  완료", "2  설치", "1  구성"):
            self.steps.append(self.label(top, title, 13, MUTED, bold=True))
            self.steps[-1].pack(side="right", padx=(px(12), 0))
        self.steps.reverse()

        bottom = self.bar("bottom")
        self.action = self.button(bottom, "", lambda: self.command(), primary=True)
        self.action.pack(side="right")
        self.secondary = self.button(bottom, "로그 열기", self.open_log)
        self.secondary.pack(side="right", padx=px(10))
        self.back = self.button(bottom, "구성 변경", lambda: self.choose(self.info))
        self.summary = self.label(bottom, "", 14, bold=True, wrap=True)
        self.summary.pack(side="left", fill="x", expand=True)

        viewport = tk.Frame(root, bg=PAGE)
        viewport.pack(expand=True, fill="both")
        self.canvas = tk.Canvas(viewport, highlightthickness=0, bg=PAGE)
        self.scroll = ttk.Scrollbar(viewport, command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.scroll.set, yscrollincrement=px(20))
        self.canvas.pack(side="left", expand=True, fill="both")
        self.body = tk.Frame(self.canvas, bg=PAGE, padx=px(28), pady=px(18))
        self.item = self.canvas.create_window((0, 0), window=self.body, anchor="nw")
        self.canvas.bind("<Configure>", self.resize)
        self.body.bind("<Configure>", self.resize)
        root.bind("<MouseWheel>", lambda e: self.wheel(-1 if e.delta > 0 else 1))
        root.bind("<Button-4>", lambda e: self.wheel(-1))
        root.bind("<Button-5>", lambda e: self.wheel(1))
        root.bind("<FocusIn>", self.show_focused)
        self.inspect()
        self.poll_timer = root.after(60, self.poll)

    def px(self, n):
        return round(n * self.scale)

    def font(self, size, bold=False):
        return self.face, -self.px(size), "bold" if bold else "normal"

    def label(self, parent, text, size=14, color=INK, bold=False, wrap=False):
        label = tk.Label(parent, text=text, font=self.font(size, bold), fg=color,
                         bg=parent["bg"], anchor="w", justify="left", bd=0, padx=0, pady=0)
        if wrap:
            label.configure(width=1, wraplength=self.px(420))
            label.bind("<Configure>", lambda e: label.configure(wraplength=max(1, e.width)))
        return label

    def line(self, parent, text, *args, gap=0):
        line = self.label(parent, text, *args, wrap=True)
        line.pack(fill="x", pady=(self.px(gap), 0))
        return line

    def button(self, parent, title, command, primary=False):
        return tk.Button(parent, text=title, command=command, font=self.font(14, True),
                         bg=ACCENT if primary else "#edf0f9", fg=WHITE if primary else INK,
                         activebackground="#3249da" if primary else "#e5eaff",
                         activeforeground=WHITE if primary else INK,
                         disabledforeground="#d4dbff", cursor="hand2", relief="flat", bd=0,
                         padx=self.px(20), pady=self.px(9), highlightthickness=1)

    def checkbox(self, parent, variable, command, text=""):
        return tk.Checkbutton(parent, text=text, font=self.font(13), fg=INK, compound="left",
                              image=self.off, selectimage=self.on, indicatoron=False, bd=0,
                              bg=WHITE, selectcolor=WHITE, activebackground=WHITE, relief="flat",
                              offrelief="flat", highlightbackground=WHITE, highlightcolor=ACCENT,
                              highlightthickness=1, variable=variable, command=command,
                              takefocus=True, cursor="hand2")

    def bar(self, side):
        frame = tk.Frame(self.root, bg=WHITE, padx=self.px(28), pady=self.px(14))
        frame.pack(side=side, fill="x")
        tk.Frame(self.root, bg=BORDER, height=1).pack(side=side, fill="x")
        return frame

    def brand(self, parent):
        canvas = tk.Canvas(parent, bg=WHITE, width=self.px(38), height=self.px(38),
                           highlightthickness=0)
        canvas.pack(side="left")
        for color, points in (
            (ACCENT, (0, 10, 0, 0, 10, 0, 28, 0, 38, 0, 38, 10, 38, 28,
                      38, 38, 28, 38, 10, 38, 0, 38, 0, 28)),
            ("#94aaff", (7, 24, 19, 17, 31, 24, 19, 31)),
            ("#bcceff", (7, 19, 19, 12, 31, 19, 19, 26)),
            (WHITE, (7, 14, 19, 7, 31, 14, 19, 21)),
        ):
            canvas.create_polygon(*map(self.px, points), fill=color, smooth=color == ACCENT)

    def resize(self, event):
        if event.widget is self.canvas:
            self.canvas.itemconfigure(self.item, width=event.width)
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))
        if self.body.winfo_height() > self.canvas.winfo_height():
            self.scroll.pack(side="right", fill="y")
        else:
            self.scroll.pack_forget()
            self.canvas.yview_moveto(0)

    def wheel(self, direction):
        if self.scroll.winfo_ismapped():
            self.canvas.yview_scroll(3 * direction, "units")

    def show_focused(self, event):
        obj = event.widget
        if str(obj).startswith(str(self.body) + "."):
            y = obj.winfo_rooty() - self.canvas.winfo_rooty()
            if y < 0 or y + obj.winfo_height() > self.canvas.winfo_height():
                target = self.canvas.canvasy(y) - self.canvas.winfo_height() // 2
                self.canvas.yview_moveto(target / max(1, self.body.winfo_height()))

    def page(self, index, title):
        self.back.pack_forget()
        for child in self.body.winfo_children():
            child.destroy()
        self.canvas.yview_moveto(0)
        for i, label in enumerate(self.steps):
            label.configure(fg=ACCENT if i == index else MUTED)
        self.heading = self.line(self.body, title, 22, INK, True)

    def card(self):
        box = tk.Frame(self.body, bg=WHITE, highlightthickness=1,
                       highlightbackground=BORDER, padx=self.px(18), pady=self.px(7))
        box.pack(fill="x", pady=(self.px(12), 0))
        return box

    def footer(self, summary, title, command=None):
        self.command = command
        self.summary.configure(text=summary)
        self.action.configure(text=title, state="normal" if command else "disabled")

    def worker(self, name, func, *args):
        revision, events = self.revision, self.events

        def work():
            try:
                result = func(*args)
            except Exception as exc:
                result = exc
            events.put((revision, name, result))

        threading.Thread(target=work, daemon=True).start()

    def poll(self):
        while not self.events.empty():
            revision, name, result = self.events.get()
            if revision != self.revision:
                continue
            if name == "progress":
                self.progress(result)
            elif name == "install":
                if self.closing:
                    self.root.destroy()
                    return
                self.state = "finishing"
                self.finished(result)
            elif isinstance(result, Exception):
                self.failed(result)
                if self.smoke:
                    return
            elif name == "inspect":
                self.choose(result)
            elif name == "plan":
                self.planned(result)
        if self.state == "install" and self.samples and time.monotonic() - self.samples[-1][0] > 4:
            self.rate.configure(text="속도 측정 중")
        self.poll_timer = self.root.after(80, self.poll)

    def callback_error(self, kind, error, trace):
        self.fatal = error
        if self.state in ("install", "pausing"):
            self.cancel.set()
            self.closing = True
            self.root.after_cancel(self.poll_timer)
            self.poll_timer = self.root.after(80, self.poll)
        else:
            self.root.destroy()

    def failed(self, exc):
        if self.smoke:
            self.fatal = exc
            self.root.destroy()
            return
        self.state = "error"
        self.page(0, "설치 환경을 확인할 수 없습니다")
        self.line(self.card(), str(exc), 14, ERROR)
        self.footer("문제를 해결한 후 다시 시도하세요.", "다시 확인", self.inspect)

    def inspect(self):
        self.state = "inspect"
        self.page(0, "PC 환경을 확인하고 있습니다")
        bar = ttk.Progressbar(self.card(), mode="indeterminate", style="Desk.Horizontal.TProgressbar")
        bar.pack(fill="x", pady=self.px(10))
        bar.start()
        self.footer("설치 준비 중", "확인 중")
        self.worker("inspect", self.engine.inspect)

    def choose(self, info):
        self.info = info
        self.page(0, "설치할 항목을 선택하세요")
        px = self.px
        self.line(self.body, "모델 이름을 눌러 선택을 바꿀 수 있습니다. 이미 받은 파일은 검증 후 다시 사용합니다.",
                  13, MUTED, gap=3)
        items = self.card()
        items.columnconfigure(2, weight=1)
        for n, model in enumerate(info["models"]):
            key, row = model["id"], n * 2
            if n:
                tk.Frame(items, height=1, bg=BORDER).grid(row=row-1, columnspan=4, sticky="ew")
            letter, bg, fg = BADGES[key]
            badge = self.label(items, letter, 16, fg, True)
            badge.configure(bg=bg, anchor="center", width=3, pady=px(3))
            badge.grid(row=row, column=1, padx=(px(10), px(12)))
            name = tk.Frame(items, bg=WHITE)
            name.grid(row=row, column=2, sticky="ew", pady=px(10))
            self.line(name, model["title"], 15, INK, True)
            if key == "desk":
                self.line(name, "SearXNG 검색 포함 · 앱과 함께 자동 실행", 13, ACCENT)
            self.line(name, model["path"], 12, MUTED)
            size = self.label(items, "최대 " + _size(model["size"]), 13, MUTED)
            size.grid(row=row, column=3, padx=(px(8), 0))
            if key == "desk":
                self.label(items, "필수", 12, ACCENT, True).grid(row=row, column=0)
                continue
            if key not in self.checked:
                self.checked[key] = tk.BooleanVar(self.root, True)
            check = self.checkbox(items, self.checked[key], self.replan)
            check.grid(row=row, column=0)
            for widget in [badge, size, *name.winfo_children()]:
                widget.configure(cursor="hand2")
                widget.bind("<Button-1>", lambda e, c=check: c.invoke())
        hardware = self.card()
        self.line(hardware, "내 PC와 저장 공간", 15, INK, True, gap=3)
        ram = f"{info['ram']:g} GiB" if info["ram"] else "확인 필요"
        self.line(hardware, f"CPU   {info['cpu']}     ·     RAM   {ram}", 13, MUTED, gap=5)
        self.line(hardware, f"GPU   {info['gpu']}     ·     드라이버   {info['driver']}", 13, MUTED, gap=2)
        self.disks = self.line(hardware, "", 13, INK, gap=5)
        self.errors = self.line(hardware, "", 13, ERROR)
        if info["warnings"]:
            notice = self.card()
            self.line(notice, "\n".join(info["warnings"]), 13, WARN)
            agreement = self.checkbox(notice, self.consent, self.refresh,
                                      "  호환성 안내를 확인했으며 설치를 계속합니다.")
            agreement.pack(anchor="w", pady=(px(5), 0))
        self.replan()

    def replan(self):
        self.revision += 1
        self.state = "plan"
        self.selected = ["desk"] + [key for key, value in self.checked.items() if value.get()]
        self.errors.pack_forget()
        self.disks.configure(text="저장 공간 확인 중…")
        self.footer("다운로드 용량 계산 중", "확인 중")
        if self.plan_timer is not None:
            self.root.after_cancel(self.plan_timer)
        self.plan_timer = self.root.after(120, self.request_plan)

    def request_plan(self):
        self.plan_timer = None
        self.worker("plan", self.engine.plan, self.selected)

    def planned(self, plan):
        self.state = "ready"
        self.plan = plan
        self.disks.configure(text="\n".join(plan["disks"]))
        if plan["errors"]:
            self.errors.configure(text="\n".join(plan["errors"]))
            self.errors.pack(fill="x", pady=(self.px(5), 0))
        self.refresh()
        if self.smoke:
            self.action.configure(state="disabled")
            self.root.after(900, self.close)

    def refresh(self):
        if self.state != "ready":
            return
        if self.plan["errors"]:
            self.footer("설치 조건을 확인해 주세요.", "다시 확인", self.replan)
        elif self.info["warnings"] and not self.consent.get():
            self.footer(f"다운로드 예정   {_size(self.plan['download'])}   ·   호환성 안내 확인 필요", "설치 시작")
        else:
            title = "모두 설치" if all(v.get() for v in self.checked.values()) else "선택 항목 설치"
            if len(self.selected) == 1:
                title = "Model Desk만 설치"
            self.footer(f"다운로드 예정   {_size(self.plan['download'])}", title, self.install)

    def install(self):
        if self.smoke or self.state not in ("ready", "paused", "retry"):
            return
        self.state = "install"
        self.cancel = threading.Event()
        self.samples = deque()
        self.active = None
        self.page(1, "설치하고 있습니다")
        box = self.card()
        row = tk.Frame(box, bg=WHITE)
        row.pack(fill="x", pady=self.px(8))
        self.percent = self.label(row, "0%", 22, ACCENT, True)
        self.percent.pack(side="left")
        self.rate = self.label(row, "속도 측정 중", 13, MUTED)
        self.rate.pack(side="right")
        self.meter = ttk.Progressbar(box, style="Desk.Horizontal.TProgressbar")
        self.meter.pack(fill="x")
        self.amount = self.line(box, "설치 준비 중…", 13, MUTED, gap=8)
        self.current = self.line(box, "", 14, INK, True, gap=12)
        self.filename = self.line(box, "", 13, MUTED, gap=3)
        box = self.card()
        self.rows = {}
        for model in self.info["models"]:
            if model["id"] not in self.selected:
                continue
            row = tk.Frame(box, bg=WHITE)
            row.pack(fill="x", pady=self.px(8))
            self.label(row, model["title"], 14, INK, True).pack(side="left")
            status = self.label(row, "대기 중", 13, MUTED, wrap=True)
            status.configure(anchor="e", justify="right")
            status.pack(fill="x", expand=True, padx=(self.px(10), 0))
            self.rows[model["id"]] = status
        self.line(self.body, "일시 중지 후 다시 시작하면 저장된 파일을 검증하고 이어서 설치합니다.",
                  13, MUTED, gap=12)
        self.footer("설치 진행 중", "일시 중지", self.pause)
        revision, events = self.revision, self.events

        def emit(data):
            events.put((revision, "progress", dict(data)))

        self.worker("install", self.engine.install, self.selected, emit, self.cancel)

    def progress(self, data):
        if self.closing:
            return
        done, total = data["done"], data["total"]
        percent = min(100, max(0, 100 * done / total)) if total else 0
        self.percent.configure(text=f"{int(percent)}%")
        self.meter.configure(value=percent)
        self.amount.configure(text=f"{_size(done)} / {_size(total)}   ·   검증 포함")
        self.current.configure(text=data["status"])
        self.filename.configure(text=data["file"])
        if data["id"] in self.rows:
            color = GREEN if data["status"] == "설치 완료" else ACCENT
            self.active = self.rows[data["id"]]
            self.active.configure(text=data["status"], fg=color)
            if color == GREEN:
                self.active = None
        now = time.monotonic()
        if self.samples and done < self.samples[-1][1]:
            self.samples.clear()
        self.samples.append((now, done))
        while now - self.samples[0][0] > 8:
            self.samples.popleft()
        start, before = self.samples[0]
        if now - start >= 1:
            self.rate.configure(text=f"처리 속도   {_size((done-before)/(now-start))}/s")

    def pause(self):
        self.state = "pausing"
        self.cancel.set()
        self.footer("현재 작업을 안전하게 멈추고 있습니다.", "일시 중지 중…")

    def finished(self, result):
        if isinstance(result, Exception):
            paused = isinstance(result, InterruptedError)
            self.state = "paused" if paused else "retry"
            self.heading.configure(text="설치를 일시 중지했습니다" if paused else "설치를 완료하지 못했습니다")
            self.rate.configure(text="")
            self.back.pack(side="right", before=self.summary)
            self.current.configure(text="일시 중지됨" if paused else "설치 중 오류 발생", fg=WARN if paused else ERROR)
            if self.active:
                self.active.configure(text="일시 중지" if paused else "설치 오류", fg=WARN if paused else ERROR)
            if not paused:
                self.line(self.card(), str(result), 14, ERROR)
                self.root.after_idle(lambda: self.canvas.yview_moveto(1))
            self.footer("저장된 파일을 다시 사용합니다.", "이어서 설치" if paused else "다시 시도", self.install)
            return
        self.state = "done"
        self.page(2, "설치를 완료했습니다")
        self.line(self.body, "SearXNG 검색은 별도 설치 없이 Model Desk와 함께 시작됩니다.", 14, MUTED, gap=6)
        box = self.card()
        for model in self.info["models"]:
            if model["id"] in self.selected:
                self.line(box, model["title"] + "   ·   설치 완료", 15, GREEN, True, gap=8)
                self.line(box, model["path"], 13, MUTED)
        if result:
            self.line(self.card(), "\n".join(result), 14, WARN)
        self.footer("설치 완료", "Model Desk 열기", self.launch)

    def open_log(self):
        try:
            self.engine.open_log()
        except Exception as exc:
            messagebox.showerror("설치 로그 열기", str(exc), parent=self.root)

    def launch(self):
        try:
            self.engine.launch()
        except Exception as exc:
            messagebox.showerror("Model Desk 실행", str(exc), parent=self.root)
        else:
            self.close()

    def close(self):
        if self.state in ("install", "pausing"):
            if self.state == "install" and not messagebox.askyesno(
                "설치 종료", "설치를 일시 중지하고 종료할까요?\n다음에 이어서 설치할 수 있습니다.",
                parent=self.root,
            ):
                return
            if self.state in ("install", "pausing"):
                self.closing = True
                self.pause()
                return
        self.root.after_cancel(self.poll_timer)
        if self.plan_timer is not None:
            self.root.after_cancel(self.plan_timer)
        self.root.destroy()


def run(engine, smoke=False):
    """Run on the main thread. In smoke mode check the initial view and exit."""
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.user32.SetProcessDPIAware()
    root = tk.Tk()
    try:
        view = _Window(root, engine, smoke)
        root.mainloop()
        if view.fatal is not None:
            raise view.fatal
    finally:
        try:
            root.destroy()
        except tk.TclError:
            pass
