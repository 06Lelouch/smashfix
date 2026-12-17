"""Cut the 2x2 cat sprite sheet into 4 aligned frames with transparent
background, plus an .ico for the app.

    python make_sprites.py [assets/cat_sheet.png]

Frames: 0 idle (top-left), 1 wave (top-right), 2 smash (bottom-left),
3 happy (bottom-right).
"""
import os
import sys

import numpy as np
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "assets")
NAMES = ["idle", "wave", "smash", "happy"]


def background_mask(q):
    """Background = warm/neutral mid-grey texture connected to the border."""
    rgb = q[..., :3].astype(int)
    L = rgb.mean(-1)
    sat = rgb.max(-1) - rgb.min(-1)
    warm = (rgb[..., 2] - rgb[..., 0]) < 10  # keys are blue-tinted, background is not
    bg_like = ((L >= 70) & (L <= 200) & (sat < 45) & warm) | (q[..., 3] < 10)
    reach = np.zeros_like(bg_like)
    reach[0, :], reach[-1, :], reach[:, 0], reach[:, -1] = bg_like[0, :], bg_like[-1, :], bg_like[:, 0], bg_like[:, -1]
    while True:  # flood fill by repeated dilation inside bg_like
        grown = reach.copy()
        grown[1:] |= reach[:-1]
        grown[:-1] |= reach[1:]
        grown[:, 1:] |= reach[:, :-1]
        grown[:, :-1] |= reach[:, 1:]
        grown &= bg_like
        if (grown == reach).all():
            break
        reach = grown
    # background pockets fully enclosed by outlines (e.g. between the arms)
    pocket = ((L >= 40) & (L <= 200) & (sat < 45) & warm) & ~reach
    seen = np.zeros_like(pocket)
    for y0, x0 in zip(*np.nonzero(pocket)):
        if seen[y0, x0]:
            continue
        comp, stack = [], [(y0, x0)]
        seen[y0, x0] = True
        while stack:
            y, x = stack.pop()
            comp.append((y, x))
            for ny, nx in ((y + 1, x), (y - 1, x), (y, x + 1), (y, x - 1)):
                if 0 <= ny < pocket.shape[0] and 0 <= nx < pocket.shape[1] and pocket[ny, nx] and not seen[ny, nx]:
                    seen[ny, nx] = True
                    stack.append((ny, nx))
        if len(comp) > 300:
            ys, xs = zip(*comp)
            reach[list(ys), list(xs)] = True
    # peel the soft dark drop-shadow left between the outline and the background
    for _ in range(3):
        near = np.zeros_like(reach)
        near[1:] |= reach[:-1]
        near[:-1] |= reach[1:]
        near[:, 1:] |= reach[:, :-1]
        near[:, :-1] |= reach[:, 1:]
        shadow = near & ~reach & (L >= 45) & (L < 140) & (sat < 40) & warm
        if not shadow.any():
            break
        reach |= shadow
    return reach


def anchor(alpha_frame, rgb_frame):
    """Alignment anchor: centre-bottom of the keyboard (blue-tinted pixels)."""
    rgb = rgb_frame.astype(int)
    blue = ((rgb[..., 2] - rgb[..., 0]) > 15) & (rgb.mean(-1) > 150) & alpha_frame
    ys, xs = np.nonzero(blue)
    # ignore flying keycaps: keep the dense horizontal band of the keyboard
    rows = np.bincount(ys, minlength=blue.shape[0])
    band = rows > rows.max() * 0.3
    keep = band[ys]
    return int(np.median(xs[keep])), int(ys[keep].max())


def main(path):
    sheet = np.array(Image.open(path).convert("RGBA"))
    H, W = sheet.shape[:2]
    h, w = H // 2, W // 2
    frames, anchors = [], []
    for i in range(4):
        r, c = divmod(i, 2)
        q = sheet[r * h:(r + 1) * h, c * w:(c + 1) * w].copy()
        bg = background_mask(q)
        q[..., 3] = np.where(bg, 0, 255).astype(np.uint8)
        frames.append(q)
        anchors.append(anchor(q[..., 3] > 0, q[..., :3]))
    # shift every frame so the keyboards line up with frame 0
    ax0, ay0 = anchors[0]
    pad = 40
    big = []
    for q, (ax, ay) in zip(frames, anchors):
        canvas = np.zeros((h + 2 * pad, w + 2 * pad, 4), dtype=np.uint8)
        dx, dy = ax0 - ax, ay0 - ay
        canvas[pad + dy:pad + dy + h, pad + dx:pad + dx + w] = q
        big.append(canvas)
    alpha_any = np.any([b[..., 3] > 0 for b in big], axis=0)
    ys, xs = np.nonzero(alpha_any)
    y0, y1, x0, x1 = ys.min() - 2, ys.max() + 3, xs.min() - 2, xs.max() + 3
    os.makedirs(OUT, exist_ok=True)
    for name, b, a in zip(NAMES, big, anchors):
        Image.fromarray(b[y0:y1, x0:x1]).save(os.path.join(OUT, f"cat_{name}.png"))
    print("frames", x1 - x0, "x", y1 - y0, "anchors", anchors)
    # app icon from the idle frame, squared
    idle = Image.fromarray(big[0][y0:y1, x0:x1])
    s = max(idle.size)
    sq = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    sq.paste(idle, ((s - idle.width) // 2, (s - idle.height) // 2))
    sq.save(os.path.join(OUT, "cat.ico"), sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    # preview on a magenta background to eyeball the cut-out
    prev = Image.new("RGBA", ((x1 - x0) * 4, y1 - y0), (255, 0, 255, 255))
    for i, b in enumerate(big):
        prev.alpha_composite(Image.fromarray(b[y0:y1, x0:x1]), (i * (x1 - x0), 0))
    prev.convert("RGB").save(os.path.join(OUT, "preview.png"))


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else os.path.join(OUT, "cat_sheet.png"))
