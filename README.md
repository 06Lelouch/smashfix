# SmashFix (prototype)

Keyboard-aware typo fixing for any Windows text box, tuned so that it would
rather miss a fix than make a wrong one.

## SmashCat: the desktop app

Run **`dist\SmashCat\SmashCat.exe`** (or the `SmashCat.lnk` shortcut in this
folder). A cat sits above your taskbar. It is only an icon: everything happens
in your text box, and details go to the log (right-click > Open log).

| The cat… | means… |
|---|---|
| waves | loading (about 3 s; about 15 s on the first launch after a build), or nothing needed fixing |
| smashes its keyboard | it saw your smash and is fixing the text box |
| smiles | it fixed something, or learned a word |
| dozes, half transparent | paused |

- **Drag** it anywhere; it remembers where.
- **Double-click** it to pause or resume.
- **Right-click** it for Pause / Resume, Fix text box now, Settings, Open log
  and Close.
- **Settings** covers: smash on/off, auto-correct on/off and how strict it is,
  the AI model, learning names, smash sensitivity, cat size, blinking, sounds,
  and starting with Windows. *Learned...* opens what it has learned.
- It hides itself while a full-screen app or game is in front.
- Your settings, word list and log are kept in `%APPDATA%\SmashCat`.

The exe is self-contained (Python, the model, the word data and the sprites;
about 850 MB, mostly PyTorch). Rebuild it with
`powershell -ExecutionPolicy Bypass -File build.ps1`. Regenerate the sprites
from a new 2×2 sheet with `python make_sprites.py path\to\sheet.png`.

**What it does with your keystrokes.** To spot smashes and typos it reads
every key you press, the way a keylogger would, and it types into other apps.
That is why antivirus tools and SmartScreen may warn about it. Nothing leaves
your PC: there is no network access except the one-time model download when
running from source. The only text written to disk is the local log (shown
with right-click > Open log) and the words it has learned.

## Two modes

**Smash to fix.** Mash a cluster of keys (`,umtgv`, `m,yhb`, `6yb cn7ukm8`).
SmashFix sees 5+ different keys go down within 150 ms with 3+ held at once.
It swallows the rest of the smash, erases the smash characters that already
got through, and then:

1. presses Ctrl+A and Ctrl+C,
2. corrects the copied text,
3. pastes it back with Ctrl+V,
4. restores your clipboard.

`gir ecsdnole` becomes `for example`.

**Auto-correct while typing.** A word is fixed only after at least one more
word has been typed, and only when the fix is at least 97% probable. Press
Backspace right after an auto-fix to undo it.

**Rewind.** Select a word in the text box and press **Ctrl+Alt+Z**. If the cat
changed it, it goes back to what you typed. Either way the cat learns to leave
that word alone. Works on a whole selected sentence too: every word it changed
in there goes back.

## Learning (names, player ids)

Every word you give feedback on gets a *keep bias*, added to the cost of
changing it (`memory.py`, stored in `word_bias.json`):

| Feedback | Weight |
|---|---|
| rewind (Ctrl+Alt+Z, Backspace after an auto fix, Ctrl+Z right after a smash that changed one word) | strong: the first one stops even a 99%-sure fix |
| a word you typed in 3 separate messages (sent with Enter, alongside ordinary words) | strong, like a rewind |
| a fix you left standing for 2 minutes | weak: 1/8 of a rewind, and it can only make a word slightly easier to fix |

The step for each word shrinks as 1 / (1 + n/2), where n is how much feedback
that word has had. Repeated rewinds of one word go +8, +5.3, +2.7; flip-flopping
between rewind and accept moves it less and less each time.

Privacy: until a word is learned it is only counted as a keyed hash
(`learn_pending.json`), never stored readably. A password typed alone in a
login box never counts, because the message needs ordinary words around it.
Nothing is learned in blocked apps, terminals or IDEs.

| Key | Action |
|---|---|
| smash | fix the whole text box |
| Ctrl+Alt+F11 | same as a smash (for testing, or keyboards that drop keys) |
| Ctrl+Alt+F12 | pause / resume |
| Ctrl+Alt+Shift+F12 | quit |
| Ctrl+Alt+Z on a selected word | rewind: put back what you typed, and learn the word |
| Backspace right after an auto-fix | undo it and learn the word |

## Run

From source (Windows, Python 3.14):

```
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
```

The first run builds `data\lm_cache.pkl` from the word counts and downloads the
AI model (about 270 MB).

```
start.bat                 # console with live log (also written to smashfix.log)
start.bat --calibrate     # only log key bursts: smash a few times, type fast, compare
start.bat --dry-run       # detect and decide, but never send keys
start.bat --hidden        # background, no window
python tests.py           # offline tests (no keys are sent anywhere)
python eval.py            # accuracy on clean + synthetically garbled text
```

**Calibrate first.** `--calibrate` prints one `burst {...}` line per fast key
burst, showing key count, time span and peak keys held. If your smashes don't
trigger, lower `smash.min_keys` or raise `smash.window_ms` in `config.json`.
If fast typing triggers it, do the opposite.

## How it decides

- **Typo model** (`keyboard_model.py`). Uses QWERTY key positions. Hitting a
  neighbouring key is cheap (the cost grows with distance squared), and so are
  an extra key next to the one you meant, a doubled letter, a missing letter
  and swapped letters.
- **Language model** (`lm.py`). Word and word-pair counts from Google's web
  data (Norvig's lists), plus a letter-pattern model that judges how word-like
  an unknown token is.
- **Decoder** (`corrector.py`). Scores every candidate word using the words on
  both sides, and gives each proposed fix a probability (posterior).
  - Smash mode applies fixes at ≥ 0.80.
  - Auto mode applies fixes at ≥ 0.97.
  - Common real words get extra protection.
  - Words containing digits, apostrophes, CamelCase or ALL-CAPS, capitalised
    words mid-sentence, URLs, paths and code-like text are never touched.
  - Name signals: handle shapes (`xxsniperxx`, `sooo`), an unknown word right
    after gg / vs / add / dm / invite…, and the same unknown word appearing
    twice in one text are left alone. In chat apps and game launchers
    (`name_heavy_apps`: Discord, Steam…) unknown and rare words cost more to change.
  - Edit budget: a fix may cost at most 8 + 1.5 × the word's length in typo
    cost. A keyboard mash has no meaning, so it is never turned into a word.
    The budget blocks none of the 1,506 real typo fixes in the eval set.
- **Small language model** (`slm.py`, SmolLM2-135M, on by default). It
  re-scores only sentences that contain an uncertain word, and only chooses
  between candidates the typo model proposed, so it can't rewrite your text.
  Clean text never calls it.
  - Its say depends on context. With no solid words around the uncertain
    word it is only guessing, so the word statistics decide. Its weight
    grows as 1 − e^(−n/1.5) with n solid words within 5 on either side (0.49
    at one word, 0.96 at five).
  - It never charges a kept unknown word for its spelling. It only judges
    whether the words around it fit. Before this, every name lost to any
    real word (`zywoo` became `she`).
  - It runs on the CPU. A chat-sized message takes 0.3–0.5 s.
  - It downloads once (about 270 MB) to the Hugging Face cache.
  - If torch is missing, the app falls back to the word statistics alone.

Measured with `eval.py`. The test sets:
- 55 modern sentences (tech words, slang);
- 60 sentences from books;
- 28 gaming-chat lines full of player ids;
- the modern and book sentences with keyboard-style garbling (about 1 in 5
  letters hits a neighbouring key).

| Mode (with SLM) | Wrong fixes on clean modern · books · names | Garbled words fixed | Wrong fixes on garbled |
|---|---|---|---|
| auto, before name handling | 0 · 0 · 1 / 133 | 67% | 17 |
| **auto, now** | **0 · 0 · 1 / 133** | **65%** | **18** |
| smash, before name handling | 1 · 1 · 8 / 133 | 75% | 41 |
| **smash, now** | **0 · 1 · 3 / 133** | **73%** | **27** |

The remaining name changes (`kaisa`, `hiko`, `sinatraa`) are one or two key
slips from a common word. Rewind or the repetition learning handles those.
SmolLM2-360M scored no better and was twice as slow. On your GPU, install a
CUDA build of torch and set `"device": "auto"` (already the default) to make
the model near-instant.

## Safety rails

- `blocked_apps` (both modes): terminals, Excel, password managers.
- `auto_blocked_apps`: IDEs and code editors, where Ctrl+C can mean "copy" or
  "interrupt" depending on focus.
- Full-screen borderless windows such as games are skipped.
- Auto mode selects the text it believes it is fixing (Shift+Left), copies it,
  and checks it matches what it tracked before replacing anything. Any mismatch
  aborts the fix.
- Your keystrokes during a fix are held back and replayed afterwards, so
  nothing interleaves.
- Your clipboard is saved and restored, and SmashFix's own clipboard writes are
  kept out of clipboard history (Win+V).
- Smash mode won't touch text boxes longer than 4,000 characters, or anything
  that looks like a grid.

## Known limits

- **US QWERTY only.** Both the key geometry and the key-to-character map assume it.
- **Admin windows.** Windows blocks fake keystrokes into elevated (admin)
  windows unless SmashFix itself runs as admin.
- **Rich-text editors (Word, Google Docs).** Smash mode re-pastes the whole box
  as plain text, which drops formatting. Ctrl+Z undoes it.
- **Clipboard history.** The app's own Ctrl+C (the text it copies for
  checking) may appear in Win+V history.
- **Spaces.** Missing or extra spaces (`forexample`, `for exa mple`) are not
  handled yet.
- **`gir ecani` becomes `for ecani`.** `gir` is fixed, but on the keyboard
  `ecani` is closer to `exami…` (examine, examination) than to `examp…`,
  because `i` and `p` are two keys apart. Leaving an uncertain word alone is
  the intended behaviour.

## Files

| File | Role |
|---|---|
| `cat_app.py` | SmashCat window, animation, menu and settings (the exe's entry point) |
| `paths.py` | resource and per-user file locations (from source vs. packaged) |
| `make_sprites.py`, `assets/` | cuts the sprite sheet into transparent frames, plus the icon |
| `build.ps1` | PyInstaller build to `dist\SmashCat` |
| `app.py` | hooks, smash state machine, auto mode, applying fixes |
| `winio.py` | ctypes: hooks, SendInput, clipboard save/restore, window info |
| `detector.py` | smash detection (pure logic) |
| `keys.py` | key-to-character tables, the typed-text buffer |
| `corrector.py` | decoder and posterior thresholds |
| `keyboard_model.py`, `lm.py` | typo costs and word statistics |
| `slm.py` | small-language-model reranker (scores candidates, never generates) |
| `eval.py`, `tests.py` | accuracy measurement and offline tests |
| `config.json` | every threshold, hotkey and app list |
| `memory.py` | learning: keep bias with shrinking steps, hashed repetition counts, rewind |
| `user_words.txt` | your own list of words never to correct (one per line) |
| `word_bias.json`, `learn_pending.json` | what it has learned (per user, created on first use) |

## Credits

- Word and word-pair counts (`data/count_1w.txt`, `data/count_2w.txt`) and
  `data/big.txt`: Peter Norvig, <https://norvig.com/ngrams/>, derived from the
  Google Web Trillion Word Corpus.
- AI model: [SmolLM2-135M](https://huggingface.co/HuggingFaceTB/SmolLM2-135M)
  by Hugging Face, Apache 2.0 licence. The packaged exe includes it.
