#!/usr/bin/env python3
"""Paper 1 four-way comparison figure from throughput/results_cygnus_extra_32g (cygnus, 2026-12-16, build dde7add on
ckpt-cou-measure: ckpt-cou algorithm code plus GC sampling).

Setup: 20 sorted sets of 10^6 members, 16 clients, pipeline 1, 50% ZINCRBY / 50% ZSCORE on uniform random members, 20 s per run
with BGSAVE at 5 s and 12 s, -m 32g (no eviction), 5 runs per configuration (10 checkpoint windows).
Configurations: baseline (unmodified Garnet), pooled (TSAVORITE_SERIALIZE_POOLED=1 only), view (GARNET_SORTEDSET_MEMBER_CHECKPOINT=1),
viewpooled (both).

paper1_fourway  four panels:
  (a) throughput during each checkpoint as % of the run's steady state: bar = mean of 10 windows, dots = windows;
  (b) checkpoint duration: bar = mean of 10 windows, dots = windows;
  (c) peak server RSS after the first BGSAVE: bar = mean of 5 runs, dots = runs; outlined tick = mean RSS before the first BGSAVE;
  (d) bytes allocated inside the two checkpoint windows of a run: bar = mean of 5 runs, dots = runs.

Writes PDF (TrueType fonts) and PNG next to this script.
"""
import os, random, statistics, sys

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.patches import Patch
import matplotlib.patheffects as pe

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "throughput"))
import paper1_extra_tables as pt  # noqa: E402

RESULTS = os.path.join(HERE, "..", "throughput", "results_cygnus_extra_32g", "fourway")

INK, QUIET, GRID = "#1f1f1f", "#5f5f5f", "#e6e6e6"
# Same encoding as the other paper 1 figures; pooling only is "Garnet + pooling": dark gray, solid.
STYLE = {
    "baseline":   {"label": "Garnet",            "color": "#8a8a8a", "face": "white",   "hatch": "////"},
    "pooled":     {"label": "Pooling only",     "color": "#4d4d4d", "face": "#4d4d4d", "hatch": ""},
    "view":       {"label": "Views",             "color": "#eb6834", "face": "#eb6834", "hatch": ""},
    "viewpooled": {"label": "Views + pooling",  "color": "#2a78d6", "face": "#2a78d6", "hatch": ""},
}
CONFIGS = list(STYLE)
TICK = [pe.Stroke(linewidth=2.8, foreground=INK), pe.Normal()]   # white line with a dark outline: visible on every fill

plt.rcParams.update({
    "font.family": "DejaVu Sans", "font.size": 8, "axes.labelsize": 8, "axes.titlesize": 8.5, "xtick.labelsize": 7,
    "ytick.labelsize": 7.5, "legend.fontsize": 7.5, "axes.edgecolor": QUIET, "axes.labelcolor": INK, "xtick.color": QUIET,
    "ytick.color": QUIET, "axes.spines.top": False, "axes.spines.right": False, "axes.linewidth": 0.6,
    "pdf.fonttype": 42, "ps.fonttype": 42, "savefig.dpi": 300,
})


def bars(ax, values, fmt, ylim, title, unit, label_pad):
    """One bar per configuration (mean) with the individual observations as dots."""
    rng = random.Random(1)
    for i, cfg in enumerate(CONFIGS):
        st, vals = STYLE[cfg], values[cfg]
        mean = statistics.mean(vals)
        ax.bar(i, mean, 0.62, color=st["face"], edgecolor=st["color"], hatch=st["hatch"], lw=0.8, zorder=2)
        xs = [i + rng.uniform(-0.17, 0.17) for _ in vals]
        ax.scatter(xs, vals, s=6, facecolors="white", edgecolors=INK, linewidths=0.5, zorder=4)
        ax.text(i, max(max(vals), mean) + label_pad, fmt.format(mean), ha="center", va="bottom", fontsize=6.8, color=INK)
    ax.set_xticks([])
    ax.set_xlim(-0.6, len(CONFIGS) - 0.4)
    ax.set_ylim(*ylim)
    ax.set_title(title, color=INK, loc="left", fontsize=8)
    ax.set_ylabel(unit)
    ax.grid(axis="y", color=GRID, lw=0.5, zorder=0)
    ax.set_axisbelow(True)


def main():
    data = pt.fourway(RESULTS)
    fig, axes = plt.subplots(1, 4, figsize=(7.0, 2.25))

    bars(axes[0], {c: data[c]["ret"] for c in CONFIGS}, "{:.0f}", (0, 125),
         "(a) Checkpoint throughput", "% of steady state", 3)
    axes[0].axhline(100, color=QUIET, lw=0.6, ls=":", zorder=1)
    axes[0].set_yticks([0, 25, 50, 75, 100])

    bars(axes[1], {c: [d / 1000 for d in data[c]["dur"]] for c in CONFIGS}, "{:.2f}", (0, 2.4),
         "(b) Checkpoint duration", "Seconds", 0.06)

    bars(axes[2], {c: [m / 1024 for m in data[c]["rss_peak"]] for c in CONFIGS}, "{:.1f}", (0, 7.2),
         "(c) Peak server RSS", "GiB", 0.15)
    for i, cfg in enumerate(CONFIGS):
        pre = statistics.mean(data[cfg]["rss_pre"]) / 1024
        axes[2].hlines(pre, i - 0.3, i + 0.3, color="white", lw=1.0, zorder=6, path_effects=TICK)
    axes[2].legend(handles=[Line2D([0], [0], color="white", lw=1.0, path_effects=TICK, label="before checkpoint")],
                   loc="upper left", frameon=False, handlelength=1.4, borderaxespad=0.1, fontsize=6.8)

    bars(axes[3], {c: [a / 1024 for a in data[c]["alloc_ck"]] for c in CONFIGS}, "{:.2f}", (0, 4.2),
         "(d) Allocated in checkpoints", "GiB per run", 0.1)

    handles = [Patch(facecolor=STYLE[c]["face"], edgecolor=STYLE[c]["color"], hatch=STYLE[c]["hatch"], label=STYLE[c]["label"])
               for c in CONFIGS]
    fig.legend(handles=handles, loc="upper center", bbox_to_anchor=(0.5, 1.07), ncol=4, frameon=False, handlelength=1.6,
               columnspacing=1.6)
    fig.tight_layout(w_pad=1.6)
    for ext in ("pdf", "png"):
        fig.savefig(os.path.join(HERE, f"paper1_fourway.{ext}"), bbox_inches="tight")
    plt.close(fig)

    for c in CONFIGS:
        d = data[c]
        print(f"{c:10s} ret {statistics.mean(d['ret']):.1f}%  dur {statistics.mean(d['dur']):.0f} ms  "
              f"rss pre {statistics.mean(d['rss_pre']):.0f} peak {statistics.mean(d['rss_peak']):.0f} MiB  "
              f"alloc {statistics.mean(d['alloc_ck']):.0f} MB")


if __name__ == "__main__":
    main()
