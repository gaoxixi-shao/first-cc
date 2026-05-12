import os
import sys
import tempfile
import tkinter as tk
from tkinter import messagebox
import threading
import time
import json
from datetime import datetime
from pathlib import Path
import platform


def _app_base_dir() -> Path:
    """Directory containing pomodoro.py, or PyInstaller one-file temp (_MEIPASS)."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS)
    return Path(__file__).resolve().parent

# --- Configuration ---
CONFIG_FILE = Path.home() / ".pomodoro_config.json"
DEFAULT_CONFIG = {
    "work_min": 25,
    "short_break_min": 5,
    "long_break_min": 15,
    "long_break_interval": 4,
}

# 浅色 UI 配色（温暖 · 柔和）：主色 / 背景 / 辅助 / 浅辅助 / 高亮 / 弱化 / 文本 / 分割线
THEME = {
    "bg": "#F7F2EC",
    "fg": "#6F655E",
    "muted": "#9A928A",
    "muted_light": "#B5ADA5",
    "accent": "#C65A4A",
    "accent2": "#D97860",
    "accent3": "#6F655E",
    "card_bg": "#EAE3DB",
    "border": "#E5E0DA",
    "aux": "#EAE3DB",
    "highlight": "#F8DCCF",
    "weak": "#D9D2CC",
    "accent_pressed": "#B04A3A",
    "font": ("Segoe UI", 10),
    "font_large": ("Segoe UI", 72, "bold"),
    "font_medium": ("Segoe UI", 16),
    "font_small": ("Segoe UI", 9),
}


def _find_app_icon_png(base: Path) -> Path | None:
    for name in ("app_icon.png", "tomato.png"):
        p = base / "assets" / name
        if p.is_file():
            return p
    return None


def _square_crop_resize_pil(im, size: int):
    from PIL import Image

    im = im.convert("RGBA")
    w, h = im.size
    s = min(w, h)
    left = (w - s) // 2
    top = (h - s) // 2
    im = im.crop((left, top, left + s, top + s))
    resample = getattr(Image, "Resampling", Image).LANCZOS
    return im.resize((size, size), resample)


def _build_cached_windows_ico(png_path: Path) -> Path | None:
    """Write a multi-size .ico for wm_iconbitmap (taskbar). Requires Pillow."""
    try:
        from PIL import Image
    except ImportError:
        return None
    try:
        im = Image.open(png_path).convert("RGBA")
        im = _square_crop_resize_pil(im, 256)
        cache_dir = Path(os.environ.get("LOCALAPPDATA", tempfile.gettempdir())) / "PomodoroClock"
        cache_dir.mkdir(parents=True, exist_ok=True)
        ico_path = cache_dir / "app.ico"
        sizes = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (256, 256)]
        try:
            im.save(ico_path, format="ICO", sizes=sizes)
        except Exception:
            im.save(ico_path, format="ICO", sizes=[(32, 32), (256, 256)])
        return ico_path
    except Exception:
        return None


class Settings:
    def __init__(self):
        self.data = dict(DEFAULT_CONFIG)
        self.load()

    def load(self):
        if CONFIG_FILE.exists():
            try:
                saved = json.loads(CONFIG_FILE.read_text())
                self.data.update(saved)
            except Exception:
                pass

    def save(self):
        CONFIG_FILE.write_text(json.dumps(self.data, indent=2))

    def __getitem__(self, key):
        return self.data[key]

    def __setitem__(self, key, value):
        self.data[key] = value
        self.save()


class PomodoroApp:
    PHASES = ("work", "short_break", "long_break")
    PHASE_LABELS = {"work": "专注", "short_break": "短休息", "long_break": "长休息"}
    PHASE_COLORS = {"work": THEME["accent"], "short_break": THEME["accent2"],
                    "long_break": THEME["accent3"]}
    PHASE_ICONS = {"work": "🍅", "short_break": "☕", "long_break": "🎉"}

    def __init__(self, root):
        self.root = root
        self.settings = Settings()

        self.root.title("番茄时钟")
        self.root.geometry("480x640+400+100")
        self.root.configure(bg=THEME["bg"])
        self.root.resizable(False, False)

        self._brand_photo = None
        self._drag_start_x = self._drag_start_y = None
        self._win_start_x = self._win_start_y = None

        self._load_brand_image()

        # state
        self.phase = "work"
        self.running = False
        self.paused = False
        self.session_count = 0  # completed pomodoros in current cycle
        self.total_today = self.load_today_count()
        self.seconds_left = self.settings["work_min"] * 60
        self.start_time = None
        self.elapsed_before_pause = 0
        self.timer_id = None
        self.auto_start_break = tk.BooleanVar(value=False)

        self.build_ui()
        self._apply_custom_chrome()
        self._fit_window_size()
        self.update_display()
        self.update_phase_indicators()

        # handle window close
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

    def _load_brand_image(self):
        """Header + iconphoto: Pillow square-crop from app_icon.png; else tk.PhotoImage fallback."""
        base = _app_base_dir()
        path = _find_app_icon_png(base)
        if not path:
            return
        try:
            from PIL import Image, ImageTk

            im = Image.open(path)
            im = _square_crop_resize_pil(im, 64)
            self._brand_photo = ImageTk.PhotoImage(im, master=self.root)
        except Exception:
            try:
                img = tk.PhotoImage(file=str(path))
                while max(img.width(), img.height()) > 36:
                    img = img.subsample(2, 2)
                self._brand_photo = img
            except tk.TclError:
                self._brand_photo = None

    def _fit_window_size(self):
        """Fixed width; height follows content so bottom panels are not clipped."""
        self.root.update_idletasks()
        w = 480
        h = self.root.winfo_reqheight() + 24
        h = max(h, 560)
        sh = self.root.winfo_screenheight()
        sw = self.root.winfo_screenwidth()
        h = min(h, sh - 48)
        if self.root.winfo_ismapped():
            x = max(0, min(self.root.winfo_x(), sw - w))
            y = max(0, min(self.root.winfo_y(), sh - h - 8))
        else:
            x = max((sw - w) // 2, 0)
            y = max((sh - h) // 2, 0)
        self.root.geometry(f"{w}x{int(h)}+{x}+{y}")

    def _apply_custom_chrome(self):
        """Remove native title bar (white strip on Windows) + window/taskbar branding."""
        if self._brand_photo is not None:
            try:
                self.root.iconphoto(True, self._brand_photo)
            except tk.TclError:
                pass

        if platform.system() == "Windows":
            self.root.overrideredirect(True)
            for w in self._header_drag_widgets:
                w.bind("<ButtonPress-1>", self._drag_start)
                w.bind("<B1-Motion>", self._drag_motion)
                w.bind("<ButtonRelease-1>", self._drag_end)
            self.root.after(80, self._apply_windows_taskbar_icon)

    def _apply_windows_taskbar_icon(self):
        """wm_iconbitmap(.ico) fixes taskbar icon on Windows; must run after window exists."""
        if platform.system() != "Windows":
            return
        png = _find_app_icon_png(_app_base_dir())
        if not png:
            return
        ico = _build_cached_windows_ico(png)
        if not ico or not ico.is_file():
            return
        try:
            self.root.wm_iconbitmap(default=str(ico))
        except tk.TclError:
            pass

    def _drag_start(self, event):
        self._drag_start_x = event.x_root
        self._drag_start_y = event.y_root
        self._win_start_x = self.root.winfo_x()
        self._win_start_y = self.root.winfo_y()

    def _drag_motion(self, event):
        if self._drag_start_x is None:
            return
        dx = event.x_root - self._drag_start_x
        dy = event.y_root - self._drag_start_y
        self.root.geometry(f"+{self._win_start_x + dx}+{self._win_start_y + dy}")

    def _drag_end(self, _event):
        self._drag_start_x = None

    def _minimize_window(self):
        if platform.system() == "Windows":
            try:
                import ctypes

                u = ctypes.windll.user32
                SW_MINIMIZE = 6
                WM_SYSCOMMAND = 0x0112
                SC_MINIMIZE = 0xF020
                hwnd = int(self.root.winfo_id())
                u.PostMessageW(hwnd, WM_SYSCOMMAND, SC_MINIMIZE, 0)
                u.ShowWindow(hwnd, SW_MINIMIZE)
                return
            except Exception:
                pass
        try:
            self.root.wm_state("iconic")
        except tk.TclError:
            try:
                self.root.iconify()
            except tk.TclError:
                pass

    # ── data persistence ──────────────────────────────────
    def load_today_count(self):
        today = datetime.now().strftime("%Y-%m-%d")
        f = Path.home() / ".pomodoro_log.json"
        if f.exists():
            try:
                data = json.loads(f.read_text())
                return data.get(today, 0)
            except Exception:
                pass
        return 0

    def save_today_count(self):
        today = datetime.now().strftime("%Y-%m-%d")
        f = Path.home() / ".pomodoro_log.json"
        data = {}
        if f.exists():
            try:
                data = json.loads(f.read_text())
            except Exception:
                pass
        data[today] = self.total_today
        # keep only last 365 days
        keys = sorted(data.keys())
        for k in keys[:-365]:
            del data[k]
        f.write_text(json.dumps(data, indent=2))

    # ── UI builder ────────────────────────────────────────
    def build_ui(self):
        # header (also used as drag region when frameless on Windows)
        self.header = tk.Frame(self.root, bg=THEME["bg"], height=60)
        self.header.pack(fill="x", padx=20, pady=(12, 0))
        self.header.pack_propagate(False)

        self._header_drag_widgets = [self.header]

        title_row = tk.Frame(self.header, bg=THEME["bg"], cursor="hand2")
        title_row.pack(side="left")
        self._header_drag_widgets.append(title_row)

        if self._brand_photo is not None:
            self.header_icon_lbl = tk.Label(
                title_row, image=self._brand_photo, bg=THEME["bg"], cursor="hand2")
            self.header_icon_lbl.pack(side="left", padx=(0, 6))
            self._header_drag_widgets.append(self.header_icon_lbl)

        self.header_title_lbl = tk.Label(
            title_row, text="番茄时钟", font=("Segoe UI", 18, "bold"),
            bg=THEME["bg"], fg=THEME["fg"], cursor="hand2")
        self.header_title_lbl.pack(side="left")
        self._header_drag_widgets.append(self.header_title_lbl)

        btn_font = ("Segoe UI", 14)
        hdr_btn = {
            "font": btn_font,
            "bg": THEME["bg"],
            "fg": THEME["muted_light"],
            "activebackground": THEME["aux"],
            "activeforeground": THEME["fg"],
            "relief": "flat",
            "bd": 0,
            "highlightthickness": 0,
            "cursor": "hand2",
            "takefocus": 0,
        }
        # pack side=right: first packed = rightmost → [ − ][ ✕ ]
        close_btn = tk.Button(self.header, text="✕", command=self.on_close, **hdr_btn)
        close_btn.pack(side="right", padx=(6, 0))

        min_btn = tk.Button(self.header, text="−", command=self._minimize_window, **hdr_btn)
        min_btn.pack(side="right")

        # ── phase selector ────────────────────────────────
        phase_frame = tk.Frame(self.root, bg=THEME["bg"])
        phase_frame.pack(pady=(10, 0))

        self.phase_btns = {}
        for pid in self.PHASES:
            label = self.PHASE_LABELS[pid]
            btn = tk.Label(phase_frame, text=label, font=THEME["font"],
                           bg=THEME["bg"], fg=THEME["muted"], padx=16, pady=6,
                           cursor="hand2")
            btn.pack(side="left", padx=4)
            btn.bind("<Button-1>", lambda e, p=pid: self.select_phase(p))
            btn.bind("<Enter>", lambda e, b=btn: b.config(fg=THEME["fg"]) if not self.running else None)
            btn.bind("<Leave>", lambda e, b=btn, p=pid: b.config(fg=self.get_phase_color(p)
                      if self.phase == p and not self.running else THEME["muted"]))
            self.phase_btns[pid] = btn

        # ── card ──────────────────────────────────────────
        card = tk.Frame(self.root, bg=THEME["card_bg"], bd=0, highlightthickness=0)
        # Do not expand=True: it steals all vertical space and clips the settings panel.
        card.pack(padx=24, pady=(16, 0), fill="x")

        card_inner = tk.Frame(card, bg=THEME["card_bg"])
        card_inner.pack(expand=True, fill="both", padx=20, pady=10)

        # icon + timer
        self.icon_label = tk.Label(card_inner, text="🍅", font=("Segoe UI", 36),
                                   bg=THEME["card_bg"], fg=THEME["fg"])
        self.icon_label.pack(pady=(10, 0))

        self.timer_label = tk.Label(card_inner, text="25:00",
                                    font=THEME["font_large"],
                                    bg=THEME["card_bg"], fg=THEME["fg"])
        self.timer_label.pack(pady=(0, 5))

        self.phase_label = tk.Label(card_inner, text="专注时间",
                                    font=THEME["font_medium"],
                                    bg=THEME["card_bg"], fg=THEME["accent"])
        self.phase_label.pack()

        # session progress
        self.progress_frame = tk.Frame(card_inner, bg=THEME["card_bg"])
        self.progress_frame.pack(pady=(12, 0))
        self.progress_dots = []
        for i in range(self.settings["long_break_interval"]):
            dot = tk.Label(self.progress_frame, text="●", font=("Segoe UI", 10),
                           bg=THEME["card_bg"], fg=THEME["border"])
            dot.pack(side="left", padx=4)
            self.progress_dots.append(dot)

        # progress bar
        self.progress_canvas = tk.Canvas(card_inner, height=4,
                                         bg=THEME["border"],
                                         highlightthickness=0)
        self.progress_canvas.pack(fill="x", padx=20, pady=(12, 0))
        self.progress_bar = self.progress_canvas.create_rectangle(
            0, 0, 0, 4, fill=THEME["accent"], width=0)

        # ── controls ──────────────────────────────────────
        controls = tk.Frame(self.root, bg=THEME["bg"])
        controls.pack(pady=(20, 10))

        btn_cfg = {
            "font": ("Segoe UI", 11, "bold"),
            "bd": 0,
            "cursor": "hand2",
            "width": 10,
            "height": 1,
        }

        self.start_btn = tk.Button(controls, text="▶ 开始", bg=THEME["accent"],
                                   fg="white", activebackground=THEME["accent_pressed"],
                                   activeforeground="white",
                                   command=self.toggle_timer, **btn_cfg)
        self.start_btn.pack(side="left", padx=5)

        self.reset_btn = tk.Button(controls, text="↺ 重置", bg=THEME["aux"],
                                   fg=THEME["fg"], activebackground=THEME["weak"],
                                   activeforeground=THEME["fg"],
                                   command=self.reset_timer, **btn_cfg)
        self.reset_btn.pack(side="left", padx=5)

        self.skip_btn = tk.Button(controls, text="⏭ 跳过", bg=THEME["aux"],
                                  fg=THEME["fg"], activebackground=THEME["weak"],
                                  activeforeground=THEME["fg"],
                                  command=self.skip_phase, **btn_cfg)
        self.skip_btn.pack(side="left", padx=5)

        # ── stats ─────────────────────────────────────────
        stats_frame = tk.Frame(self.root, bg=THEME["bg"])
        stats_frame.pack(fill="x", padx=24, pady=(0, 10))

        sep = tk.Frame(stats_frame, height=1, bg=THEME["border"], highlightthickness=0)
        sep.pack(fill="x", pady=(0, 10))

        stats_inner = tk.Frame(stats_frame, bg=THEME["bg"])
        stats_inner.pack()

        self.today_label = tk.Label(stats_inner, text=f"今日完成: {self.total_today} 个",
                                    font=THEME["font"], bg=THEME["bg"], fg=THEME["muted"])
        self.today_label.pack(side="left", padx=15)

        self.cycle_label = tk.Label(stats_inner, text=f"本轮: {self.session_count} 个",
                                    font=THEME["font"], bg=THEME["bg"], fg=THEME["muted"])
        self.cycle_label.pack(side="left", padx=15)

        # ── settings ──────────────────────────────────────
        self.settings_frame = tk.Frame(self.root, bg=THEME["bg"])
        self.settings_frame.pack(fill="x", padx=24, pady=(0, 16))

        settings_top = tk.Frame(self.settings_frame, bg=THEME["bg"])
        settings_top.pack(fill="x")

        self.toggle_btn = tk.Label(settings_top, text="⚙ 设置",
                                   font=THEME["font_small"],
                                   bg=THEME["bg"], fg=THEME["muted_light"], cursor="hand2")
        self.toggle_btn.pack(side="left")
        self.toggle_btn.bind("<Button-1>", lambda e: self.toggle_settings())
        self.toggle_btn.bind("<Enter>", lambda e: self.toggle_btn.config(fg=THEME["fg"]))
        self.toggle_btn.bind("<Leave>", lambda e: self.toggle_btn.config(fg=THEME["muted_light"]))

        auto_cb = tk.Checkbutton(settings_top, text="自动开始休息",
                                 variable=self.auto_start_break,
                                 font=THEME["font_small"],
                                 bg=THEME["bg"], fg=THEME["muted_light"],
                                 selectcolor=THEME["card_bg"],
                                 activebackground=THEME["bg"],
                                 activeforeground=THEME["muted_light"],
                                 highlightthickness=0,
                                 bd=0)
        auto_cb.pack(side="right")

        # Panel lives inside settings_frame so it stays below the toggle row and visible.
        self.settings_panel = tk.Frame(self.settings_frame, bg=THEME["card_bg"],
                                       bd=0, highlightthickness=0)
        self.settings_visible = False

        # ── notification support ─────────────────────────
        try:
            self.has_notification = platform.system() == "Windows"
            if self.has_notification:
                from plyer import notification as plyer_notification
                self.notifier = plyer_notification
            else:
                self.notifier = None
        except Exception:
            try:
                # fallback: use ctypes to call Win32 API directly
                if platform.system() == "Windows":
                    import ctypes
                    self.notifier = "win32"
                else:
                    self.notifier = None
            except Exception:
                self.notifier = None

    # ── settings panel ────────────────────────────────────
    def toggle_settings(self):
        if self.settings_visible:
            self.settings_panel.pack_forget()
            self.settings_visible = False
            self.toggle_btn.config(text="⚙ 设置")
        else:
            self.build_settings_panel()
            self.settings_panel.pack(fill="x", pady=(10, 0))
            self.settings_visible = True
            self.toggle_btn.config(text="✕ 关闭")
        self._fit_window_size()

    def build_settings_panel(self):
        for w in self.settings_panel.winfo_children():
            w.destroy()

        labels = [("work_min", "专注（分钟）"),
                  ("short_break_min", "短休息（分钟）"),
                  ("long_break_min", "长休息（分钟）"),
                  ("long_break_interval", "长休息间隔（轮数）")]
        self.setting_vars = {}

        for key, label in labels:
            row = tk.Frame(self.settings_panel, bg=THEME["card_bg"])
            row.pack(fill="x", padx=15, pady=5)

            tk.Label(row, text=label, font=THEME["font"],
                     bg=THEME["card_bg"], fg=THEME["fg"]).pack(side="left")

            var = tk.StringVar(value=str(self.settings[key]))
            self.setting_vars[key] = var
            entry = tk.Spinbox(row, from_=1, to=120, textvariable=var,
                               width=5, font=THEME["font"],
                               bg=THEME["bg"], fg=THEME["fg"],
                               buttonbackground=THEME["weak"],
                               relief="flat", bd=1,
                               highlightthickness=0,
                               command=lambda k=key: self.apply_setting(k))
            entry.pack(side="right")
            entry.bind("<FocusOut>", lambda e, k=key: self.apply_setting(k))
            entry.bind("<Return>", lambda e, k=key: self.apply_setting(k))

        sep = tk.Frame(self.settings_panel, height=1, bg=THEME["border"],
                       highlightthickness=0)
        sep.pack(fill="x", padx=15, pady=8)

        reset_stats_btn = tk.Button(self.settings_panel,
                                    text="重置今日统计",
                                    font=THEME["font_small"],
                                    bg=THEME["aux"], fg=THEME["fg"],
                                    activebackground=THEME["weak"],
                                    activeforeground=THEME["fg"],
                                    bd=0, cursor="hand2",
                                    command=self.reset_stats)
        reset_stats_btn.pack(pady=(0, 10))

    def apply_setting(self, key):
        try:
            val = int(self.setting_vars[key].get())
            if val < 1:
                val = 1
            if key == "long_break_interval" and val < 1:
                val = 1
            self.settings[key] = val
            if not self.running:
                self.reset_timer()
        except ValueError:
            self.setting_vars[key].set(str(self.settings[key]))

    def reset_stats(self):
        if messagebox.askyesno("确认", "确定要重置今日统计吗？", parent=self.root):
            self.total_today = 0
            self.session_count = 0
            self.save_today_count()
            self.update_stats_display()
            self.update_progress_dots()

    # ── phase management ──────────────────────────────────
    def select_phase(self, pid):
        if self.running:
            return
        self.phase = pid
        self.seconds_left = self.get_phase_duration() * 60
        self.paused = False
        self.running = False
        self.start_btn.config(
            text="▶ 开始",
            bg=THEME["accent"],
            fg="white",
            activebackground=THEME["accent_pressed"],
            activeforeground="white",
        )
        self.update_display()
        self.update_phase_indicators()
        self.update_progress_bar()

    def get_phase_duration(self):
        if self.phase == "work":
            return self.settings["work_min"]
        elif self.phase == "short_break":
            return self.settings["short_break_min"]
        else:
            return self.settings["long_break_min"]

    def get_phase_color(self, pid):
        return self.PHASE_COLORS.get(pid, THEME["accent"])

    def update_phase_indicators(self):
        for pid, btn in self.phase_btns.items():
            if pid == self.phase:
                btn.config(fg=self.PHASE_COLORS[pid],
                           font=("Segoe UI", 10, "bold"))
            else:
                btn.config(fg=THEME["muted"], font=THEME["font"])

    def update_progress_dots(self):
        # make sure dots list matches current interval setting
        while len(self.progress_dots) < self.settings["long_break_interval"]:
            dot = tk.Label(self.progress_frame, text="●", font=("Segoe UI", 10),
                           bg=THEME["card_bg"], fg=THEME["border"])
            dot.pack(side="left", padx=4)
            self.progress_dots.append(dot)
        while len(self.progress_dots) > self.settings["long_break_interval"]:
            self.progress_dots[-1].destroy()
            self.progress_dots.pop()
        for i, dot in enumerate(self.progress_dots):
            if i < self.session_count % self.settings["long_break_interval"]:
                dot.config(fg=THEME["accent"])
            else:
                dot.config(fg=THEME["border"])

    # ── timer logic ──────────────────────────────────────
    def toggle_timer(self):
        if self.running:
            self.pause_timer()
        else:
            self.start_timer()

    def start_timer(self):
        self.running = True
        self.paused = False
        self.start_btn.config(
            text="⏸ 暂停",
            bg=THEME["highlight"],
            fg=THEME["fg"],
            activebackground=THEME["weak"],
            activeforeground=THEME["fg"],
        )
        self.start_time = time.time()
        if self.elapsed_before_pause > 0:
            self.start_time -= self.elapsed_before_pause
            self.elapsed_before_pause = 0
        self.tick()

    def pause_timer(self):
        if not self.running:
            return
        self.paused = True
        self.running = False
        if self.timer_id:
            self.root.after_cancel(self.timer_id)
            self.timer_id = None
        self.elapsed_before_pause = time.time() - self.start_time
        self.start_btn.config(
            text="▶ 继续",
            bg=THEME["accent"],
            fg="white",
            activebackground=THEME["accent_pressed"],
            activeforeground="white",
        )

    def reset_timer(self):
        if self.timer_id:
            self.root.after_cancel(self.timer_id)
            self.timer_id = None
        self.running = False
        self.paused = False
        self.elapsed_before_pause = 0
        self.seconds_left = self.get_phase_duration() * 60
        self.start_btn.config(
            text="▶ 开始",
            bg=THEME["accent"],
            fg="white",
            activebackground=THEME["accent_pressed"],
            activeforeground="white",
        )
        self.update_display()
        self.update_progress_bar()

    def skip_phase(self):
        if self.timer_id:
            self.root.after_cancel(self.timer_id)
            self.timer_id = None
        self.running = False
        self.paused = False
        self.elapsed_before_pause = 0
        self.handle_phase_complete(skip=True)

    def tick(self):
        if not self.running:
            return
        now = time.time()
        elapsed = now - self.start_time
        total = self.get_phase_duration() * 60
        remaining = total - elapsed

        if remaining <= 0:
            self.seconds_left = 0
            self.update_display()
            self.update_progress_bar()
            self.running = False
            self.start_btn.config(
                text="▶ 开始",
                bg=THEME["accent"],
                fg="white",
                activebackground=THEME["accent_pressed"],
                activeforeground="white",
            )
            self.handle_phase_complete()
            return

        self.seconds_left = int(remaining)
        self.update_display()
        self.update_progress_bar()
        self.timer_id = self.root.after(200, self.tick)

    def handle_phase_complete(self, skip=False):
        """Called when timer completes or user skips."""
        if self.phase == "work" and not skip:
            self.session_count += 1
            self.total_today += 1
            self.save_today_count()
            self.update_stats_display()
            self.update_progress_dots()
            self.show_notification("🍅 专注完成！", "太棒了！休息一下吧。")

            # decide next phase
            if self.session_count % self.settings["long_break_interval"] == 0:
                next_phase = "long_break"
            else:
                next_phase = "short_break"

            if self.auto_start_break.get():
                self.phase = next_phase
                self.seconds_left = self.get_phase_duration() * 60
                self.update_phase_indicators()
                self.update_display()
                self.start_timer()
            else:
                self.phase = next_phase
                self.seconds_left = self.get_phase_duration() * 60
                self.update_phase_indicators()
                self.update_display()
        elif self.phase != "work":
            if not skip:
                self.show_notification(
                    f"{self.PHASE_ICONS[self.phase]} 休息结束",
                    "准备开始下一个番茄吧！")
            self.phase = "work"
            self.seconds_left = self.settings["work_min"] * 60
            self.update_phase_indicators()
            self.update_display()
        else:
            # skipped a work phase, reset
            self.phase = "work"
            self.seconds_left = self.settings["work_min"] * 60
            self.update_phase_indicators()
            self.update_display()

        self.update_progress_bar()

    # ── display ──────────────────────────────────────────
    def update_display(self):
        mins = self.seconds_left // 60
        secs = self.seconds_left % 60
        self.timer_label.config(text=f"{mins:02d}:{secs:02d}")

        phase_text = self.PHASE_LABELS.get(self.phase, "")
        color = self.PHASE_COLORS.get(self.phase, THEME["accent"])
        icon = self.PHASE_ICONS.get(self.phase, "🍅")
        self.icon_label.config(text=icon)
        self.phase_label.config(text=phase_text, fg=color)

        # Update window title
        status = f"{'⏸ ' if self.paused else ''}{mins:02d}:{secs:02d} - {phase_text}"
        self.root.title(f"{status} 🍅")

        # Progress bar color
        self.progress_canvas.itemconfig(self.progress_bar, fill=color)

    def update_progress_bar(self):
        total = self.get_phase_duration() * 60
        if total > 0:
            pct = 1 - (self.seconds_left / total)
            width = int((self.progress_canvas.winfo_width() or 400) * pct)
            self.progress_canvas.coords(self.progress_bar, 0, 0, width, 4)

    def update_stats_display(self):
        self.today_label.config(text=f"今日完成: {self.total_today} 个")
        self.cycle_label.config(text=f"本轮: {self.session_count} 个")

    # ── notifications ─────────────────────────────────────
    def show_notification(self, title, message):
        def notify():
            try:
                if hasattr(self, 'notifier'):
                    if self.notifier == "win32":
                        import ctypes
                        ctypes.windll.user32.MessageBoxW(0, message, title, 0x40 | 0x1000)
                    elif self.notifier:
                        self.notifier.notify(title=title, message=message, timeout=5)
            except Exception:
                pass
        threading.Thread(target=notify, daemon=True).start()

    # ── close handler ─────────────────────────────────────
    def on_close(self):
        if self.running:
            if not messagebox.askokcancel("确认退出",
                                          "计时器正在运行，确定要退出吗？",
                                          parent=self.root):
                return
        if self.timer_id:
            self.root.after_cancel(self.timer_id)
        self.root.destroy()


def main():
    if platform.system() == "Windows":
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
                "FirstCC.PomodoroClock.1.0"
            )
        except Exception:
            pass
    root = tk.Tk()
    app = PomodoroApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
