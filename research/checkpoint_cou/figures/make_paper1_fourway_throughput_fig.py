#!/usr/bin/env python3
"""Paper 1 overall throughput of the four-way comparison, from throughput/results_cygnus_extra_32g (same runs as
make_paper1_fourway_fig.py: 20 x 10^6 members, 16 clients, 50% ZINCRBY, 20 s with BGSAVE at 5 s and 12 s, -m 32g, 5 runs each).

paper1_fourway_throughput
  left:  throughput per 100 ms, mean of the 5 runs of each configuration; each run's checkpoint windows shaded lightly,
         so darker shading means more runs were checkpointing at that time;
  right: whole-run throughput (completed commands / 20 s): dots = runs, bar mark = mean, label = mean and change vs Garnet.
         The x axis does not start at zero (dot plot, not bars).

Writes PDF (TrueType fonts) and PNG next to this script.
"""
import glob, os, statistics, sys

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "throughput"))
import throughput_analyze as ta  # noqa: E402

RESULTS = os.path.join(HERE, "..", "throughput", "results_cygnus_extra_32g", "fourway")
INK, QUIET, GRID, SHADE = "#1f1f1f", "#5f5f5f", "#e6e6e6", "#9a9a9a"
STYLE = {
    "baseline":   {"label": "Garnet",          "color": "#8a8a8a", "face": "white"},
    "pooled":     {"label": "Pooling only",    "color": "#4d4d4d", "face": "#4d4d4d"},
    "view":       {"label": "Views",           "color": "#eb6834", "face": "#eb6834"},
    "viewpooled": {"label": "Views + pooling", "color": "#2a78d6", "face": "#2a78d6"},
}
CONFIGS = list(STYLE)

plt.rcParams.update({
    "font.family": "DejaVu Sans", "font.size": 8, "axes.labelsize": 8, "axes.titlesize": 8.5, "xtick.labelsize": 7.5,
    "ytick.labelsize": 7.5, "legend.fontsize": 7.5, "axes.edgecolor": QUIET, "axes.labelcolor": INK, "xtick.color": QUIET,
    "ytick.color": QUIET, "axes.spines.top": False, "axes.spines.right": False, "axes.linewidth": 0.6,
    "pdf.fonttype": 42, "ps.fonttype": 42, "savefig.dpi": 300,
})


def runs(cfg):
    return [ta.load(p[:-5]) for p in sorted(glob.glob(os.path.join(RESULTS, f"{cfg}_m1000000_r*.json")))]


def main():
    data = {c: runs(c) for c in CONFIGS}
    fig = plt.figure(figsize=(7.0, 2.7))
    gs = fig.add_gridspec(4, 2, width_ratios=[2.3, 1], wspace=0.62, hspace=0.18)

    for row, cfg in enumerate(CONFIGS):
        ax = fig.add_subplot(gs[row, 0])
        rs, st = data[cfg], STYLE[cfg]
        step = 100 // rs[0]["timelineMs"]
        n = min(len(r["timeline"]) for r in rs) // step
        y = [statistics.mean(sum(r["timeline"][i * step:(i + 1) * step]) * 10 / 1e3 for r in rs) for i in range(n)]
        x = [i * 0.1 + 0.05 for i in range(n)]
        for r in rs:
            for a, b in r["ckpts"]:
                ax.axvspan(a / 1000, b / 1000, color=SHADE, alpha=0.12, lw=0, zorder=0)
        ax.plot(x, y, color=st["color"], lw=0.9, zorder=2)
        ax.set_xlim(0, 20)
        ax.set_ylim(0, 520)
        ax.set_yticks([0, 200, 400])
        ax.grid(axis="y", color=GRID, lw=0.5, zorder=0)
        ax.text(0.008, 0.07, st["label"], transform=ax.transAxes, ha="left", va="bottom", fontsize=7.3, color=INK,
                bbox=dict(fc="white", ec="none", pad=0.8))
        if row < len(CONFIGS) - 1:
            ax.tick_params(labelbottom=False)
        else:
            ax.set_xlabel("Time (s)")
        if row == 0:
            ax.set_title("(a) Throughput over time, mean of 5 runs", loc="left", color=INK, fontsize=8)
            ax.legend(handles=[Patch(facecolor=SHADE, alpha=0.35, label="checkpoint (5 runs overlaid)")], loc="lower right",
                      frameon=False, borderaxespad=0.1, fontsize=6.8)
    fig.text(0.04, 0.5, "Throughput (K ops/s)", rotation=90, va="center", ha="center", color=INK, fontsize=8)

    ax = fig.add_subplot(gs[:, 1])
    base = statistics.mean(r["totalOps"] / r["runS"] / 1e3 for r in data["baseline"])
    for i, cfg in enumerate(CONFIGS):
        st = STYLE[cfg]
        vals = [r["totalOps"] / r["runS"] / 1e3 for r in data[cfg]]
        mean = statistics.mean(vals)
        yy = len(CONFIGS) - 1 - i
        ax.scatter(vals, [yy] * len(vals), s=14, facecolors=st["face"], edgecolors=st["color"], linewidths=0.8, zorder=3,
                   alpha=0.9)
        ax.vlines(mean, yy - 0.28, yy + 0.28, color=INK, lw=1.4, zorder=4)
        delta = "" if cfg == "baseline" else f" ({100 * (mean / base - 1):+.1f}%)"
        ax.text(mean, yy + 0.33, f"{mean:.1f}{delta}", ha="center", va="bottom", fontsize=6.8, color=INK)
    ax.set_yticks(range(len(CONFIGS)))
    ax.set_yticklabels([STYLE[c]["label"] for c in reversed(CONFIGS)])
    ax.tick_params(axis="y", length=0)
    ax.set_ylim(-0.6, len(CONFIGS) - 0.2)
    ax.set_xlim(395, 450)
    ax.set_xticks([400, 420, 440])
    ax.set_xlabel("K ops/s over 20 s")
    ax.grid(axis="x", color=GRID, lw=0.5, zorder=0)
    ax.spines["left"].set_visible(False)
    ax.set_title("(b) Over the 20 s run", loc="left", color=INK, fontsize=8)

    for ext in ("pdf", "png"):
        fig.savefig(os.path.join(HERE, f"paper1_fourway_throughput.{ext}"), bbox_inches="tight")
    plt.close(fig)
    for cfg in CONFIGS:
        vals = [r["totalOps"] / r["runS"] / 1e3 for r in data[cfg]]
        print(f"{cfg:10s} whole-run {statistics.mean(vals):.1f} K ops/s  runs {[round(v, 1) for v in vals]}")


if __name__ == "__main__":
    main()
