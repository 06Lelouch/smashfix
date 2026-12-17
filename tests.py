"""Offline tests: synthetic key timelines through the real hook logic, and the
corrector on known cases. Nothing is sent to other windows (dry-run).

    python tests.py
"""
import os
import sys
import tempfile
import time

import winio as W
from app import App, load_config
from keys import VK_CHARS, VK_RETURN
from memory import WordBias, WordMemory, plan_rewind, unknown_words_in_message

TMP = tempfile.mkdtemp(prefix="smashfix_tests_")

failures = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{detail}]" if detail and not cond else ""))
    if not cond:
        failures.append(name)


CHAR_VK = {n: vk for vk, (n, _) in VK_CHARS.items() if not 0x60 <= vk <= 0x6F}


def typing(text, start, interval, hold):
    ev = []
    for i, ch in enumerate(text):
        t = start + i * interval
        ev += [(t, CHAR_VK[ch], True), (t + hold, CHAR_VK[ch], False)]
    return sorted(ev, key=lambda e: e[0])


def feed(app, events):
    """Returns list of (t, vk, down, blocked)."""
    out = []
    for t, vk, down in events:
        kb = W.KBDLLHOOKSTRUCT(vkCode=vk, scanCode=0, flags=0, time=0, dwExtraInfo=0)
        blocked = app._on_key(kb, W.WM_KEYDOWN if down else W.WM_KEYUP, t)
        out.append((t, vk, down, blocked))
    return out


def make_app(**over):
    cfg = load_config(None)
    cfg.update(dry_run=True, sounds=False, **over)
    app = App(cfg)
    logs = []
    app.log = logs.append
    app._allowed = lambda hwnd, auto: True
    # never touch the real word list / memory
    app.words_path = os.path.join(TMP, f"words_{id(app)}.txt")
    app.memory = WordMemory(os.path.join(TMP, f"pending_{id(app)}.json"), 3)
    app.bias = WordBias(os.path.join(TMP, f"bias_{id(app)}.json"))
    app.corrector.bias = app.bias.values
    return app, logs


def drain(app):
    while not app.jobs.empty():
        app._handle(*app.jobs.get_nowait())


app, logs = make_app()
c = app.corrector

# ---------------------------------------------------------------- corrector
cases_fix = {
    "gir ecsdnole": "for example",
    "tge quick brown fox jumos over the lazy dog": "the quick brown fox jumps over the lazy dog",
    "I'll sned you tge file tomorrow": "I'll send you the file tomorrow",
}
for src, want in cases_fix.items():
    got = c.correct(src, "smash")[0]
    check(f"smash fixes {src!r}", got == want, got)

clean = [
    "I installed pytorch and ollama on my laptop yesterday.",
    "Push the branch to github and open a pull request.",
    "lol that meme was so good, btw are you coming tonight?",
    "The quick brown fox jumps over the lazy dog.",
    "Let's sync tomorrow morning to go over the roadmap with Priya.",
]
for s in clean:
    for mode in ("smash", "auto"):
        got = c.correct(s, mode, prefix_last=False)[0]
        check(f"{mode} leaves clean text alone: {s[:40]!r}", got == s, got)

got = c.correct("gir ecsdnole, this works fine", "auto")[0]
check("auto fixes 'gir ecsdnole, this works fine'", got == "for example, this works fine", got)

# player ids / strange names (smash runs with prefix_last=False, like the app)
names = [
    "idolcon",                      # was 'solving': AI model guessing with no context
    "gg idolcon carried us",
    "zywoo is cracked",             # was 'she'
    "faker played azir mid",        # was 'game played at mid'
    "aceu streams tonight",         # was 'ace'
    "lmao xxsniperxx just quit",    # handle shape
    "sooo good",                    # stretched word
    "is hiko on? hiko said yes",    # same unknown word twice = on purpose
    "dm kayaz when you are online",  # after a cue word
]
for s in names:
    for mode in ("smash", "auto"):
        got = c.correct(s, mode, prefix_last=False)[0]
        check(f"{mode} keeps names: {s!r}", got == s, got)
got = c.correct("my main is jinx but i flex kaisa", "smash", prefix_last=False, names=True)[0]
check("chat-app mode keeps rare-word name kaisa", got == "my main is jinx but i flex kaisa", got)

# a keyboard mash has no meaning: never turn it into a word
for s in ("i think we skdhfkjasdf it", "skdhfkjasdf", "ok dfghj"):
    for mode in ("smash", "auto"):
        got = c.correct(s, mode, prefix_last=False)[0]
        check(f"{mode} leaves mash alone: {s!r}", got == s, got)

# swapped letters: priced by how the two keys are typed, adjacent letters only
from keyboard_model import swap_class
check("swap classes: os cross-hand, we same hand, ed same finger",
      [swap_class(*p) for p in ("os", "we", "ed")] == ["cross", "hand", "finger"])
check("cross-hand swap cheapest, same finger dearest",
      c.cm.trans_cost("o", "s") < c.cm.trans_cost("w", "e") < c.cm.trans_cost("e", "d"))
for src, want in {"im hungry, os i need food": "im hungry, so i need food", "it was os good": "it was so good",
                  "fro example": "for example"}.items():
    got = c.correct(src, "smash", prefix_last=False)[0]
    check(f"smash fixes swap {src!r}", got == want, got)
for s in ("what os do you use", "the city centre is busy", "i filed the report", "i won the game", "fill out the form"):
    for mode in ("smash", "auto"):
        got = c.correct(s, mode, prefix_last=False)[0]
        check(f"{mode} keeps real word: {s!r}", got == s, got)

# British / American spelling: fixes come out in the chosen one, neither is ever "corrected"
spelling_cases = {
    False: {"my favourit song": "my favorite song", "the theatr was full": "the theater was full"},
    True: {"my favourit song": "my favourite song", "the theatr was full": "the theatre was full",
           "we need to organsie this": "we need to organise this"},
}
for british, cases in spelling_cases.items():
    c.british = british
    name = "british" if british else "american"
    for src, want in cases.items():
        got = c.correct(src, "smash", prefix_last=False)[0]
        check(f"{name}: smash fixes {src!r} into {want.split()[-2] if src.endswith('song') else want!r}", got == want, got)
    for s in ("i love this colour", "i love this color", "we analysed the results", "he was paralysed",
              "a parking meter", "check the tire pressure", "the program crashed", "walk towards the door"):
        for mode in ("smash", "auto"):
            got = c.correct(s, mode, prefix_last=False)[0]
            check(f"{name} {mode} keeps {s!r}", got == s, got)
c.british = False
app.apply_settings({**app.cfg, "british_spelling": True})
check("British spelling setting reaches the engine", c.british is True)
app.apply_settings({**app.cfg, "british_spelling": False})
check("... and switches back", c.british is False)

# ------------------------------------------------------------------- memory
mem = WordMemory(os.path.join(TMP, "mem.json"), repeats=3)
r = [mem.observe(["idolcon"]) for _ in range(3)]
check("memory learns a word on its 3rd message", r == [[], [], ["idolcon"]], str(r))
mem.observe(["secretword"])
raw = open(os.path.join(TMP, "mem.json"), encoding="utf-8").read()
check("pending words are stored hashed, not readable", "secretword" not in raw)
known = c.lm.known
check("message words counted with context",
      unknown_words_in_message("gg idolcon carried us", known, set()) == ["idolcon"])
check("a lone token (password box) is never counted",
      unknown_words_in_message("hunterxyzzy", known, set()) == [])

e1 = dict(old="Idolcon", new="Solving")
check("rewind: selected fix goes back as typed",
      plan_rewind("Solving it", [e1], known) == ("Idolcon it", [e1], ["idolcon"]))
check("rewind: untouched single word is just learned",
      plan_rewind("tenz", [], known) == ("tenz", [], ["tenz"]))
check("rewind: in a longer selection only unknown words are learned",
      plan_rewind("gg tenz carried", [], known)[2] == ["tenz"])

# rewind = big change at once; repeated / flip-flop feedback moves it less and less;
# a fix left standing (accept) weighs far less than a rewind
wb = WordBias(os.path.join(TMP, "bias.json"))
steps = [wb.update("gir", k) for k in ("rewind", "accept", "rewind", "accept", "rewind", "accept", "rewind")]
check("first rewind is a big step (>= 8 nats)", steps[0] >= 8, str(steps))
check("an accept weighs much less than a rewind", abs(steps[1]) < steps[0] / 4, str(steps))
rw = [x for x in steps if x > 0]
check("flip-flopping: each rewind moves it less", all(a > b for a, b in zip(rw, rw[1:])), str(steps))
wb2 = WordBias(os.path.join(TMP, "bias2.json"))
acc = [wb2.update("teh", "accept") for _ in range(6)]
check("accepts can only make a word slightly easier to fix", wb2.values["teh"] >= WordBias.LO, str(acc))
check("learned bias survives a restart", WordBias(os.path.join(TMP, "bias.json")).values == wb.values)
saved_bias = c.bias
c.bias = WordBias(os.path.join(TMP, "bias3.json")).values
before = c.correct("gir ecsdnole", "smash", prefix_last=False)[0]
wb3 = WordBias(os.path.join(TMP, "bias3.json"))
c.bias = wb3.values
wb3.update("gir", "rewind")
after = c.correct("gir ecsdnole", "smash", prefix_last=False)[0]
check("one rewind of 'gir' stops that fix at once", before == "for example" and after.split()[0] == "gir", f"{before} / {after}")
c.bias = saved_bias

# speed on a long text box
long_text = " ".join(clean * 8) + " tge quick brown fox jumos"
t0 = time.perf_counter()
c.correct(long_text, "smash")
ms = (time.perf_counter() - t0) * 1000
check(f"long text ({len(long_text)} chars) corrected in < 1500 ms", ms < 1500, f"{ms:.0f} ms")

# ---------------------------------------------------------------- hook logic
# 1) normal typing is tracked, never blocked
ev = feed(app, typing("gir ecsdnole", 1000, 110, 90))
check("normal typing passes through", not any(b for *_, b in ev))
check("typed text tracked", app.buf.text == "gir ecsdnole", repr(app.buf.text))
check("no smash on normal typing", not app.smash_active)

# 2) a palm smash: 6 keys ~7 ms apart, all held ~80 ms
ev = feed(app, typing(",umtgv", 3000, 7, 80))
downs = [b for t, vk, d, b in ev if d]
ups = [b for t, vk, d, b in ev if not d]
check("smash detected", app.smash_active)
check("first 4 smash keys reached the app, rest swallowed", downs == [False] * 4 + [True] * 2, str(downs))
check("key-ups match key-downs", ups == downs, str(ups))
check("4 smash chars to erase", app.smash_n == 4, str(app.smash_n))
app.smash_last_t = app.smash_start = -1e9
app._maybe_finish_smash()
time.sleep(0.05)
check("smash ends in a fix attempt (dry-run)", any("would erase 4 chars" in m for m in logs), str(logs[-3:]))
check("input released after fix", not app.input_locked and not app.smash_active)

# 3) a long rolling smash like '6yb cn7ukm8v6yu8'
app2, _ = make_app()
ev = feed(app2, typing("6yb cn7ukm8v6yu8", 1000, 11, 60))
check("rolling smash detected", app2.smash_active)

# 4) very fast rollover typing must NOT trigger (45 ms/key ~ 260 wpm, 120 ms holds)
app3, _ = make_app()
ev = feed(app3, typing("the quick brown fox jumps over the lazy dog and keeps running", 1000, 45, 120))
check("260 wpm rollover typing does not trigger", not app3.smash_active and not any(b for *_, b in ev))
check("fast typing still tracked", app3.buf.text.startswith("the quick brown fox"), repr(app3.buf.text[:30]))

# 5) auto mode on the typed buffer (dry-run)
app4, logs4 = make_app()
feed(app4, typing("gir ecsdnole is ", 1000, 110, 90))
app4._auto_check(prefix=False)
check("auto mode proposes for/example", any("would fix gir->for" in m and "ecsdnole->example" in m for m in logs4),
      str(logs4[-2:]))

# 6) hotkey Ctrl+Alt+F11 is swallowed and queued
app5, _ = make_app()
ev = feed(app5, [(0, 0xA2, True), (5, 0xA4, True), (10, 0x7A, True), (60, 0x7A, False), (70, 0xA4, False), (75, 0xA2, False)])
check("fix hotkey swallowed (down+up)", [b for *_, b in ev] == [False, False, True, True, False, False], str(ev))
check("fix hotkey queued a job", app5.jobs.get_nowait()[0] == "fix")

# 7) clicking resets the tracked text (mouse hook)
app4.buf.add("x", app4.buf.hwnd, 0)
app4._ms_proc(0, 0x201, 0)
check("mouse click resets buffer", app4.buf.text == "")

# 8) rewind hotkey Ctrl+Alt+Z is swallowed and queued
app6, _ = make_app()
ev = feed(app6, [(0, 0xA2, True), (5, 0xA4, True), (10, 0x5A, True), (60, 0x5A, False), (70, 0xA4, False), (75, 0xA2, False)])
check("rewind hotkey swallowed (down+up)", [b for *_, b in ev] == [False, False, True, True, False, False], str(ev))
check("rewind hotkey queued a job", app6.jobs.get_nowait()[0] == "rewind")

# 9) a name sent in 3 messages (Enter) is learned and then left alone
app7, logs7 = make_app()
t0 = 1000
for i in range(3):
    feed(app7, typing("gg brawlzyx carried us", t0, 110, 90))
    feed(app7, [(t0 + 3000, VK_RETURN, True), (t0 + 3080, VK_RETURN, False)])
    drain(app7)
    t0 += 10000
check("name learned after 3 sent messages", app7.bias.values.get("brawlzyx", 0) >= 8, str(logs7[-3:]))
check("learned name saved", "brawlzyx" in open(app7.bias.path, encoding="utf-8").read())

# 10) Ctrl+Z right after a one-word smash fix learns that word; typing first cancels it
app8, _ = make_app()
hwnd = W.foreground()
app8.last_smash = dict(t=time.perf_counter() * 1000.0, hwnd=hwnd, ver=app8.buf.version, words=["Qorvex"])
feed(app8, [(0, 0xA2, True), (10, 0x5A, True), (50, 0x5A, False), (60, 0xA2, False)])
drain(app8)
check("Ctrl+Z after a smash fix learns the word", app8.bias.values.get("qorvex", 0) >= 8)
app8.last_smash = dict(t=time.perf_counter() * 1000.0, hwnd=hwnd, ver=app8.buf.version, words=["Zarvok"])
feed(app8, typing("a", 100, 50, 30) + [(300, 0xA2, True), (310, 0x5A, True), (350, 0x5A, False), (360, 0xA2, False)])
drain(app8)
check("Ctrl+Z after typing something else learns nothing", "zarvok" not in app8.bias.values)

# 11) a fix nobody rewound counts as a weak accept once it is old enough
app8.history.append(dict(t=time.perf_counter() * 1000.0 - 10 * 60000, hwnd=hwnd, old="tge", new="the", used=False))
app8._judge_fixes()
b = app8.bias.values.get("tge")
check("fix left standing = weak accept", b is not None and -1.5 <= b < 0, str(b))
app8._judge_fixes()
check("each fix is judged once", app8.bias.values.get("tge") == b)

print(f"\n{len(failures)} failure(s)" if failures else "\nall passed")
sys.exit(1 if failures else 0)
