"""Where things live, both from source and inside the packaged exe.

res(...)  : read-only resources (data/, assets/, models/, default config)
user(...) : writable per-user files (config.json, user_words.txt, log)
"""
import os
import shutil
import sys

FROZEN = getattr(sys, "frozen", False)
SRC = os.path.dirname(os.path.abspath(__file__))
RES = getattr(sys, "_MEIPASS", SRC)
USER = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "SmashCat") if FROZEN else SRC


def res(*p):
    return os.path.join(RES, *p)


def user(*p):
    return os.path.join(USER, *p)


def ensure_user_files():
    os.makedirs(USER, exist_ok=True)
    for name in ("config.json", "user_words.txt"):
        if not os.path.exists(user(name)) and os.path.exists(res(name)):
            shutil.copy(res(name), user(name))
