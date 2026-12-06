#!/usr/bin/env python3
"""interval_throughput: whole-run throughput vs checkpoint interval (delta/results_cygnus_interval, paper_eval.py interval).
128 clients, 20 sorted sets x 1M members; throughput over 12..100 s of each run (after two warm-up checkpoints); one run per
point. Panels: 5% / 50% ZINCRBY. Writes PDF and PNG next to this script.
"""
import csv, os

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

import make_throughput_figs as base

HERE = os.path.dirname(os.path.abspath(__file__))
CSV = os.path.join(HERE, "..", "delta", "results_cygnus_interval", "interval.csv")
STYLE = {
    "baseline": {"label": "Garnet (unmodified)", "color": "#8a8a8a", "ls": "--", "marker": "s", "face": "white"},
    "delta":    {"label": "Views + deltas",      "color": "#2a78d6", "ls": "-",  "marker": "o", "face": "#2a78d6"},
}
ORDER = ["0", "30", "10", "5"]  # no checkpoint, then more frequent
XLAB = {"0": "none", "30": "30 s", "10": "10 s", "5": "5 s"}

rows = {}
for r in csv.DictReader(open(CSV)):
    rows[(r["config"], r["readpct"], r["every_s"])] = float(r["kops"]) / 1000  # M ops/s (last row wins on duplicates)

fig, axes = plt.subplots(1, 2, figsize=(7.0, 2.4), sharey=True)
for ax, read in zip(axes, ("95", "50")):
    for cfg, st in STYLE.items():
        ys = [rows[(cfg, read, e)] for e in ORDER]
        ax.plot(range(len(ORDER)), ys, color=st["color"], ls=st["ls"], lw=1.2, marker=st["marker"], ms=5,
                mfc=st["face"], mec=st["color"], label=st["label"], zorder=3)
        ax.annotate(f"{ys[-1]:.2f}", (len(ORDER) - 1, ys[-1]), xytext=(6, 0), textcoords="offset points", va="center",
                    fontsize=7, color=base.QUIET)
    ax.set_xticks(range(len(ORDER)))
    ax.set_xticklabels([XLAB[e] for e in ORDER])
    ax.set_xlabel("Checkpoint interval")
    ax.set_title(f"{100 - int(read)}% writes", color=base.INK)
    ax.set_xlim(-0.3, len(ORDER) - 0.4)
    ax.set_ylim(0, 2.0)
    ax.grid(axis="y", color=base.GRID, lw=0.5, zorder=0)
axes[0].set_ylabel("Throughput (M ops/s)")
axes[0].legend(loc="lower left", frameon=False)
fig.tight_layout()
for ext in ("pdf", "png"):
    fig.savefig(os.path.join(HERE, f"interval_throughput.{ext}"), bbox_inches="tight")
print("wrote interval_throughput.pdf/png")
