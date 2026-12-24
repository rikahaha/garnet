#!/usr/bin/env python3
"""Paper 1 read-heavy scaling: throughput against the number of clients, Garnet vs views + pooling, from
throughput/results_cygnus_readheavy/main (every client count found there is plotted, so new counts appear when their runs are
added). Disk-stall runs in make_paper1_readheavy_fig.DROP are left out.

paper1_readheavy_scaling (columns: 1% and 5% writes)
  top:    whole-run throughput (completed commands / 45 s, 6 checkpoints): mean, error bar = min-max over runs,
          label = change of views + pooling vs Garnet;
  bottom: throughput during checkpoints as % of the run's normal throughput (mean over all checkpoint windows),
          error bar = min-max over windows.
x axis: clients, log2 scale.

Writes PDF (TrueType fonts) and PNG next to this script.
"""
import glob, os, re, statistics

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D

from make_paper1_readheavy_fig import HERE, INK, QUIET, GRID, STYLE, RESULTS, runs, whole, windows

CONFIGS = ("baseline", "viewpooled")
READPCT = (99, 95)


def clients():
    found = {int(re.search(r"_c(\d+)_", p)[1]) for p in glob.glob(os.path.join(RESULTS, "main", "*.json"))}
    return sorted(found)


def series(cfg, rp, cs):
    thr, ret = [], []
    for c in cs:
        rs = runs("main", cfg, c, rp)
        w = [whole(r) for r in rs]  # K ops/s
        k = [x[0] for r in rs for x in windows(r)]
        thr.append((statistics.mean(w), min(w), max(w), len(rs)))
        ret.append((statistics.mean(k), min(k), max(k)))
    return thr, ret


def line(ax, cs, pts, cfg):
    st = STYLE[cfg]
    m = [p[0] for p in pts]
    err = [[p[0] - p[1] for p in pts], [p[2] - p[0] for p in pts]]
    ax.errorbar(cs, m, yerr=err, color=st["color"], lw=1.3, capsize=2.5, capthick=0.8, elinewidth=0.8, zorder=3,
                marker="o", ms=5, mfc=st["face"], mec=st["color"], mew=1.1)


def main():
    cs = clients()
    fig, axes = plt.subplots(2, 2, figsize=(7.0, 4.4), sharex=True,
                             gridspec_kw=dict(hspace=0.3, wspace=0.25, height_ratios=[1.15, 1]))
    for col, rp in enumerate(READPCT):
        data = {cfg: series(cfg, rp, cs) for cfg in CONFIGS}
        ax = axes[0, col]
        for cfg in CONFIGS:
            line(ax, cs, data[cfg][0], cfg)
        for i, c in enumerate(cs):
            b, v = data["baseline"][0][i][0], data["viewpooled"][0][i]
            ax.text(c, v[2] + 90, f"{100 * (v[0] / b - 1):+.1f}%", ha="center", va="bottom", fontsize=6.8, color=INK)
        ax.set_ylim(0, 2000)
        ax.set_title(f"{100 - rp}% writes", loc="left", color=INK, fontsize=8.5, fontweight="bold")
        if col == 0:
            ax.set_ylabel("Whole-run throughput\n(K ops/s, 6 checkpoints in 45 s)")
        ax.grid(axis="y", color=GRID, lw=0.5, zorder=0)

        ax = axes[1, col]
        for cfg in CONFIGS:
            line(ax, cs, data[cfg][1], cfg)
        ax.axhline(100, color=QUIET, lw=0.6, ls=(0, (3, 2)), zorder=1)
        ax.set_ylim(0, 120)
        ax.set_yticks([0, 25, 50, 75, 100])
        if col == 0:
            ax.set_ylabel("Throughput during\ncheckpoints (% of normal)")
        ax.grid(axis="y", color=GRID, lw=0.5, zorder=0)
        ax.set_xscale("log", base=2)
        ax.set_xticks(cs)
        ax.set_xticklabels([str(c) for c in cs])
        ax.minorticks_off()
        ax.set_xlim(cs[0] / 1.5, cs[-1] * 1.5)
        ax.set_xlabel("Clients")
    handles = [Line2D([], [], color=STYLE[c]["color"], lw=1.3, marker="o", ms=5, mfc=STYLE[c]["face"],
                      mec=STYLE[c]["color"], mew=1.1, label=STYLE[c]["label"]) for c in CONFIGS]
    handles.append(Line2D([], [], color=QUIET, lw=0.8, marker="_", ms=6, label="min–max"))
    fig.legend(handles=handles, loc="lower center", ncol=3, frameon=False, bbox_to_anchor=(0.5, -0.04))
    for ext in ("pdf", "png"):
        fig.savefig(os.path.join(HERE, f"paper1_readheavy_scaling.{ext}"), bbox_inches="tight")
    plt.close(fig)


if __name__ == "__main__":
    main()
