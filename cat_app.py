"""SmashCat - a desktop cat that runs SmashFix.

Left-drag: move it.  Double-click: pause/resume.  Right-click: menu.
Tray icon (notification area): left-click shows / hides the cat, right-click is
the same menu; with the cat hidden, SmashCat runs from the tray alone.
The cat is only an icon: everything happens in your text box. It smashes its
keyboard when you smash yours, smiles when it fixed or learned something,
waves when there was nothing to do, and dozes while paused. Details go to
the log (right-click > Open log).

    pythonw cat_app.py               # normal
    pythonw cat_app.py --calibrate   # show smash stats instead of fixing
    pythonw cat_app.py --selftest 6  # dry-run, quit after 6 s, write selftest.txt
"""
import ctypes
import ctypes.wintypes as wt
import os
import queue
import random
import sys
import threading
import time
import traceback
import winreg


def _dpi_aware():
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


_dpi_aware()  # must happen before Tk creates any window

import tkinter as tk  # noqa: E402
from tkinter import messagebox, ttk  # noqa: E402

import numpy as np  # noqa: E402
from PIL import Image, ImageTk  # noqa: E402

import paths  # noqa: E402
import winio as W  # noqa: E402
from app import App, load_config, save_config  # noqa: E402

try:
    import pystray  # noqa: E402  tray icon (notification area)
except Exception:  # missing: no tray, and the cat can't be hidden
    pystray = None

APP_NAME = "SmashCat"
KEY = "#ff00fe"  # colour-keyed transparent
FRAMES = ("idle", "wave", "smash", "happy")
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
STRICTNESS = {"Relaxed (0.93)": 0.93, "Strict (0.97)": 0.97, "Very strict (0.99)": 0.99}
user32 = W.user32
user32.SetForegroundWindow.argtypes = (wt.HWND,)
user32.ShowWindow.argtypes = (wt.HWND, ctypes.c_int)
user32.SystemParametersInfoW.argtypes = (wt.UINT, wt.UINT, ctypes.c_void_p, wt.UINT)


# ------------------------------------------------------------------ helpers
def single_instance():
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateMutexW.restype = wt.HANDLE
    handle = k32.CreateMutexW(None, False, "Local\\SmashCat.singleton")
    return handle, ctypes.get_last_error() != 183  # ERROR_ALREADY_EXISTS


def startup_command():
    if paths.FROZEN:
        return f'"{sys.executable}"'
    pyw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    return f'"{pyw}" "{os.path.join(paths.SRC, "cat_app.py")}"'


def startup_enabled():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, APP_NAME)
            return True
    except OSError:
        return False


def set_startup(on):
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if on:
            winreg.SetValueEx(k, APP_NAME, 0, winreg.REG_SZ, startup_command())
        else:
            try:
                winreg.DeleteValue(k, APP_NAME)
            except OSError:
                pass


def work_area():
    r = wt.RECT()
    user32.SystemParametersInfoW(0x30, 0, ctypes.byref(r), 0)  # SPI_GETWORKAREA
    return r.left, r.top, r.right, r.bottom


def load_frames(width):
    out = {}
    for name in FRAMES:
        im = Image.open(paths.res("assets", f"cat_{name}.png")).convert("RGBA")
        a = np.array(im)
        a[a[..., 3] == 0, :3] = 0  # resample edges toward the dark outline, not the old grey
        h = round(im.height * width / im.width)
        a = np.array(Image.fromarray(a).resize((width, h), Image.LANCZOS))
        a[..., 3] = np.where(a[..., 3] >= 128, 255, 0)  # colour-key windows need hard alpha
        out[name] = Image.fromarray(a)
    return out


# ---------------------------------------------------------------------- UI
class CatUI:
    def __init__(self, calibrate=False, selftest=0):
        self.cfg = load_config()
        self.cfg.setdefault("ui", {"size": 170, "x": None, "y": None, "blink": True})
        if selftest:
            self.cfg["dry_run"] = True
        self.calibrate, self.selftest = calibrate, selftest
        self.events = queue.Queue()
        self.app = None
        self.ready = False
        self.paused = False
        self.closing = False
        self.destroyed = False
        self.state, self.state_until = "wave", time.monotonic() + 30
        self.next_blink = time.monotonic() + 4
        self.last_ext = None
        self.hidden = False  # out of the way of a full-screen app
        self.tucked = bool(self.cfg["ui"].get("tucked", False))  # user hid the cat: tray icon only
        self.settings_win = None
        self.seen = []
        self.ui_jobs = queue.Queue()  # tray clicks arrive on the tray's thread; Tk runs them here
        self.tray = None

        root = self.root = tk.Tk()
        root.withdraw()
        root.title(APP_NAME)
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        root.attributes("-transparentcolor", KEY)
        root.configure(bg=KEY)
        root.report_callback_exception = self._tk_error
        try:
            root.iconbitmap(default=paths.res("assets", "cat.ico"))
        except tk.TclError:
            pass
        self.dpi = root.winfo_fpixels("1i") / 96.0
        self.canvas = tk.Canvas(root, bg=KEY, highlightthickness=0, bd=0)
        self.canvas.pack()
        self._build(keep_corner=False)
        root.deiconify()
        root.update_idletasks()
        self.hwnd = int(root.wm_frame(), 16)
        self._toolwindow()

        c = self.canvas
        c.bind("<ButtonPress-1>", self._drag_start)
        c.bind("<B1-Motion>", self._drag_move)
        c.bind("<ButtonRelease-1>", self._drag_end)
        c.bind("<Double-Button-1>", lambda e: (self.toggle_pause(), self._restore_focus()))
        c.bind("<Button-3>", self._menu_popup)
        m = self.menu = tk.Menu(root, tearoff=0)
        m.add_command(label="Pause", command=self.toggle_pause)
        m.add_command(label="Fix text box now", command=self.fix_now)
        self.auto_var = tk.BooleanVar(value=self.cfg["auto_correct"])
        m.add_checkbutton(label="Auto-correct while typing", variable=self.auto_var, command=self.toggle_auto)
        m.add_separator()
        m.add_command(label="Settings...", command=self.open_settings)
        m.add_command(label="Open log", command=lambda: self._open(paths.user("smashfix.log")))
        self._start_tray()
        if self.tray:
            m.add_command(label="Hide cat (keep in tray)", command=self.toggle_tucked)
        m.add_separator()
        m.add_command(label="Close", command=self.close)
        if self.tucked:
            if self.tray:
                root.withdraw()
            else:
                self.tucked = False  # no tray to come back from: never hide the cat

        threading.Thread(target=self._engine, daemon=True).start()
        root.after(40, self._poll)
        root.after(200, self._watch_foreground)
        if selftest:
            root.after(int(selftest * 1000), self.close)

    # --------------------------------------------------------------- layout
    def _build(self, keep_corner=True):
        size = int(self.cfg["ui"]["size"] * self.dpi)
        imgs = load_frames(size)
        self.photos = {k: ImageTk.PhotoImage(v) for k, v in imgs.items()}
        self.cat_w, self.cat_h = imgs["idle"].size
        pad = int(6 * self.dpi)  # room for the smash shake
        self.win_w, self.win_h = self.cat_w + 2 * pad, self.cat_h
        c = self.canvas
        c.delete("all")
        c.config(width=self.win_w, height=self.win_h)
        self.cat_item = c.create_image(self.win_w // 2, 0, image=self.photos["idle"], anchor="n")
        self.shown_frame, self.shown_dx = "idle", 0
        ui = self.cfg["ui"]
        l, t, r, b = work_area()
        if keep_corner:
            x = self.root.winfo_x() + self.prev_w - self.win_w
            y = self.root.winfo_y() + self.prev_h - self.win_h
        elif ui.get("x") is not None:
            x, y = ui["x"], ui["y"]
        else:
            x, y = r - self.win_w - int(24 * self.dpi), b - self.win_h
        x = min(max(x, l - self.win_w // 2), r - self.win_w // 2)
        y = min(max(y, t), b - self.win_h // 3)
        self.root.geometry(f"{self.win_w}x{self.win_h}+{x}+{y}")
        self.prev_w, self.prev_h = self.win_w, self.win_h

    def _toolwindow(self):
        """Keep the cat out of the taskbar and Alt+Tab."""
        user32.GetWindowLongW.argtypes = (wt.HWND, ctypes.c_int)
        user32.SetWindowLongW.argtypes = (wt.HWND, ctypes.c_int, wt.LONG)
        ex = user32.GetWindowLongW(self.hwnd, -20)
        user32.SetWindowLongW(self.hwnd, -20, (ex | 0x80) & ~0x40000)  # +TOOLWINDOW -APPWINDOW

    # ------------------------------------------------------------- animation
    def set_state(self, state, seconds):
        self.state, self.state_until = state, time.monotonic() + seconds

    def _tick(self):
        now = time.monotonic()
        if self.state != "idle" and now > self.state_until:
            self.state = "idle"
        frame = self.state
        if frame == "idle":
            if self.paused:
                frame = "happy"  # dozing
            elif self.cfg["ui"].get("blink", True):
                if now > self.next_blink:
                    frame = "happy"
                    if now > self.next_blink + 0.16:
                        self.next_blink = now + random.uniform(3.5, 8.0)
        dx = 0
        if frame == "smash":
            dx = int(4 * self.dpi) * (1 if int(now * 22) % 2 else -1)
        if frame != self.shown_frame:
            self.canvas.itemconfigure(self.cat_item, image=self.photos[frame])
            self.shown_frame = frame
        if dx != self.shown_dx:
            self.canvas.move(self.cat_item, dx - self.shown_dx, 0)
            self.shown_dx = dx

    # ---------------------------------------------------------------- engine
    def _engine(self):
        try:
            self.app = App(self.cfg, calibrate=self.calibrate, events=self.events)
            self.app.run()
        except Exception as ex:
            self.events.put(("fatal", {"text": f"{type(ex).__name__}: {ex}", "tb": traceback.format_exc()}))

    def _poll(self):
        try:
            while not self.destroyed:
                kind, info = self.events.get_nowait()
                self.seen.append(kind)
                self._on_event(kind, info)
        except queue.Empty:
            pass
        try:
            while not self.destroyed:
                self.ui_jobs.get_nowait()()
        except queue.Empty:
            pass
        if not self.destroyed:
            self._tick()
            self.root.after(40, self._poll)

    def _on_event(self, kind, info):
        """The cat only animates; the engine writes the details to the log."""
        if kind == "ready":
            self.ready = True
            self.set_state("wave", 1.8)
            self._tray_refresh()
        elif kind == "smash":
            self.set_state("smash", 4.0)  # until the result arrives
        elif kind == "fixed":
            self.set_state("happy", 1.2 if info["source"] == "auto" else 1.8)
        elif kind in ("undo", "learned"):
            self.set_state("happy", 1.2)
        elif kind in ("nofix", "error"):
            self.set_state("wave", 1.4)
        elif kind == "enabled":
            self.paused = not info["on"]
            self.root.attributes("-alpha", 0.55 if self.paused else 1.0)
            self._tray_refresh()
        elif kind == "calibrate":
            self.set_state("smash", 0.6)
        elif kind == "fatal":
            self.set_state("wave", 99)
            try:
                with open(paths.user("smashfix.log"), "a", encoding="utf-8") as f:
                    f.write(info["tb"])
            except OSError:
                pass
            if not self.selftest:
                messagebox.showerror(APP_NAME, "SmashCat couldn't start:\n" + info["text"])
        elif kind == "stopped":
            self._finish()

    # ----------------------------------------------------------- foreground
    def _watch_foreground(self):
        fg = user32.GetForegroundWindow()
        ours = {self.hwnd}
        if self.settings_win is not None and self.settings_win.winfo_exists():
            ours.add(int(self.settings_win.wm_frame(), 16))
        if fg and fg not in ours and not W.is_shell_or_own(fg):  # not the taskbar / tray menu
            self.last_ext = fg
            full = W.is_fullscreen(fg)  # games / F11: get out of the way
            if self.tucked:
                pass  # the cat is hidden in the tray anyway
            elif full and not self.hidden:
                user32.ShowWindow(self.hwnd, 0)
                self.hidden = True
            elif not full and self.hidden:
                user32.ShowWindow(self.hwnd, 4)  # SW_SHOWNOACTIVATE
                self.hidden = False
        if not self.destroyed:
            self.root.after(250, self._watch_foreground)

    def _restore_focus(self):
        if self.last_ext:
            user32.SetForegroundWindow(self.last_ext)

    # ------------------------------------------------------------------ drag
    def _drag_start(self, e):
        self._drag = (e.x_root, e.y_root, self.root.winfo_x(), self.root.winfo_y(), False)

    def _drag_move(self, e):
        x0, y0, wx, wy, _ = self._drag
        if abs(e.x_root - x0) + abs(e.y_root - y0) > 3:
            self._drag = (x0, y0, wx, wy, True)
            self.root.geometry(f"+{wx + e.x_root - x0}+{wy + e.y_root - y0}")

    def _drag_end(self, e):
        if getattr(self, "_drag", None) and self._drag[4]:
            self.cfg["ui"]["x"], self.cfg["ui"]["y"] = self.root.winfo_x(), self.root.winfo_y()
            self._save_cfg()
        self._restore_focus()

    # ------------------------------------------------------------------ menu
    def _menu_popup(self, e):
        m = self.menu
        m.entryconfigure(0, label="Resume" if self.paused else "Pause",
                         state="normal" if self.ready else "disabled")
        m.entryconfigure(1, state="normal" if self.ready and not self.calibrate else "disabled")
        self.auto_var.set(self.cfg["auto_correct"])
        try:
            m.tk_popup(e.x_root, e.y_root)
        finally:
            m.grab_release()

    def toggle_pause(self):
        if self.app and self.ready:
            self.app.set_enabled(not self.app.enabled)
        if not (self.settings_win and self.settings_win.winfo_exists()):
            self.root.after(60, self._restore_focus)

    # ------------------------------------------------------------------ tray
    def _start_tray(self):
        """Tray icon in the notification area (Windows puts new ones under the ^
        hidden icons). Left-click shows / hides the cat; right-click is the menu."""
        if pystray is None:
            return
        try:
            img = Image.open(paths.res("assets", "cat.ico"))
            try:
                img.size = max(img.ico.sizes())  # biggest frame of the .ico
            except Exception:
                pass
            self.tray_img = img.convert("RGBA")
            a = np.array(self.tray_img)
            a[..., 3] = (a[..., 3] * 0.4).astype(np.uint8)  # faded while paused
            self.tray_img_paused = Image.fromarray(a)
            item, ui = pystray.MenuItem, self._ui
            menu = pystray.Menu(
                item(lambda i: "Show cat" if self.tucked else "Hide cat", ui(self.toggle_tucked), default=True),
                item(lambda i: "Resume" if self.paused else "Pause", ui(self.toggle_pause),
                     enabled=lambda i: self.ready),
                item("Fix text box now", ui(self.fix_now), enabled=lambda i: self.ready and not self.calibrate),
                item("Auto-correct while typing", ui(self._tray_toggle_auto),
                     checked=lambda i: bool(self.cfg["auto_correct"])),
                pystray.Menu.SEPARATOR,
                item("Settings...", ui(self.open_settings)),
                item("Open log", ui(lambda: self._open(paths.user("smashfix.log")))),
                pystray.Menu.SEPARATOR,
                item("Close", ui(self.close)),
            )
            self.tray = pystray.Icon(APP_NAME, self.tray_img, APP_NAME, menu)
            threading.Thread(target=self.tray.run, daemon=True).start()
        except Exception:
            self.tray = None
            self._tk_error(*sys.exc_info())

    def _ui(self, fn):
        """A tray callback: queue fn for the Tk thread (Tk is not thread-safe)."""
        return lambda: self.ui_jobs.put(fn)

    def _tray_refresh(self):
        if not self.tray:
            return
        try:
            self.tray.icon = self.tray_img_paused if self.paused else self.tray_img
            self.tray.title = f"{APP_NAME} (paused)" if self.paused else APP_NAME
            self.tray.update_menu()
        except Exception:
            pass

    def toggle_tucked(self):
        """Hide the cat (SmashCat keeps running from the tray icon) or bring it back."""
        if not self.tray:
            return
        self.tucked = not self.tucked
        self.cfg["ui"]["tucked"] = self.tucked
        self._save_cfg()
        if self.tucked:
            self.hidden = False
            self.root.withdraw()
            try:
                self.tray.notify("SmashCat is still running. Click the cat in the tray "
                                 "(under ^ hidden icons) to bring it back.", APP_NAME)
            except Exception:
                pass
        else:
            self.root.deiconify()
            self.root.attributes("-topmost", True)
            self._toolwindow()
        sv = getattr(self, "settings_vars", None)
        if sv and self.settings_win is not None and self.settings_win.winfo_exists():
            sv["show_cat"].set(not self.tucked)
        self._tray_refresh()

    def _tray_toggle_auto(self):
        self.auto_var.set(not self.cfg["auto_correct"])
        self.toggle_auto()

    def toggle_auto(self):
        on = self.auto_var.get()
        self.cfg["auto_correct"] = on
        self._save_cfg()
        if self.app:
            self.app.apply_settings(self.cfg)
            self.app.log(f"auto-correct {'on' if on else 'off'}")
        sv = getattr(self, "settings_vars", None)  # keep an open Settings window in step
        if sv and self.settings_win is not None and self.settings_win.winfo_exists():
            sv["auto"].set(on)
        self.set_state("happy" if on else "wave", 1.0)
        if not (self.settings_win and self.settings_win.winfo_exists()):
            self.root.after(60, self._restore_focus)

    def fix_now(self):
        self._restore_focus()
        self.root.after(250, lambda: self.app and self.app.jobs.put(("fix", None)))

    def _open(self, path):
        if not os.path.exists(path):
            open(path, "a", encoding="utf-8").close()
        os.startfile(path)

    def close(self):
        if self.closing:
            return
        self.closing = True
        self.set_state("wave", 5)
        if self.app and self.ready:
            self.app.stop()  # engine emits "stopped" -> _finish
            self.root.after(2500, self._finish)
        else:
            self.root.after(300, self._finish)

    def _finish(self):
        if self.selftest:
            with open(paths.user("selftest.txt"), "w", encoding="utf-8") as f:
                f.write(("ok " if "ready" in self.seen else "FAIL ") + " ".join(self.seen) + "\n")
        if self.tray:
            try:  # remove the icon now: stop() only posts a message, and we exit right after
                self.tray.visible = False
                self.tray.stop()
            except Exception:
                pass
        self.destroyed = True
        try:
            self.root.destroy()
        except tk.TclError:
            pass

    def _save_cfg(self):
        if self.selftest:
            return  # a test run forces dry_run on; never let that reach the user's config
        try:
            save_config(self.cfg)
        except OSError:
            pass

    def _tk_error(self, *args):
        try:
            with open(paths.user("smashfix.log"), "a", encoding="utf-8") as f:
                f.write("UI error: " + "".join(traceback.format_exception(*args)))
        except OSError:
            pass

    # -------------------------------------------------------------- settings
    def open_settings(self):
        if self.settings_win is not None and self.settings_win.winfo_exists():
            self.settings_win.lift()
            self.settings_win.focus_force()
            return
        cfg = self.cfg
        w = self.settings_win = tk.Toplevel(self.root)
        w.title("SmashCat settings")
        w.resizable(False, False)
        w.attributes("-topmost", True)
        try:
            w.iconbitmap(paths.res("assets", "cat.ico"))
        except tk.TclError:
            pass
        pad = dict(padx=10, pady=4)
        v = {
            "smash": tk.BooleanVar(value=cfg["smash_enabled"]),
            "auto": tk.BooleanVar(value=cfg["auto_correct"]),
            "british": tk.BooleanVar(value=cfg.get("british_spelling", False)),
            "slm": tk.BooleanVar(value=cfg["slm"]["enabled"]),
            "learn": tk.BooleanVar(value=cfg.get("learn", {}).get("enabled", True)),
            "sounds": tk.BooleanVar(value=cfg["sounds"]),
            "startup": tk.BooleanVar(value=startup_enabled()),
            "blink": tk.BooleanVar(value=cfg["ui"].get("blink", True)),
            "show_cat": tk.BooleanVar(value=not self.tucked),
            "min_keys": tk.IntVar(value=cfg["smash"]["min_keys"]),
            "min_held": tk.IntVar(value=cfg["smash"]["min_held"]),
            "window_ms": tk.IntVar(value=cfg["smash"]["window_ms"]),
            "size": tk.IntVar(value=cfg["ui"]["size"]),
        }
        self.settings_vars = v
        thr = cfg.get("modes", {}).get("auto", {}).get("threshold", 0.97)
        strict = tk.StringVar(value=min(STRICTNESS, key=lambda k: abs(STRICTNESS[k] - thr)))

        f1 = ttk.LabelFrame(w, text="Fixing")
        f1.pack(fill="x", **pad)
        ttk.Checkbutton(f1, text="Smash keys to fix the whole text box", variable=v["smash"]).pack(anchor="w", **pad)
        ttk.Checkbutton(f1, text="Auto-correct while typing", variable=v["auto"]).pack(anchor="w", **pad)
        row = ttk.Frame(f1)
        row.pack(fill="x", **pad)
        ttk.Label(row, text="Auto-correct strictness").pack(side="left")
        ttk.Combobox(row, textvariable=strict, values=list(STRICTNESS), state="readonly", width=18).pack(side="right")
        ttk.Checkbutton(f1, text="British spelling for fixes (colour, centre, realise)",
                        variable=v["british"]).pack(anchor="w", **pad)
        ttk.Checkbutton(f1, text="Use the small AI model (better fixes, ~0.3 s)", variable=v["slm"]).pack(anchor="w", **pad)
        ttk.Checkbutton(f1, text="Learn names and player ids I type in several messages",
                        variable=v["learn"]).pack(anchor="w", **pad)
        rewind = cfg["hotkeys"].get("rewind", "")
        if rewind:
            ttk.Label(f1, foreground="#555", wraplength=330, justify="left",
                      text=f"Wrong fix? Select the word and press {rewind.title()}: it goes back to "
                           f"what you typed and I learn to leave it alone. Works on any word.").pack(anchor="w", **pad)

        f2 = ttk.LabelFrame(w, text="Smash detection (lower = triggers more easily)")
        f2.pack(fill="x", **pad)
        for key, label, lo, hi, step in (("min_keys", "Different keys needed", 3, 8, 1),
                                         ("min_held", "Keys held at once", 2, 6, 1),
                                         ("window_ms", "Within milliseconds", 80, 400, 10)):
            row = ttk.Frame(f2)
            row.pack(fill="x", **pad)
            ttk.Label(row, text=label).pack(side="left")
            ttk.Spinbox(row, from_=lo, to=hi, increment=step, textvariable=v[key], width=6).pack(side="right")

        f3 = ttk.LabelFrame(w, text="Cat")
        f3.pack(fill="x", **pad)
        row = ttk.Frame(f3)
        row.pack(fill="x", **pad)
        ttk.Label(row, text="Size").pack(side="left")
        ttk.Scale(row, from_=100, to=360, variable=v["size"], orient="horizontal", length=180).pack(side="right")
        if self.tray:
            ttk.Checkbutton(f3, text="Show the cat (off: only the tray icon, under ^ hidden icons)",
                            variable=v["show_cat"]).pack(anchor="w", **pad)
        ttk.Checkbutton(f3, text="Blink now and then", variable=v["blink"]).pack(anchor="w", **pad)
        ttk.Checkbutton(f3, text="Sounds", variable=v["sounds"]).pack(anchor="w", **pad)
        ttk.Checkbutton(f3, text="Start with Windows", variable=v["startup"]).pack(anchor="w", **pad)

        row = ttk.Frame(w)
        row.pack(fill="x", padx=10, pady=(4, 10))
        ttk.Button(row, text="Word list...", command=lambda: self._open(paths.user(cfg["user_words_file"]))).pack(side="left")
        ttk.Button(row, text="Learned...", command=lambda: self._open(paths.user("word_bias.json"))).pack(side="left", padx=6)
        ttk.Button(row, text="Log", command=lambda: self._open(paths.user("smashfix.log"))).pack(side="left")

        def save():
            try:
                cfg["smash_enabled"] = v["smash"].get()
                cfg["auto_correct"] = v["auto"].get()
                cfg["british_spelling"] = v["british"].get()
                cfg["sounds"] = v["sounds"].get()
                slm_on = v["slm"].get() and not cfg["slm"]["enabled"]
                cfg["slm"]["enabled"] = v["slm"].get()
                cfg.setdefault("learn", {})["enabled"] = v["learn"].get()
                cfg["smash"].update(min_keys=int(v["min_keys"].get()), min_held=int(v["min_held"].get()),
                                    window_ms=int(v["window_ms"].get()))
                cfg.setdefault("modes", {}).setdefault("auto", {})["threshold"] = STRICTNESS[strict.get()]
                size_changed = int(v["size"].get()) != cfg["ui"]["size"]
                cfg["ui"]["size"] = int(v["size"].get())
                cfg["ui"]["blink"] = v["blink"].get()
            except (tk.TclError, ValueError):
                messagebox.showerror("SmashCat", "Please enter whole numbers.", parent=w)
                return
            if v["startup"].get() != startup_enabled():
                set_startup(v["startup"].get())
            self._save_cfg()
            if self.app:
                self.app.apply_settings(cfg)
            if size_changed:
                self._build(keep_corner=True)
            if self.tray and v["show_cat"].get() == self.tucked:
                self.toggle_tucked()
            if slm_on and self.app and self.app._slm is None:
                messagebox.showinfo(APP_NAME, "Close and reopen SmashCat to load the AI model.", parent=w)
            w.destroy()

        ttk.Button(row, text="Save", command=save).pack(side="right")
        ttk.Button(row, text="Cancel", command=w.destroy).pack(side="right", padx=6)
        w.update_idletasks()
        # next to the cat, but always fully on screen (the cat sits on the taskbar,
        # so "above the cat" used to push the Save button off the bottom)
        l, t, r, b = work_area()
        ww, wh = w.winfo_width(), w.winfo_height()
        title = int(32 * self.dpi)
        x = min(max(l, self.root.winfo_x() - ww // 2), r - ww - int(8 * self.dpi))
        y = min(max(t, self.root.winfo_y() - wh // 3), b - wh - title - int(8 * self.dpi))
        w.geometry(f"+{max(l, x)}+{max(t, y)}")
        w.focus_force()

def main():
    args = sys.argv[1:]
    selftest = float(args[args.index("--selftest") + 1]) if "--selftest" in args else 0
    handle, first = single_instance()
    if not first:
        r = tk.Tk()
        r.withdraw()
        messagebox.showinfo(APP_NAME, "SmashCat is already running (look for the cat).")
        return
    paths.ensure_user_files()
    ui = CatUI(calibrate="--calibrate" in args, selftest=selftest)
    ui.root.mainloop()
    os._exit(0)  # don't wait for the engine's daemon threads


if __name__ == "__main__":
    main()
