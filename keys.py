"""Virtual-key tables (US layout) + the typed-text buffer used by auto mode."""
import threading

VK_BACK, VK_TAB, VK_RETURN, VK_ESCAPE, VK_SPACE = 0x08, 0x09, 0x0D, 0x1B, 0x20
VK_LEFT, VK_RIGHT, VK_CAPITAL = 0x25, 0x27, 0x14
VK_SHIFT, VK_CONTROL, VK_MENU = 0x10, 0x11, 0x12
SHIFT_VKS = {0x10, 0xA0, 0xA1}
CTRL_VKS = {0x11, 0xA2, 0xA3}
ALT_VKS = {0x12, 0xA4, 0xA5}
WIN_VKS = {0x5B, 0x5C}
MODIFIER_VKS = SHIFT_VKS | CTRL_VKS | ALT_VKS | WIN_VKS | {VK_CAPITAL, 0x90, 0x91}

VK_CHARS = {}
for _i, _c in enumerate("abcdefghijklmnopqrstuvwxyz"):
    VK_CHARS[0x41 + _i] = (_c, _c.upper())
for _i, (_n, _s) in enumerate(zip("0123456789", ")!@#$%^&*(")):
    VK_CHARS[0x30 + _i] = (_n, _s)
VK_CHARS.update({
    0x20: (" ", " "), 0xBA: (";", ":"), 0xBB: ("=", "+"), 0xBC: (",", "<"),
    0xBD: ("-", "_"), 0xBE: (".", ">"), 0xBF: ("/", "?"), 0xC0: ("`", "~"),
    0xDB: ("[", "{"), 0xDC: ("\\", "|"), 0xDD: ("]", "}"), 0xDE: ("'", '"'),
})
for _i in range(10):
    VK_CHARS[0x60 + _i] = (str(_i), str(_i))
VK_CHARS.update({0x6A: ("*", "*"), 0x6B: ("+", "+"), 0x6D: ("-", "-"), 0x6E: (".", "."), 0x6F: ("/", "/")})

FKEYS = {f"f{i}": 0x6F + i for i in range(1, 25)}
NAMED_VKS = {"space": VK_SPACE, "enter": VK_RETURN, "tab": VK_TAB, "esc": VK_ESCAPE,
             "backspace": VK_BACK, **FKEYS}

BOUNDARY_CHARS = set(" .,!?;:")


def base_char(vk):
    """Unshifted character of a key (for keyboard-geometry checks) or None."""
    if 0x60 <= vk <= 0x6F:  # numpad: different physical place
        return None
    pair = VK_CHARS.get(vk)
    return pair[0] if pair else None


def vk_to_char(vk, shift, caps):
    pair = VK_CHARS.get(vk)
    if not pair:
        return None
    n, s = pair
    if n.isalpha():
        return s if (shift != caps) else n
    return s if shift else n


def parse_hotkey(spec):
    """'ctrl+alt+f11' -> (frozenset({'ctrl','alt'}), vk)"""
    if not spec:
        return None
    parts = [p.strip().lower() for p in spec.split("+") if p.strip()]
    mods = frozenset(p for p in parts if p in ("ctrl", "alt", "shift", "win"))
    keys = [p for p in parts if p not in mods]
    if len(keys) != 1:
        raise ValueError(f"bad hotkey: {spec}")
    k = keys[0]
    if k in NAMED_VKS:
        vk = NAMED_VKS[k]
    elif len(k) == 1:
        vk = next((v for v, (n, _) in VK_CHARS.items() if n == k and v < 0x60), None)
        if vk is None:
            raise ValueError(f"bad hotkey key: {k}")
    else:
        raise ValueError(f"bad hotkey key: {k}")
    return mods, vk


class TypingBuffer:
    """What the user typed into the current field since the last caret jump.

    Reset on anything we can't follow: clicks, navigation keys, shortcuts,
    focus changes, input injected by other programs.
    """

    MAX = 600
    KEEP = 400

    def __init__(self):
        self.lock = threading.Lock()
        self.text = ""
        self.hwnd = None
        self.version = 0
        self.epoch = 0
        self.last_t = 0.0

    def reset(self, hwnd=None):
        with self.lock:
            self.text = ""
            self.hwnd = hwnd
            self.version += 1
            self.epoch += 1

    def add(self, ch, hwnd, t):
        with self.lock:
            if hwnd != self.hwnd:
                self.text, self.hwnd = "", hwnd
                self.epoch += 1
            self.text += ch
            if len(self.text) > self.MAX:
                cut = self.text.find(" ", len(self.text) - self.KEEP)
                self.text = self.text[cut + 1:] if cut >= 0 else self.text[-self.KEEP:]
                self.epoch += 1
            self.version += 1
            self.last_t = t

    def backspace(self, t):
        with self.lock:
            self.text = self.text[:-1]
            self.version += 1
            self.last_t = t

    def snapshot(self):
        with self.lock:
            return self.text, self.version, self.epoch, self.hwnd
