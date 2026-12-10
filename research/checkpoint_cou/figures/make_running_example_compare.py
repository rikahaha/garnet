#!/usr/bin/env python3
"""running_example_compare: the running example of paper/view_algorithm.md §5 as two timelines side by side.

Left: Garnet (Algorithm 1). Right: snapshot views (Algorithms 2, 3). Same requests on set S, arriving at the same times,
during checkpoint v -> v+1; one row per request (waiting = hatched, executing = solid) and one row for the snapshot writer.
Schematic time axis (not to scale: at n = 10^6 the serialization is ~100 ms, a request a few µs, a view open ~2.5 µs).
Writes PDF (TrueType fonts) and PNG next to this script.
"""
import os

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Patch

HERE = os.path.dirname(os.path.abspath(__file__))
INK, QUIET, GRID = "#1f1f1f", "#5f5f5f", "#e6e6e6"
GREY, BLUE, ORANGE = "#8a8a8a", "#2a78d6", "#eb6834"
plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 8, "pdf.fonttype": 42, "ps.fonttype": 42, "savefig.dpi": 300,
                     "axes.spines.top": False, "axes.spines.right": False, "axes.spines.left": False})

# (label, arrival time); the same requests as the running example, in the same order
REQS = [("ZINCRBY S 10 b", 1.0), ("ZADD S 5 e", 2.0), ("ZREM S c", 3.0), ("ZADD S 7 c", 4.0), ("ZINCRBY S 1 a", 8.0), ("ZINCRBY S 1 d", 9.0)]
EXEC = 0.35          # a request's own work
SER_END = 6.6        # Garnet: the first request serializes all of S from its arrival to here
T_END = 12.0

fig, axes = plt.subplots(1, 2, figsize=(7.2, 2.9), sharey=True)
rows = [r for r, _ in REQS] + ["snapshot writer"]
ys = list(range(len(rows)))[::-1]  # first request at the top


def bar(ax, y, x0, x1, color, hatch=None, alpha=1.0):
    if hatch:
        ax.broken_barh([(x0, x1 - x0)], (y - 0.28, 0.56), facecolors="white", edgecolors=color, hatch=hatch, lw=0.6)
    else:
        ax.broken_barh([(x0, x1 - x0)], (y - 0.28, 0.56), facecolors=color, alpha=alpha, lw=0)


# ---- Garnet -----------------------------------------------------------------------------------------------------------
ax = axes[0]
t = 0.0
for i, (lab, arr) in enumerate(REQS):
    y = ys[i]
    if i == 0:
        bar(ax, y, arr, SER_END, GREY)                      # serialize all of S under the record lock
        ax.text((arr + SER_END) / 2, y, "copy all of S: Θ(n)", ha="center", va="center", color="white", fontsize=6.8, fontweight="bold")
        t = SER_END
        bar(ax, y, t, t + EXEC, INK)
        t += EXEC
    else:
        start = max(arr, t)
        if start > arr:
            bar(ax, y, arr, start, GREY, hatch="////")       # queued behind the record lock
        bar(ax, y, start, start + EXEC, INK)
        t = start + EXEC
    ax.plot([arr], [y + 0.40], marker="v", ms=3.5, color=QUIET, clip_on=False)
# snapshot writer: writes the bytes the first request saved
bar(ax, ys[-1], 10.3, 11.3, GREY, alpha=0.55)
ax.text(10.8, ys[-1] - 0.38, "write the copy", ha="center", va="top", fontsize=6.5, color=QUIET)
ax.annotate("requests on S wait\nbehind the record lock", xy=(6.0, ys[1] - 0.05), xytext=(7.9, ys[1] + 0.05), fontsize=6.5,
            color=INK, ha="left", va="center", arrowprops=dict(arrowstyle="-|>", lw=0.6, color=INK, mutation_scale=6))
ax.set_title("Garnet: copy at the first write", color=INK, fontsize=8.5)

# ---- Snapshot views ---------------------------------------------------------------------------------------------------
ax = axes[1]
CAPTURE = {0: "b: old 2", 2: "c: old 3", 5: "d: old 4"}
for i, (lab, arr) in enumerate(REQS):
    y = ys[i]
    if i == 0:
        ax.plot([arr, arr], [y - 0.32, y + 0.32], color=BLUE, lw=1.6)  # O(1) view open
        ax.text(arr - 0.15, y, "open view", ha="right", va="center", fontsize=6.5, color=BLUE)
    bar(ax, y, arr, arr + EXEC, INK)
    ax.plot([arr], [y + 0.40], marker="v", ms=3.5, color=QUIET, clip_on=False)
    if i in CAPTURE:
        ax.text(arr + EXEC + 0.2, y, CAPTURE[i], ha="left", va="center", fontsize=6.5, color=BLUE)
    elif i == 4:
        ax.text(arr - 0.2, y, "already read: no save", ha="right", va="center", fontsize=6.5, color=QUIET)
    elif i in (1, 3):
        ax.text(arr + EXEC + 0.2, y, "new id > limit", ha="left", va="center", fontsize=6.5, color=QUIET)
# snapshot writer: two batches of B = 2 members from the view, in the background
for x0, x1, lab in ((5.0, 6.4, "a:1, b:2"), (10.0, 11.4, "c:3, d:4")):
    bar(ax, ys[-1], x0, x1, BLUE, alpha=0.85)
    ax.text((x0 + x1) / 2, ys[-1] - 0.38, lab, ha="center", va="top", fontsize=6.5, color=BLUE)
ax.set_title("Snapshot views: O(1) at the first write", color=INK, fontsize=8.5)

for ax in axes:
    ax.set_xlim(0, T_END)
    ax.set_ylim(-0.95, len(rows) - 0.2)
    ax.set_xticks([])
    ax.set_xlabel("time  →", color=QUIET, loc="right")
    ax.axhline(0.55, color=GRID, lw=0.6)
    ax.tick_params(axis="y", length=0)
axes[0].set_yticks(ys)
axes[0].set_yticklabels(rows, family="DejaVu Sans Mono", fontsize=7)
axes[0].get_yticklabels()[-1].set_family("DejaVu Sans")

handles = [Patch(facecolor=INK, label="request executes"),
           Patch(facecolor="white", edgecolor=GREY, hatch="////", label="request waits"),
           Patch(facecolor=GREY, label="copy of S (Θ(n))"),
           Patch(facecolor=BLUE, alpha=0.85, label="writer reads the view (background)"),
           plt.Line2D([0], [0], marker="v", ls="", color=QUIET, ms=4, label="arrival")]
fig.legend(handles=handles, loc="lower center", ncol=5, frameon=False, bbox_to_anchor=(0.55, -0.06), fontsize=6.8,
           handlelength=1.4, columnspacing=1.0)
fig.tight_layout(rect=(0, 0.06, 1, 1), w_pad=1.0)
for ext in ("pdf", "png"):
    fig.savefig(os.path.join(HERE, f"running_example_compare.{ext}"), bbox_inches="tight")
print("wrote running_example_compare.pdf/png")
