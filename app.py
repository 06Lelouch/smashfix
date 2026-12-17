"""SmashFix - keyboard-aware typo fixing for every Windows text box.

Smash mode : mash a cluster of keys -> the smash is erased, the whole text box
             is selected (Ctrl+A), corrected and pasted back.
Auto mode  : while you type, a word is fixed only after following words make
             the fix near-certain. Backspace right after a fix undoes it and
             the word is never touched again.
Rewind     : select a word and press the rewind hotkey (Ctrl+Alt+Z): if we changed
             it, it goes back to what you typed; either way it is learned.
Memory     : rewinds, fixes you leave standing and words you type in several
             messages (player ids, names) move a per-word keep bias (memory.py).

    python app.py                # run
    python app.py --calibrate    # only log key bursts (tune smash thresholds)
    python app.py --dry-run      # detect + log, never send keys
"""
import ctypes
import ctypes.wintypes as wt
import json
import os
import queue
import sys
import threading
import time
import traceback
import winsound
from collections import deque

import paths
import winio as W
from corrector import WORD_RE, Corrector
from detector import SmashConfig, SmashDetector
from keys import (ALT_VKS, BOUNDARY_CHARS, CTRL_VKS, MODIFIER_VKS, SHIFT_VKS, VK_BACK,
                  VK_CAPITAL, VK_RETURN, VK_RIGHT, WIN_VKS, TypingBuffer, base_char,
                  parse_hotkey, vk_to_char)
from memory import WordBias, WordMemory, plan_rewind, unknown_words_in_message

VK_Z = 0x5A
LEARN_DEFAULTS = dict(enabled=True, repeats=3, min_context=2, undo_s=10, history_minutes=30,
                      accept_after_s=120)


def deep_merge(base, over):
    out = dict(base)
    for k, v in over.items():
        out[k] = deep_merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def load_config(path=None):
    """Bundled defaults, overlaid with the user's config (or `path`)."""
    with open(paths.res("config.json"), encoding="utf-8") as f:
        cfg = json.load(f)
    over = path or paths.user("config.json")
    if os.path.exists(over) and os.path.abspath(over) != os.path.abspath(paths.res("config.json")):
        with open(over, encoding="utf-8") as f:
            cfg = deep_merge(cfg, json.load(f))
    return cfg


def save_config(cfg):
    with open(paths.user("config.json"), "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)


class Log:
    """Printing can block (console QuickEdit), so never print from the hook
    or while input is held: everything goes through this queue."""

    def __init__(self, path):
        self.q = queue.Queue()
        self.f = open(path, "a", encoding="utf-8")
        threading.Thread(target=self._run, daemon=True).start()

    def __call__(self, msg):
        self.q.put(f"{time.strftime('%H:%M:%S')} {msg}")

    def _run(self):
        while True:
            m = self.q.get()
            try:
                print(m, flush=True)
            except Exception:
                pass
            self.f.write(m + "\n")
            self.f.flush()


class App:
    def __init__(self, cfg, calibrate=False, events=None):
        paths.ensure_user_files()
        self.events = events  # queue the cat UI listens on (None = console mode)
        self.cfg = cfg
        self.calibrate = calibrate
        self.dry_run = cfg["dry_run"] or calibrate
        self.debug = cfg["debug"] or calibrate
        self.log = Log(paths.user("smashfix.log"))
        self._apply_lists(cfg)

        self.words_path = paths.user(cfg["user_words_file"])
        words = []
        if os.path.exists(self.words_path):
            with open(self.words_path, encoding="utf-8") as f:
                words = [w.strip() for w in f if w.strip() and not w.startswith("#")]
        self.corrector = None
        self._slm = None
        if not calibrate:
            t0 = time.perf_counter()
            self.corrector = Corrector(paths.res("data"), engine=cfg["engine"],
                                       modes=cfg["modes"], user_words=words)
            self.corrector.british = bool(cfg.get("british_spelling", False))
            if cfg["slm"]["enabled"]:
                # Load before the hooks go in: torch's import can hold the GIL long
                # enough that Windows would silently drop a keyboard hook.
                self._load_slm()
            self.corrector.correct("warm up the cache", "smash")
            self.log(f"model loaded in {time.perf_counter() - t0:.1f}s")

        self.detector = SmashDetector(SmashConfig.from_dict(cfg["smash"]))
        self.buf = TypingBuffer()
        self.jobs = queue.Queue()
        self.enabled = True
        self.running = True
        self.caps = W.caps_on()
        self.down_keys = set()
        self.hk_blocked = set()
        # input hold-back while we edit the text box
        self.qlock = threading.Lock()
        self.input_locked = False
        self.queued = []
        self.held_back = set()
        # smash swallow state
        self.smash_active = False
        self.smash_blocked = set()
        self.smash_last_t = self.smash_start = 0.0
        self.smash_n = 0
        self.smash_hwnd = None
        self.smash_stats = None
        # auto mode
        self.last_fix = None
        self._last_auto_key = None
        # memory: recent fixes (for the rewind hotkey / Ctrl+Z), words typed in messages,
        # and the per-word keep bias all that feedback moves
        self.history = deque(maxlen=200)  # dict(t, hwnd, old, new, used)
        self.last_smash = None
        self.memory = None if calibrate else WordMemory(paths.user("learn_pending.json"), self.lcfg["repeats"])
        self.bias = None if calibrate else WordBias(paths.user("word_bias.json"))
        if self.corrector:
            self.corrector.bias = self.bias.values
        self._kb_cb = W.HOOKPROC(self._kb_proc)
        self._ms_cb = W.HOOKPROC(self._ms_proc)
        self._ctrl_cb = W.CTRL_HANDLER(self._on_console_ctrl)

    # ===================================================== UI-facing control
    def emit(self, kind, **info):
        if self.events is not None:
            self.events.put((kind, info))

    def _apply_lists(self, cfg):
        self.acfg = cfg["auto"]
        self.blocked = {a.lower() for a in cfg["blocked_apps"]}
        self.auto_blocked = {a.lower() for a in cfg["auto_blocked_apps"]}
        self.names_apps = {a.lower() for a in cfg.get("name_heavy_apps", [])}
        self.lcfg = {**LEARN_DEFAULTS, **cfg.get("learn", {})}
        self.hotkeys = {name: parse_hotkey(spec) for name, spec in cfg["hotkeys"].items()}

    def _load_slm(self):
        try:
            if self._slm is None:
                from slm import SLMReranker
                self._slm = SLMReranker(self.cfg["slm"], self.log)
            if self.cfg["slm"]["enabled"]:  # may have been switched off while loading
                self.corrector.slm = self._slm
        except Exception as ex:  # torch/transformers missing, download failed, ...
            self.log(f"SLM unavailable ({type(ex).__name__}: {ex}); using n-gram model only")
            self.emit("warn", text="AI model unavailable, using word statistics only")

    def apply_settings(self, cfg):
        """Live-apply an edited config (called from the UI thread)."""
        self.cfg = cfg
        self._apply_lists(cfg)
        self.detector.cfg = SmashConfig.from_dict(cfg["smash"])
        if self.corrector:
            self.corrector.british = bool(cfg.get("british_spelling", False))
            for mode, over in cfg["modes"].items():
                self.corrector.modes.setdefault(mode, {}).update(over)
            if cfg["slm"]["enabled"] and self.corrector.slm is None:
                if self._slm is not None:
                    self.corrector.slm = self._slm
                else:  # loading torch with hooks live could get the hooks dropped
                    self.log("AI model switched on: restart to load it")
                    self.emit("warn", text="Restart me to load the AI model.")
            elif not cfg["slm"]["enabled"]:
                self.corrector.slm = None

    def set_enabled(self, on):
        self.enabled = on
        self.buf.reset()
        self.log("ENABLED" if on else "PAUSED")
        self.emit("enabled", on=on)

    def stop(self):
        W.user32.PostThreadMessageW(self.main_tid, W.WM_QUIT, 0, 0)

    # =============================================================== hooks
    def _mods(self):
        d = self.down_keys
        m = set()
        if d & CTRL_VKS:
            m.add("ctrl")
        if d & ALT_VKS:
            m.add("alt")
        if d & SHIFT_VKS:
            m.add("shift")
        if d & WIN_VKS:
            m.add("win")
        return frozenset(m)

    def _kb_proc(self, nCode, wParam, lParam):
        try:
            if nCode == 0 and self._on_key(W.KBDLLHOOKSTRUCT.from_address(lParam), wParam):
                return 1
        except Exception:
            self.log("hook error: " + traceback.format_exc())
        return W.user32.CallNextHookEx(None, nCode, wParam, lParam)

    def _ms_proc(self, nCode, wParam, lParam):
        if nCode == 0 and wParam in W.MOUSE_DOWN_MSGS:
            self.buf.reset()  # caret may have moved: we no longer know the text
            self.last_fix = None
        return W.user32.CallNextHookEx(None, nCode, wParam, lParam)

    def _on_key(self, kb, wParam, t=None):
        vk = kb.vkCode
        down = wParam in (W.WM_KEYDOWN, W.WM_SYSKEYDOWN)
        t = time.perf_counter() * 1000.0 if t is None else t

        if kb.flags & W.LLKHF_INJECTED:
            if kb.dwExtraInfo == W.MAGIC:
                return False
            if kb.dwExtraInfo == W.MAGIC_REPLAY:
                if down and vk not in MODIFIER_VKS:
                    self._track(vk, t, W.foreground(), self._mods(), replay=True)
                return False
            if down and vk not in MODIFIER_VKS:
                self.buf.reset()  # another program typed something: lose track
            return False

        repeat = down and vk in self.down_keys
        if down:
            self.down_keys.add(vk)
        else:
            self.down_keys.discard(vk)

        # 1. hold back the user's keys while we are editing the text box
        with self.qlock:
            if self.input_locked:
                if down:
                    self.held_back.add(vk)
                    self.queued.append((vk, kb.scanCode, kb.flags, False))
                    return True
                if vk in self.held_back:
                    self.held_back.discard(vk)
                    self.queued.append((vk, kb.scanCode, kb.flags, True))
                    return True
                return False

        # 2. swallow the rest of a detected smash
        if self.smash_active:
            self.smash_last_t = t
            if down:
                if not repeat:  # auto-repeat of a key whose real down went through: its up must too
                    self.smash_blocked.add(vk)
                return True
            if vk in self.smash_blocked:
                self.smash_blocked.discard(vk)
                return True
            return False

        # 3. hotkeys
        if not down:
            if vk in self.hk_blocked:
                self.hk_blocked.discard(vk)
                return True
            return False
        mods = self._mods()
        if vk not in MODIFIER_VKS:
            for name, hk in self.hotkeys.items():
                if hk and hk == (mods, vk):
                    if not repeat:
                        self.jobs.put((name, None))
                    self.hk_blocked.add(vk)
                    return True
        if vk in MODIFIER_VKS:
            if vk == VK_CAPITAL and not repeat:
                self.caps = not self.caps
            return False
        if not self.enabled:
            return False

        hwnd = W.foreground()
        command = bool(mods & {"ctrl", "alt", "win"})
        ch = None if command else vk_to_char(vk, "shift" in mods, self.caps)
        if vk == VK_Z and mods == {"ctrl"} and not repeat and self.last_smash:
            self.jobs.put(("ctrlz", (hwnd, self.buf.version)))  # maybe undoing our smash fix

        # 4. smash detection
        if self.cfg["smash_enabled"]:
            det = self.detector
            if self.debug and det.chain and t - det.chain[-1].t > det.cfg.chain_gap_ms and len(det.chain) >= 3:
                self.log(f"burst {det.stats()}")
            held = sum(1 for k in self.down_keys if k not in MODIFIER_VKS)
            if det.on_down(t, vk, base_char(vk), held, ch is not None):
                stats, n = det.stats(), det.produced_before_last()
                det.reset()
                if self.calibrate:
                    self.log(f"SMASH (calibrate, not acting) {stats}")
                    self.emit("calibrate", stats=stats)
                elif self._allowed(hwnd, auto=False):
                    self.smash_active = True
                    self.smash_blocked = {vk}
                    self.smash_n, self.smash_hwnd, self.smash_stats = n, hwnd, stats
                    self.smash_last_t = self.smash_start = t
                    self.buf.reset()
                    self.last_fix = None
                    self.emit("smash", stats=stats)
                    return True
                else:
                    self.log(f"smash ignored in {W.process_name(hwnd)}")

        # 5. follow the typed text for auto mode
        return self._track(vk, t, hwnd, mods, ch=ch, command=command)

    def _track(self, vk, t, hwnd, mods, ch=None, command=None, replay=False):
        if replay:
            command = bool(mods & {"ctrl", "alt", "win"})
            ch = None if command else vk_to_char(vk, "shift" in mods, self.caps)
        if vk == VK_BACK and not command:
            lf = self.last_fix
            if lf and not replay and self.buf.version == lf["version"] and t - lf["t"] < self.acfg["undo_ms"]:
                self.last_fix = None
                self.jobs.put(("undo", lf))
                return True  # this Backspace means "undo that fix"
            self.buf.backspace(t)
            return False
        if ch is None:
            if vk == VK_RETURN and not command and "shift" not in mods and self.buf.text:
                self.jobs.put(("sent", (self.buf.text, self.buf.hwnd)))  # a message went out as typed
            self.buf.reset(hwnd)  # navigation / shortcut / enter: caret may have jumped
            self.last_fix = None
            return False
        self.buf.add(ch, hwnd, t)
        if ch in BOUNDARY_CHARS and self.cfg["auto_correct"] and self.corrector:
            self.jobs.put(("auto", False))
        return False

    def _allowed(self, hwnd, auto):
        app = W.process_name(hwnd)
        if app in self.blocked or (auto and app in self.auto_blocked):
            return False
        if self.cfg["skip_fullscreen"] and W.is_fullscreen(hwnd):
            return False
        return True

    def _names(self, hwnd):
        """Chat apps / game launchers: full of player ids, keep unknown words more readily."""
        return W.process_name(hwnd) in self.names_apps

    # ======================================================== input control
    def _lock_input(self):
        with self.qlock:
            self.queued = []
            self.held_back = set()
            self.input_locked = True

    def _unlock_input(self):
        while True:
            with self.qlock:
                q, self.queued = self.queued, []
                if not q:
                    self.input_locked = False
                    self.held_back = set()
                    return
            W.send([W.key_input(vk, up=up, extra=W.MAGIC_REPLAY, scan=sc,
                                extended=bool(fl & W.LLKHF_EXTENDED)) for vk, sc, fl, up in q])
            time.sleep(0.01)

    def _wait_mods_released(self, timeout=0.6):
        end = time.perf_counter() + timeout
        while W.modifiers_down() and time.perf_counter() < end:
            time.sleep(0.01)
        return not W.modifiers_down()

    def _restore_later(self, saved, seq_after, delay=0.6):
        def run():
            if W.clip_seq() == seq_after:  # user hasn't copied anything new
                W.restore_clipboard(saved)
        threading.Timer(delay, run).start()

    def _beep(self, kind):
        if self.cfg["sounds"]:
            winsound.MessageBeep({"ok": winsound.MB_OK, "none": winsound.MB_ICONASTERISK,
                                  "err": winsound.MB_ICONHAND}[kind])

    # ============================================================= actions
    def _fix_textbox(self, n_del, hwnd, why):
        """Erase smash chars, select all, correct, paste. Called with input locked."""
        try:
            if W.foreground() != hwnd:
                self.log(f"{why}: focus changed, skipped")
                self.emit("nofix", reason="focus moved away")
                return
            if not self._wait_mods_released(1.5):
                self.log(f"{why}: modifier still held, skipped")
                self.emit("nofix", reason="a key was still held")
                return
            if self.dry_run:
                self.log(f"{why}: dry-run, would erase {n_del} chars and fix the text box")
                self.emit("nofix", reason="dry-run: not touching anything")
                return
            if n_del:
                W.tap(VK_BACK, n_del)
                time.sleep(0.04)
            saved, seq = W.save_clipboard(), W.clip_seq()
            W.ctrl("a")
            time.sleep(0.04)
            W.ctrl("c")
            if not W.wait_clip_change(seq, 0.7):
                W.tap(VK_RIGHT)
                W.restore_clipboard(saved)
                self.log(f"{why}: nothing copied (not a text box?)")
                self.emit("error", reason="couldn't read a text box here")
                self._beep("err")
                return
            text = W.get_clipboard_text() or ""
            problem = None
            if not text.strip():
                problem = "empty text box"
            elif len(text) > self.cfg["max_chars"]:
                problem = f"{len(text)} chars > max_chars"
            elif text.count("\t") >= 3 and text.count("\n") >= 2:
                problem = "looks like a table/grid"
            if problem:
                W.tap(VK_RIGHT)
                W.restore_clipboard(saved)
                self.log(f"{why}: {problem}, skipped")
                self.emit("nofix", reason=problem)
                self._beep("none")
                return
            t0 = time.perf_counter()
            # prefix_last=False: you smashed after typing, so the last word is finished
            # (treating it as unfinished let a lone "idolcon" be completed to "solving")
            new, changes, _ = self.corrector.correct(text, "smash", prefix_last=False,
                                                     names=self._names(hwnd))
            ms = (time.perf_counter() - t0) * 1000
            if not changes:
                W.tap(VK_RIGHT)
                W.restore_clipboard(saved)
                self.log(f"{why}: no confident fixes ({ms:.0f} ms)")
                self.emit("nofix", reason="looks fine to me")
                self._beep("none")
                return
            W.set_clipboard_text(new)
            seq_after = W.clip_seq()
            W.ctrl("v")
            time.sleep(0.12)
            self._restore_later(saved, seq_after)
            now = time.perf_counter() * 1000.0
            self._remember_fixes(hwnd, [(c.text, c.replacement) for c in changes], now)
            # Ctrl+Z before anything else is typed = "that fix was wrong" (see _ctrl_z)
            self.last_smash = dict(t=now, hwnd=hwnd, ver=self.buf.version, words=[c.text for c in changes])
            fixes = ", ".join(f"{c.text}->{c.replacement} ({c.posterior:.2f})" for c in changes)
            self.log(f"{why}: fixed {len(changes)} in {ms:.0f} ms: {fixes}")
            self.emit("fixed", source=why, fixes=[(c.text, c.replacement) for c in changes])
            self._beep("ok")
        finally:
            self._unlock_input()

    def _replace_before_caret(self, old, new):
        """Select `old` (the text right before the caret), verify it, paste `new`."""
        saved, seq = W.save_clipboard(), W.clip_seq()
        W.select_left(len(old))
        W.ctrl("c")
        if not W.wait_clip_change(seq, 0.5):
            W.tap(VK_RIGHT)
            W.restore_clipboard(saved)
            self.log("auto: could not read selection, skipped")
            return False
        got = (W.get_clipboard_text() or "").replace("\r\n", "\n")
        if got != old:
            W.tap(VK_RIGHT)
            W.restore_clipboard(saved)
            self.log(f"auto: text box differs from what I tracked ({got[-40:]!r} vs {old[-40:]!r}), skipped")
            return False
        W.set_clipboard_text(new)
        seq_after = W.clip_seq()
        W.ctrl("v")
        time.sleep(0.06)
        self._restore_later(saved, seq_after)
        return True

    def _auto_check(self, prefix):
        if not (self.enabled and self.cfg["auto_correct"]):
            return
        text, ver, epoch, hwnd = self.buf.snapshot()
        if not text or (ver, prefix) == self._last_auto_key:
            return
        if self.smash_active or sum(1 for k in list(self.down_keys) if k not in MODIFIER_VKS) > 1:
            return  # mid-burst (maybe a smash starting): retried by _maybe_pause_check
        self._last_auto_key = (ver, prefix)
        if not self._allowed(hwnd, auto=True):
            return
        ms = list(WORD_RE.finditer(text))
        if len(ms) < 2:
            return
        w0 = ms[max(0, len(ms) - self.acfg["window_words"])].start()
        win = text[w0:]
        in_prog = prefix and text[-1].isalnum()
        infos = self.corrector.analyze(win, "auto", prefix_last=in_prog, start_context=None,
                                       names=self._names(hwnd))
        n = len(infos)
        fixes = [i for k, i in enumerate(infos)
                 if i.changed and not i.in_progress
                 and self.acfg["min_right_context"] <= n - 1 - k <= self.acfg["max_right_context"]]
        if self.debug:
            self.log("auto: " + " ".join(f"{i.text}{'->' + i.replacement if i.changed else ''}"
                                         f"({i.posterior:.2f})" for i in infos))
        if not fixes:
            return
        start = w0 + fixes[0].start
        self._lock_input()
        try:
            if not self._wait_mods_released(0.4):
                return
            with self.buf.lock:
                cur = self.buf.text
                ok = self.buf.epoch == epoch and self.buf.hwnd == hwnd and cur.startswith(text)
            if not ok or W.foreground() != hwnd:
                return
            parts, pos = [], start
            for f in fixes:
                parts += [cur[pos:w0 + f.start], f.replacement]
                pos = w0 + f.end
            parts.append(cur[pos:])
            old, new = cur[start:], "".join(parts)
            desc = ", ".join(f"{f.text}->{f.replacement} ({f.posterior:.2f})" for f in fixes)
            if self.dry_run:
                self.log(f"auto (dry-run): would fix {desc}")
                return
            if not self._replace_before_caret(old, new):
                self.buf.reset()
                return
            with self.buf.lock:
                self.buf.text = cur[:start] + new
                self.buf.version += 1
                ver2 = self.buf.version
            now = time.perf_counter() * 1000.0
            self.last_fix = dict(start=start, old=old, new=new, version=ver2,
                                 t=now, words=[f.text.lower() for f in fixes])
            self._remember_fixes(hwnd, [(f.text, f.replacement) for f in fixes], now)
            self.log(f"auto: fixed {desc}   (Backspace now = undo)")
            self.emit("fixed", source="auto", fixes=[(f.text, f.replacement) for f in fixes])
        finally:
            self._unlock_input()

    def _undo(self, lf):
        self._lock_input()
        try:
            text, ver, _, hwnd = self.buf.snapshot()
            if ver != lf["version"] or text[lf["start"]:] != lf["new"] or W.foreground() != hwnd:
                return
            if self._replace_before_caret(lf["new"], lf["old"]):
                with self.buf.lock:
                    self.buf.text = text[:lf["start"]] + lf["old"]
                    self.buf.version += 1
                for h in self.history:
                    if h["t"] == lf["t"]:
                        h["used"] = True
                self._feedback(lf["words"], "rewind", "undone with Backspace")
                self.emit("undo", words=lf["words"])
        finally:
            self._unlock_input()

    # ============================================================== memory
    def _remember_fixes(self, hwnd, pairs, now):
        for old, new in pairs:
            self.history.append(dict(t=now, hwnd=hwnd, old=old, new=new, used=False))

    def _feedback(self, words, kind, why):
        """kind 'rewind' (strong: leave this word alone) or 'accept' (weak: that
        fix was fine). Moves each word's keep bias with a shrinking step."""
        words = list(dict.fromkeys(w.lower() for w in words if w))
        if not words or self.bias is None:
            return []
        steps = [(w, self.bias.update(w, kind)) for w in words]
        self.log(f"{kind}: " + ", ".join(f"{w} {d:+.1f} -> keep bias {self.bias.values[w]:+.1f}"
                                         for w, d in steps) + f" ({why})")
        return words

    def _judge_fixes(self):
        """A fix nobody rewound for `accept_after_s` counts as a (weak) accept."""
        if not self.history or self.bias is None:
            return
        now = time.perf_counter() * 1000.0
        age = self.lcfg["accept_after_s"] * 1000.0
        for h in self.history:
            if not h["used"] and not h.get("judged") and now - h["t"] > age:
                h["judged"] = True
                self._feedback([h["old"]], "accept", f"fix to {h['new']!r} left standing")

    def _learn_from_message(self, text, hwnd):
        """Enter sent a message as typed: count its unknown words (hashed) and
        learn the ones you have now typed in `repeats` messages."""
        if not (self.corrector and self.memory and self.lcfg["enabled"]):
            return
        if not self._allowed(hwnd, auto=True):  # never in password managers, terminals, IDEs
            return
        learned = {w for w, b in self.bias.values.items() if b > 0} if self.bias else set()
        words = unknown_words_in_message(text, self.corrector.lm.known,
                                         self.corrector.user_words | learned, self.lcfg["min_context"])
        done = self.memory.observe(words) if words else []
        if done:
            self._feedback(done, "rewind", f"typed in {self.memory.repeats} messages")
            self.emit("learned", words=done)

    def _ctrl_z(self, hwnd, ver):
        """Ctrl+Z right after a smash fix, before anything else was typed or
        clicked: the user rejected that fix. With one changed word we know which
        one was wrong and learn it; with several we can't tell, so we learn none
        (select the wrong word and use the rewind hotkey instead)."""
        ls, self.last_smash = self.last_smash, None
        if not ls or ls["hwnd"] != hwnd or ls["ver"] != ver:
            return
        if time.perf_counter() * 1000.0 - ls["t"] > self.lcfg["undo_s"] * 1000:
            return
        if len(ls["words"]) != 1:
            self.log(f"Ctrl+Z after a smash that fixed {len(ls['words'])} words: not learning any "
                     f"(select the wrong word and press {self.cfg['hotkeys'].get('rewind', 'the rewind hotkey')})")
            return
        for h in self.history:
            if h["t"] == ls["t"]:
                h["used"] = True
        self._feedback(ls["words"], "rewind", "Ctrl+Z after a smash fix")
        self.emit("learned", words=[w.lower() for w in ls["words"]])

    def _rewind_selection(self, hwnd):
        """Rewind hotkey: put the selected word(s) we changed back as typed and
        learn them. A selected word we never touched is just learned."""
        if self.calibrate or not self.corrector:
            return
        if not self._allowed(hwnd, auto=True):  # IDEs copy the whole line when nothing is selected
            self.emit("nofix", reason=f"I stay out of {W.process_name(hwnd) or 'this window'}")
            return
        self._lock_input()
        try:
            if not self._wait_mods_released(1.5) or W.foreground() != hwnd:
                self.emit("nofix", reason="a key was still held")
                return
            if self.dry_run:
                self.log("rewind: dry-run, would read the selection and put it back / learn it")
                self.emit("nofix", reason="dry-run")
                return
            saved, seq = W.save_clipboard(), W.clip_seq()
            W.ctrl("c")
            if not W.wait_clip_change(seq, 0.5):
                W.restore_clipboard(saved)
                self.log("rewind: nothing selected")
                self.emit("nofix", reason="nothing selected")
                self._beep("none")
                return
            sel = W.get_clipboard_text() or ""
            if not sel.strip() or len(sel) > 2000:
                W.restore_clipboard(saved)
                self.log("rewind: selection empty or too long, skipped")
                self.emit("nofix", reason="selection empty or too long")
                self._beep("none")
                return
            now = time.perf_counter() * 1000.0
            horizon = self.lcfg["history_minutes"] * 60000.0
            entries = [h for h in reversed(self.history)
                       if h["hwnd"] == hwnd and not h["used"] and now - h["t"] < horizon]
            new, reverted, words = plan_rewind(sel, entries, self.corrector.lm.known)
            if reverted:
                W.set_clipboard_text(new)
                seq_after = W.clip_seq()
                W.ctrl("v")  # replaces the selection
                time.sleep(0.08)
                self._restore_later(saved, seq_after)
                for h in reverted:
                    h["used"] = True
                self.log("rewind: put back " + ", ".join(f"{h['new']}->{h['old']}" for h in reverted))
            else:
                W.restore_clipboard(saved)
            self._feedback(words, "rewind", "rewind hotkey")
            self.emit("learned", words=words)
            self._beep("ok")
        finally:
            self._unlock_input()

    # ============================================================== worker
    def _worker(self):
        while self.running:
            try:
                job = self.jobs.get(timeout=0.04)
            except queue.Empty:
                job = None
            try:
                if self.smash_active:
                    self._maybe_finish_smash()
                if job:
                    self._handle(*job)
                self._maybe_pause_check()
                self._judge_fixes()
            except Exception:
                self.log("worker error: " + traceback.format_exc())
                if self.input_locked:
                    self._unlock_input()

    def _maybe_finish_smash(self):
        now = time.perf_counter() * 1000.0
        keys_down = any(k not in MODIFIER_VKS for k in list(self.down_keys))
        quiet = now - self.smash_last_t >= self.detector.cfg.quiet_ms
        if (keys_down or not quiet) and now - self.smash_start < 2500:
            return
        self._lock_input()  # take over before the smash swallow ends
        self.smash_active = False
        self.log(f"smash {self.smash_stats} -> erasing {self.smash_n} chars")
        self._fix_textbox(self.smash_n, self.smash_hwnd, "smash")

    def _maybe_pause_check(self):
        if not (self.cfg["auto_correct"] and self.corrector and self.enabled):
            return
        text = self.buf.text
        if not text:
            return
        idle = time.perf_counter() * 1000.0 - self.buf.last_t
        if text[-1].isalnum():
            if idle > self.acfg["pause_ms"]:
                self._auto_check(prefix=True)  # paused mid-word: fix earlier words
        elif idle > 150:
            self._auto_check(prefix=False)  # retry a boundary check that was deferred

    def _handle(self, kind, arg):
        if kind == "auto":
            self._auto_check(prefix=False)
        elif kind == "undo":
            self._undo(arg)
        elif kind == "rewind":
            self._rewind_selection(W.foreground())
        elif kind == "ctrlz":
            self._ctrl_z(*arg)
        elif kind == "sent":
            self._learn_from_message(*arg)
        elif kind == "fix":
            hwnd = W.foreground()
            if self.calibrate or not self.corrector:
                self.log("fix hotkey (calibrate mode: ignored)")
            elif self._allowed(hwnd, auto=False):
                self.emit("smash", stats=None)
                self._lock_input()
                self._fix_textbox(0, hwnd, "hotkey")
            else:
                self.emit("nofix", reason=f"I stay out of {W.process_name(hwnd) or 'this window'}")
        elif kind == "quit":
            self.log("quit hotkey")
            self.stop()
        elif kind == "toggle":
            self.set_enabled(not self.enabled)
            self._beep("ok" if self.enabled else "none")

    # ================================================================ main
    def _on_console_ctrl(self, event):
        W.user32.PostThreadMessageW(self.main_tid, W.WM_QUIT, 0, 0)
        return True

    def run(self):
        sys.setswitchinterval(0.002)  # hook callbacks get the GIL quickly
        self.main_tid = W.kernel32.GetCurrentThreadId()
        if W.kernel32.GetConsoleWindow():
            W.kernel32.SetConsoleCtrlHandler(self._ctrl_cb, True)
        hmod = W.kernel32.GetModuleHandleW(None)
        kh = W.user32.SetWindowsHookExW(W.WH_KEYBOARD_LL, self._kb_cb, hmod, 0)
        mh = W.user32.SetWindowsHookExW(W.WH_MOUSE_LL, self._ms_cb, hmod, 0)
        if not kh or not mh:
            raise OSError(f"could not install hooks (error {ctypes.get_last_error()})")
        worker = threading.Thread(target=self._worker, daemon=True)
        worker.start()
        c = self.cfg
        mode = "CALIBRATE (logging bursts only)" if self.calibrate else ("DRY-RUN" if self.dry_run else "live")
        self.log(f"SmashFix running [{mode}] smash={'on' if c['smash_enabled'] else 'off'} "
                 f"auto={'on' if c['auto_correct'] else 'off'} "
                 f"spelling={'british' if c.get('british_spelling') else 'american'} | fix: {c['hotkeys']['fix']} | "
                 f"pause: {c['hotkeys']['toggle']} | Ctrl+C here to quit")
        self.emit("ready")
        msg = wt.MSG()
        try:
            while W.user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                W.user32.TranslateMessage(ctypes.byref(msg))
                W.user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            self.running = False
            W.user32.UnhookWindowsHookEx(kh)
            W.user32.UnhookWindowsHookEx(mh)
            if self.input_locked:
                self._unlock_input()
            self.log("stopped")
            self.emit("stopped")
            time.sleep(0.2)


def main():
    args = sys.argv[1:]
    cfg_path = None
    if "--config" in args:
        cfg_path = args[args.index("--config") + 1]
    cfg = load_config(cfg_path)
    if "--dry-run" in args:
        cfg["dry_run"] = True
    if "--debug" in args:
        cfg["debug"] = True
    if "--no-auto" in args:
        cfg["auto_correct"] = False
    App(cfg, calibrate="--calibrate" in args).run()


if __name__ == "__main__":
    main()
