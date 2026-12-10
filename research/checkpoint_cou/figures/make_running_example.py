#!/usr/bin/env python3
"""running_example: the snapshot-view running example of paper/view_algorithm.md §5 as a figure.

Each row is one moment of the checkpoint: the member chain of set S in id order (slot = key:score [id], old score saved by the
first write below it), the view boundary (ids <= limit = 4), the reader's cursor, and the snapshot written so far.
Writes PDF (TrueType fonts) and PNG next to this script.
"""
import os

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch, Rectangle

HERE = os.path.dirname(os.path.abspath(__file__))
INK, QUIET, GRID = "#1f1f1f", "#5f5f5f", "#d9d9d9"
BLUE, BLUE_BG = "#2a78d6", "#dbe8f8"       # old score saved (capture)
NEW_BG = "#f2f2f2"                          # added after the view opened (id > limit)
DONE_BG = "#ffffff"                         # already read by the writer
plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 8, "pdf.fonttype": 42, "ps.fonttype": 42, "savefig.dpi": 300})

# slot: (key, score, id, old score or None, state) with state in live / deleted / new / read / freed
ROWS = [
    ("t1", "ZINCRBY S 10 b\n(first write in v+1)",
     "view opened in O(1)\n(limit = 4, count = 4);\nb's old score saved",
     [("a", 1, 1, None, "live"), ("b", 12, 2, 2, "live"), ("c", 3, 3, None, "live"), ("d", 4, 4, None, "live")], 0, []),
    ("t2–t4", "ZADD S 5 e\nZREM S c\nZADD S 7 c",
     "e and the new c get\nids > limit; removed c\nkeeps its slot (old 3)",
     [("a", 1, 1, None, "live"), ("b", 12, 2, 2, "live"), ("c", None, 3, 3, "deleted"), ("d", 4, 4, None, "live"),
      ("e", 5, 5, None, "new"), ("c", 7, 6, None, "new")], 0, []),
    ("t5", "writer reads\na batch (B = 2)",
     "emits a:1 and b:2\n(b's old score)",
     [("a", 1, 1, None, "read"), ("b", 12, 2, None, "read"), ("c", None, 3, 3, "deleted"), ("d", 4, 4, None, "live"),
      ("e", 5, 5, None, "new"), ("c", 7, 6, None, "new")], 2, ["a:1", "b:2"]),
    ("t6–t7", "ZINCRBY S 1 a\nZINCRBY S 1 d",
     "a already read: no save;\nd not yet read:\nold score 4 saved",
     [("a", 2, 1, None, "read"), ("b", 12, 2, None, "read"), ("c", None, 3, 3, "deleted"), ("d", 5, 4, 4, "live"),
      ("e", 5, 5, None, "new"), ("c", 7, 6, None, "new")], 2, ["a:1", "b:2"]),
    ("t8", "writer reads\na batch (B = 2)",
     "emits c:3 and d:4;\nnext id 5 > limit:\ndone, view closed",
     [("a", 2, 1, None, "read"), ("b", 12, 2, None, "read"), ("c", None, 3, None, "freed"), ("d", 5, 4, None, "read"),
      ("e", 5, 5, None, "new"), ("c", 7, 6, None, "new")], None, ["a:1", "b:2", "c:3", "d:4"]),
]

W, H, GAP = 0.78, 0.50, 0.16     # slot box size and gap (data units)
X0 = 5.0                        # x of the first slot
ROW_H = 1.30
fig_w, fig_h = 7.2, 0.55 + ROW_H * len(ROWS) * 0.80
fig, ax = plt.subplots(figsize=(fig_w, fig_h))
ax.set_xlim(0, 14.1)
ax.set_ylim(-ROW_H * len(ROWS) - 0.05, 1.05)
ax.axis("off")

# column headers
ax.text(0.0, 0.80, "Event", fontweight="bold", color=INK, va="bottom")
ax.text(X0, 0.80, "Member chain of S in id order (key:score [id])", fontweight="bold", color=INK, va="bottom")
ax.text(11.05, 0.80, "Snapshot written", fontweight="bold", color=INK, va="bottom")


def slot(x, y, key, score, sid, old, state):
    face = {"live": "white", "deleted": "white", "new": NEW_BG, "read": DONE_BG, "freed": "white"}[state]
    edge = {"read": GRID, "freed": GRID, "new": QUIET}.get(state, INK)
    ls = "--" if state in ("new", "freed") else "-"
    ax.add_patch(FancyBboxPatch((x, y - H / 2), W, H, boxstyle="round,pad=0,rounding_size=0.06", fc=face, ec=edge, lw=0.9, ls=ls))
    if state == "freed":
        ax.text(x + W / 2, y, "freed", ha="center", va="center", color=QUIET, fontsize=7, style="italic")
        return
    label = key if state == "deleted" else f"{key}:{score}"
    color = QUIET if state == "read" else INK
    ax.text(x + W / 2, y + 0.06, label, ha="center", va="center", color=color, fontsize=8,
            fontweight="bold" if state in ("live", "deleted") else "normal")
    ax.text(x + W / 2, y - 0.15, f"[{sid}]", ha="center", va="center", color=QUIET, fontsize=6.5)
    if state == "deleted":
        ax.plot([x + W / 2 - 0.12, x + W / 2 + 0.12], [y + 0.06, y + 0.06], color=INK, lw=1.0)
    if old is not None:
        ax.add_patch(FancyBboxPatch((x + 0.08, y - H / 2 - 0.27), W - 0.16, 0.22, boxstyle="round,pad=0,rounding_size=0.05",
                                    fc=BLUE_BG, ec=BLUE, lw=0.8))
        ax.text(x + W / 2, y - H / 2 - 0.16, f"old {old}", ha="center", va="center", color=BLUE, fontsize=6.5, fontweight="bold")


for r, (t, event, note, slots, cursor, out) in enumerate(ROWS):
    y = -r * ROW_H
    if r:
        ax.plot([0, 14.1], [y + ROW_H / 2 + 0.02] * 2, color=GRID, lw=0.5)
    ax.text(0.0, y + 0.22, t, fontweight="bold", color=INK, va="center")
    ax.text(0.0, y - 0.05, event, color=INK, va="top", fontsize=7, family="DejaVu Sans Mono", linespacing=1.15)
    ax.text(2.55, y + 0.30, note, color=QUIET, va="top", fontsize=6.8, linespacing=1.2)
    xs = [X0 + i * (W + GAP) for i in range(len(slots))]
    # view boundary: ids <= limit (= 4), the first four slots
    bx0, bx1 = X0 - 0.08, xs[3] + W + 0.08
    ax.add_patch(Rectangle((bx0, y - H / 2 - 0.34), bx1 - bx0, H + 0.42, fill=False, ec=BLUE, lw=0.8, ls=(0, (3, 2))))
    if r == 0:
        ax.text(bx1, y + H / 2 + 0.11, "view: ids ≤ limit = 4", ha="right", va="bottom", color=BLUE, fontsize=6.5)
    for i, (x, s) in enumerate(zip(xs, slots)):
        slot(x, y, *s)
        if i + 1 < len(slots):
            ax.annotate("", xy=(x + W + GAP, y), xytext=(x + W, y), arrowprops=dict(arrowstyle="-|>", lw=0.6, color=QUIET, mutation_scale=6))
    # reader cursor
    if cursor is not None:
        cx = xs[cursor] + W / 2
        ax.annotate("cursor", xy=(cx, y + H / 2 + 0.02), xytext=(cx, y + H / 2 + 0.24), ha="center", va="bottom", fontsize=6.5,
                    color=INK, arrowprops=dict(arrowstyle="-|>", lw=0.8, color=INK, mutation_scale=7))
    # snapshot written so far
    text = "{" + ", ".join(out) + "}" if out else "{ }"
    ax.text(11.05, y + 0.02, text, color=INK, va="center", fontsize=8, family="DejaVu Sans Mono")
    if len(out) == 4:
        ax.text(11.05, y - 0.27, "= version v  ✓", color=BLUE, va="center", fontsize=7, fontweight="bold")

# legend
ly = -ROW_H * len(ROWS) + 0.42
items = [("white", INK, "-", "in view, not yet read"), (DONE_BG, GRID, "-", "already read"), (NEW_BG, QUIET, "--", "added after the view (id > limit)"),
         (BLUE_BG, BLUE, "-", "old score saved by the first write")]
# a removed member (struck key) stays on the chain until the reader passes it
x = 0.0
for fc, ec, ls, lab in items:
    ax.add_patch(FancyBboxPatch((x, ly - 0.09), 0.32, 0.18, boxstyle="round,pad=0,rounding_size=0.04", fc=fc, ec=ec, lw=0.8, ls=ls))
    ax.text(x + 0.42, ly, lab, va="center", fontsize=6.8, color=INK)
    x += 0.75 + len(lab) * 0.095

ax.text(0.0, ly - 0.32, "Struck key (c [3]): removed member, kept on the chain with its old score until the reader passes it.",
        va="center", fontsize=6.8, color=QUIET)
fig.tight_layout(pad=0.2)
for ext in ("pdf", "png"):
    fig.savefig(os.path.join(HERE, f"running_example.{ext}"), bbox_inches="tight")
print("wrote running_example.pdf/png")
