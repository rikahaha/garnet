#!/usr/bin/env python3
"""Paper 1 (snapshot views + pooled serialization) figures from throughput/results_cygnus (cygnus, 2026-11-25, build 9cf889d).

Setup of those runs: 20 sorted sets of 10^5 or 10^6 members, 16 clients, pipeline 1, 50% ZINCRBY / 50% ZSCORE on uniform
random members, 20 s per run with BGSAVE at 5 s and 12 s, 3 runs per configuration (6 checkpoints).
Configurations: baseline (unmodified Garnet), view (GARNET_SORTEDSET_MEMBER_CHECKPOINT=1), viewpooled (+ TSAVORITE_SERIALIZE_POOLED=1).

paper1_timeline        throughput per 100 ms, 10^6 members, run 1 of each configuration; checkpoints shaded.
paper1_during_ckpt     throughput during each checkpoint (ckpt_prepare .. ckpt_flushed) as % of steady state; bar = mean of the
                       6 checkpoints, whisker = min..max; panels 10^5 and 10^6 members.
paper1_latency         p99.9 and maximum request latency during each checkpoint (log scale); dot = one checkpoint, bar = median.

Writes PDF (TrueType fonts) and PNG next to this script.
"""
import os, statistics, sys

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Patch
from matplotlib.lines import Line2D

HERE = os.path.dirname(os.path.abspath(__file__))
RESULTS = os.path.join(HERE, "..", "throughput", "results_cygnus")
sys.path.insert(0, os.path.join(HERE, "..", "throughput"))
import throughput_analyze as ta  # noqa: E402

INK, QUIET, GRID, SHADE = "#1f1f1f", "#5f5f5f", "#e6e6e6", "#d9d9d9"
STYLE = {
    "baseline":   {"label": "Garnet (unmodified)", "color": "#8a8a8a", "face": "white",   "hatch": "////", "ls": "--", "marker": "s"},
    "view":       {"label": "Views",               "color": "#eb6834", "face": "#eb6834", "hatch": "",     "ls": "-",  "marker": "^"},
    "viewpooled": {"label": "Views + pooling",     "color": "#2a78d6", "face": "#2a78d6", "hatch": "",     "ls": "-",  "marker": "o"},
}
CONFIGS = list(STYLE)
SIZES = [(100000, "10$^5$ members per set"), (1000000, "10$^6$ members per set")]
REPS = (1, 2, 3)

plt.rcParams.update({
    "font.family": "DejaVu Sans", "font.size": 8, "axes.labelsize": 8, "axes.titlesize": 8.5, "xtick.labelsize": 7.5,
    "ytick.labelsize": 7.5, "legend.fontsize": 7.5, "axes.edgecolor": QUIET, "axes.labelcolor": INK, "xtick.color": QUIET,
    "ytick.color": QUIET, "axes.spines.top": False, "axes.spines.right": False, "axes.linewidth": 0.6,
    "pdf.fonttype": 42, "ps.fonttype": 42, "savefig.dpi": 300,
})


def prefix(cfg, members, rep):
    return os.path.join(RESULTS, f"{cfg}_m{members}_r{rep}")


def per_checkpoint(cfg, members):
    """[(throughput % of steady, p99.9 ms, max ms)] for the 6 checkpoints of a configuration."""
    out = []
    for rep in REPS:
        d = ta.load(prefix(cfg, members, rep))
        steady = [(500, d["saveIssuedMs"][0])] + ([(d["ckpts"][-1][1] + 1000, d["runS"] * 1000)] if d["ckpts"] else [])
        s = ta.summarize(d, steady)["kops"]
        for w in d["ckpts"]:
            c = ta.summarize(d, [w])
            out.append((c["kops"] / s * 100, c["p999"] / 1000, c["max"] / 1000))
    return out


def save(fig, name):
    for ext in ("pdf", "png"):
        fig.savefig(os.path.join(HERE, f"{name}.{ext}"), bbox_inches="tight")
    plt.close(fig)


def fig_timeline(members=1000000, rep=1):
    fig, axes = plt.subplots(3, 1, figsize=(3.4, 3.0), sharex=True, sharey=True)
    for ax, cfg in zip(axes, CONFIGS):
        d = ta.load(prefix(cfg, members, rep))
        tl = d["timeline"]
        step = 100 // d["timelineMs"]
        y = [sum(tl[i:i + step]) * (1000 / 100) / 1e3 for i in range(0, len(tl) - step + 1, step)]  # K ops/s per 100 ms
        x = [i * 0.1 + 0.05 for i in range(len(y))]
        for a, b in d["ckpts"]:
            ax.axvspan(a / 1000, b / 1000, color=SHADE, alpha=0.7, lw=0, zorder=0)
        st = STYLE[cfg]
        ax.plot(x, y, color=st["color"], lw=0.9, ls="-", zorder=2)
        ax.set_ylim(0, 560)
        ax.set_yticks([0, 250, 500])
        ax.grid(axis="y", color=GRID, lw=0.5, zorder=0)
        ax.text(0.01, 0.06, st["label"], transform=ax.transAxes, ha="left", va="bottom", color=INK, fontsize=7.5,
                bbox=dict(fc="white", ec="none", pad=1))
    axes[1].set_ylabel("Throughput (K ops/s)")
    axes[-1].set_xlabel("Time (s)")
    axes[-1].set_xlim(0, d["runS"])
    axes[0].legend(handles=[Patch(facecolor=SHADE, alpha=0.7, label="checkpoint")], loc="lower right", frameon=False,
                   borderaxespad=0.1, fontsize=7)
    fig.tight_layout(h_pad=0.3)
    save(fig, "paper1_timeline")


def fig_during_ckpt():
    fig, ax = plt.subplots(figsize=(3.4, 2.1))
    width = 0.24
    for i, (members, label) in enumerate(SIZES):
        for j, cfg in enumerate(CONFIGS):
            st = STYLE[cfg]
            vals = [r[0] for r in per_checkpoint(cfg, members)]
            mean = sum(vals) / len(vals)
            x = i + (j - 1) * (width + 0.03)
            ax.bar(x, mean, width, color=st["face"], edgecolor=st["color"], hatch=st["hatch"], lw=0.8, zorder=2)
            ax.vlines(x, min(vals), max(vals), color=INK, lw=0.7, zorder=3)
            ax.text(x, max(vals) + 2.5, f"{mean:.0f}", ha="center", va="bottom", fontsize=6.5, color=QUIET)
    ax.axhline(100, color=QUIET, lw=0.6, ls=":", zorder=1)
    ax.set_xticks(range(len(SIZES)))
    ax.set_xticklabels([l for _, l in SIZES])
    ax.set_ylim(0, 125)
    ax.set_yticks([0, 25, 50, 75, 100])
    ax.set_ylabel("Throughput during checkpoint\n(% of steady state)")
    ax.grid(axis="y", color=GRID, lw=0.5, zorder=0)
    handles = [Patch(facecolor=STYLE[c]["face"], edgecolor=STYLE[c]["color"], hatch=STYLE[c]["hatch"], label=STYLE[c]["label"])
               for c in CONFIGS]
    ax.legend(handles=handles, loc="upper center", bbox_to_anchor=(0.5, 1.2), ncol=3, frameon=False, handlelength=1.4,
              columnspacing=1.0)
    fig.tight_layout()
    save(fig, "paper1_during_ckpt")


def fig_latency():
    fig, axes = plt.subplots(1, 2, figsize=(3.4, 2.2), sharey=True)
    for ax, (metric, title) in zip(axes, ((1, "p99.9 latency"), (2, "Maximum latency"))):
        for i, (members, label) in enumerate(SIZES):
            for j, cfg in enumerate(CONFIGS):
                st = STYLE[cfg]
                vals = [max(r[metric], 0.01) for r in per_checkpoint(cfg, members)]
                x = i + (j - 1) * 0.27
                ax.scatter([x] * len(vals), vals, s=9, marker=st["marker"], facecolors=st["face"], edgecolors=st["color"],
                           linewidths=0.7, zorder=3)
                med = statistics.median(vals)
                ax.hlines(med, x - 0.1, x + 0.1, color=INK, lw=1.0, zorder=4)
        ax.set_yscale("log")
        ax.set_ylim(0.03, 3000)
        ax.set_xticks(range(len(SIZES)))
        ax.set_xticklabels(["10$^5$", "10$^6$"])
        ax.set_xlabel("Members per set")
        ax.set_title(title, color=INK)
        ax.grid(axis="y", color=GRID, lw=0.5, zorder=0)
    axes[0].set_ylabel("Latency during checkpoint (ms)")
    handles = [Line2D([0], [0], marker=STYLE[c]["marker"], ls="", mfc=STYLE[c]["face"], mec=STYLE[c]["color"], ms=4,
                      label=STYLE[c]["label"]) for c in CONFIGS]
    handles.append(Line2D([0], [0], color=INK, lw=1.0, label="median"))
    fig.legend(handles=handles, loc="upper center", bbox_to_anchor=(0.53, 1.1), ncol=4, frameon=False, handlelength=1.0,
               columnspacing=0.8, fontsize=7)
    fig.tight_layout()
    save(fig, "paper1_latency")


if __name__ == "__main__":
    fig_timeline()
    fig_during_ckpt()
    fig_latency()
    for cfg in CONFIGS:
        for members, _ in SIZES:
            r = per_checkpoint(cfg, members)
            print(f"{cfg:10s} {members:>7}: during {[round(x[0]) for x in r]}  p99.9 ms {[round(x[1], 2) for x in r]}  max ms {[round(x[2]) for x in r]}")
