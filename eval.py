"""Offline evaluation: false-positive rate on clean text, fix rate on garbled text.

    python eval.py            # default params, both modes
    python eval.py --grid     # small parameter sweep
"""
import random
import re
import sys
import time

from corrector import WORD_RE, Corrector
from keyboard_model import LETTERS, key_distance, swap_class

CLEAN_MODERN = """\
I installed pytorch and ollama on my new laptop yesterday.
Can you check why the kubernetes deployment keeps crashing on startup?
lol that meme was so good, btw are you coming tonight?
I'm gonna grab some coffee, wanna come with me?
The nvidia drivers broke again after the windows update.
We should migrate the backend to fastapi and postgres.
honestly the new iphone camera is kinda impressive.
She sent the invoice through gmail but it went to spam.
Let me know if the tailwind classes look right on mobile.
The model was finetuned with lora on a single gpu.
My keyboard has a weird double press issue on the space bar.
Push the branch to github and open a pull request when you're done.
Our team uses slack for chat and notion for docs.
The tokenizer splits rare words into several subword pieces.
dunno why but the wifi keeps dropping every few minutes.
I think the quantized model runs fine on my rtx card.
Please send me the slides before the meeting on thursday.
The cat jumped onto the table and knocked over a glass of water.
We drove up the coast and stopped at a tiny seafood place.
He forgot his password and had to reset it twice.
The recipe calls for two cups of flour and a pinch of salt.
Make sure the json payload includes the user id and a timestamp.
The webhook fires whenever a new order is created.
Can you summarize this article in three bullet points?
I need a script that renames all the photos by date.
The autocorrect on my phone keeps changing words I typed on purpose.
Typing fast on a mechanical keyboard feels great.
The deadline moved to next friday so we have some breathing room.
My sister just adopted a puppy and it chews everything.
Remember to water the plants while I'm away.
That restaurant downtown has the best ramen in the city.
I'm learning rust and the borrow checker is brutal.
The api returns a paginated list of results.
Docker containers make it easy to reproduce the environment.
We should add unit tests before refactoring the parser.
The concert was amazing but the tickets were expensive.
Did you see the game last night? What a finish.
The weather is supposed to be sunny all weekend.
I'll call you back after my meeting ends.
The library closes early on sundays.
Please don't forget to sign the form and scan it.
The embeddings are stored in a vector database.
I usually run the eval script before every release.
The spreadsheet has a formula error in the last column.
What do you think about the new design for the landing page?
Grab the charger from my backpack please.
The flight got delayed by two hours because of fog.
He's been working remotely from a cabin in the mountains.
That bug only happens when the cache is cold.
Let's sync tomorrow morning to go over the roadmap.
create a slm powered auto typing correcting tool that puts more weight for closeness of keys on the keyboard
focus on windows tools for similar things because auto type checkers are bad in almost all things
maybe focus on only correct after a certain amount of stuff typed and treat false positives as very bad
dont worry about the lowend keyboards for now
the prototype should run locally and stay fast
""".strip().splitlines()

# gaming / chat lines full of player ids, slang and other unknown names: nothing should change
CLEAN_NAMES = """\
gg idolcon carried us
idolcon
zywoo is cracked
faker played azir mid
aceu streams tonight
add tenz on steam
we lost because kryzo threw the round
ask shrimpy if he wants to duo
my main is jinx but i flex kaisa
anyone want to queue with nitr0 later
lmao xxsniperxx just quit
sooo good
mixwell is still the goat
did pokimane stream today
zeddy carried the whole lobby
wtf was that peek by sinatraa
kekw that was so bad
omegalul he missed every shot
pog the new skin is out
is hiko playing tonight
brb gonna grab food
lets run ascent or haven
yasuo players be like
tarik is watching our game
gg wp idolcon
vs lunarix tomorrow at 8
can you invite brawlzy to the party
dm kayaz when you are online
""".strip().splitlines()


def book_sentences(path, n, seed=1):
    text = open(path, encoding="utf-8", errors="ignore").read()
    text = re.sub(r"\s+", " ", text)
    sents = re.split(r"(?<=[.!?])\s+", text)
    sents = [s for s in sents if 6 <= len(s.split()) <= 25 and re.fullmatch(r"[A-Za-z ,.;'!?-]+", s)]
    rnd = random.Random(seed)
    return rnd.sample(sents, n)


_NEI = {c: [k for k in LETTERS if k != c and key_distance(c, k) <= 1.3] for c in LETTERS}


def garble_word(w, rnd, p_sub=0.22, p_ins=0.04, p_del=0.03, p_trans=0.02):
    out = []
    chars = list(w)
    i = 0
    while i < len(chars):
        c = chars[i]
        lc = c.lower()
        r = rnd.random()
        if lc in _NEI and r < p_sub:
            n = rnd.choice(_NEI[lc])
            out.append(n.upper() if c.isupper() else n)
        elif r < p_sub + p_del and len(chars) > 2:
            pass
        elif r < p_sub + p_del + p_trans and i + 1 < len(chars):
            out.append(chars[i + 1])
            out.append(c)
            i += 1
        else:
            out.append(c)
        if lc in _NEI and rnd.random() < p_ins:
            out.append(rnd.choice(_NEI[lc] + [lc]))
        i += 1
    return "".join(out)


def garble_sentence(s, rnd, word_rate=0.5):
    def rep(m):
        w = m.group()
        if not w.isalpha() or rnd.random() > word_rate:
            return w
        return garble_word(w, rnd)
    return WORD_RE.sub(rep, s)


def eval_clean(c, sents, mode):
    changed, total, examples = 0, 0, []
    for s in sents:
        new, ch, infos = c.correct(s, mode, prefix_last=False)
        total += len(infos)
        changed += len(ch)
        for i in ch:
            examples.append(f"{i.text}->{i.replacement} ({i.posterior:.2f})")
    return changed, total, examples


def eval_garbled(c, sents, mode, seed=7):
    rnd = random.Random(seed)
    st = dict(garbled=0, fixed=0, wrong=0, clean=0, damaged=0)
    ex_wrong, ex_dmg = [], []
    for s in sents:
        g = garble_sentence(s, rnd)
        orig = [m.group() for m in WORD_RE.finditer(s)]
        new, ch, infos = c.correct(g, mode, prefix_last=False)
        if len(infos) != len(orig):
            continue
        for o, info in zip(orig, infos):
            out = info.replacement if info.changed else info.text
            if info.text.lower() != o.lower():
                st["garbled"] += 1
                if out.lower() == o.lower():
                    st["fixed"] += 1
                elif info.changed:
                    st["wrong"] += 1
                    ex_wrong.append(f"{info.text}->{out} (want {o})")
            else:
                st["clean"] += 1
                if info.changed:
                    st["damaged"] += 1
                    ex_dmg.append(f"{info.text}->{out}")
    return st, ex_wrong, ex_dmg


def eval_swaps(c, sents, mode, seed=11):
    """One word per sentence gets two neighbouring letters swapped, at a random
    position (so every hand/finger class shows up, not just the likely ones)."""
    rnd = random.Random(seed)
    st = {k: [0, 0, 0] for k in ("cross", "hand", "finger", "real word")}  # n, fixed, wrong
    damaged, ex_wrong, ex_missed = 0, [], []
    for s in sents:
        ms = [m for m in WORD_RE.finditer(s) if m.group().isalpha() and m.group().islower() and len(m.group()) >= 2]
        rnd.shuffle(ms)
        for m in ms:
            w = m.group()
            pos = [i for i in range(len(w) - 1) if w[i] != w[i + 1]]
            if pos:
                break
        else:
            continue
        i = rnd.choice(pos)
        g = w[:i] + w[i + 1] + w[i] + w[i + 2:]
        text = s[:m.start()] + g + s[m.end():]
        _, _, infos = c.correct(text, mode, prefix_last=False)
        keys = [swap_class(w[i], w[i + 1])] + (["real word"] if c.lm.known(g) else [])
        for info in infos:
            if info.start != m.start():
                damaged += info.changed
                continue
            out = (info.replacement if info.changed else info.text).lower()
            for k in keys:
                st[k][0] += 1
                st[k][1] += out == w
                st[k][2] += info.changed and out != w
            if info.changed and out != w:
                ex_wrong.append(f"{g}->{out} (want {w})")
            elif out != w:
                ex_missed.append(f"{g} ({w})")
    return st, damaged, ex_wrong, ex_missed


def report(c, modern, books, label=""):
    res = {}
    for mode in ("smash", "auto"):
        cm, tm, exm = eval_clean(c, modern, mode)
        cb, tb, exb = eval_clean(c, books, mode)
        cn, tn, exn = eval_clean(c, CLEAN_NAMES, mode)
        st, exw, exd = eval_garbled(c, modern + books, mode)
        sw, sw_dmg, sw_wrong, sw_missed = eval_swaps(c, modern + books, mode)
        res[mode] = (cm, cb, cn, st, sw)
        g = max(1, st["garbled"])
        print(f"{label}[{mode:5}] clean FP: modern {cm}/{tm}  books {cb}/{tb}  names {cn}/{tn} | garbled: "
              f"fixed {st['fixed']}/{g} ({100*st['fixed']/g:.0f}%) wrong {st['wrong']} "
              f"| clean-in-garbled damaged {st['damaged']}/{st['clean']}")
        print(f"{label}[{mode:5}] swaps fixed: " + "  ".join(f"{k} {f}/{n}" for k, (n, f, _) in sw.items())
              + f" | wrong {sum(v[2] for k, v in sw.items() if k != 'real word')} | other words damaged {sw_dmg}")
        if not label:
            if sw_wrong:
                print("    swap wrong fixes:", "; ".join(sw_wrong[:20]))
            if "--missed" in sys.argv and sw_missed:
                print("    swaps missed:", "; ".join(sw_missed[:60]))
            if exn:
                print("    name FPs:", "; ".join(exn[:25]))
            if exm or exb:
                print("    clean FPs:", "; ".join((exm + exb)[:25]))
            if exd:
                print("    damaged:", "; ".join(exd[:20]))
            if exw:
                print("    wrong fixes:", "; ".join(exw[:20]))
    return res


if __name__ == "__main__":
    t0 = time.time()
    c = Corrector("data")
    modern = CLEAN_MODERN
    nbooks = 250
    if "--slm" in sys.argv:  # python eval.py --slm HuggingFaceTB/SmolLM2-135M [nbooks]
        from slm import SLMReranker
        i = sys.argv.index("--slm")
        c.slm = SLMReranker({"model": sys.argv[i + 1], "modes": ["smash", "auto"]})
        nbooks = int(sys.argv[i + 2]) if len(sys.argv) > i + 2 else 60
    books = book_sentences("data/big.txt", nbooks)
    for s in ("gir ecsdnole", "gir ecani", "Gir ecani, the cat sat on the mat.", "I installed pytorch and ollama"):
        print(f"  {s!r} -> {c.correct(s, 'smash')[0]!r}")
    if "--grid" not in sys.argv:
        report(c, modern, books)
    else:
        for oov in (4.0, 6.0, 8.0):
            for thr_s in (0.85, 0.9):
                c.e["oov_base"] = oov
                c.modes["smash"]["threshold"] = thr_s
                report(c, modern, books, label=f"oov={oov} thr_s={thr_s} ")
    print(f"({time.time() - t0:.0f}s)")
