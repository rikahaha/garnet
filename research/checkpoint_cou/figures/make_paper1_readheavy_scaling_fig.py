#!/usr/bin/env python3
"""Paper 1 read-heavy scaling: throughput against the number of clients, Garnet vs views + pooling, from
throughput/results_cygnus_readheavy/main (16, 64, 128 clients) and throughput/results_cygnus_readheavy_scaling/main (1, 4, 8,
32 clients; same build, workload and settings, run on 2026-12-24). Every client count found in these directories is plotted.
Disk-stall runs in make_paper1_readheavy_fig.DROP are left out.

paper1_readheavy_scaling (columns: 1% and 5% writes)
  top:    whole-run throughput (completed commands / 45 s, 6 checkpoints): mean, error bar = min-max over runs;
          the area between the two means is shaded and the gap is labeled at the two largest client counts;
  middle: whole-run gain of views + pooling over Garnet (ratio of the means, %);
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

from make_paper1_readheavy_fig import HERE, INK, QUIET, GRID, STYLE, RESULTS, DROP, ta, whole, windows

DIRS = [os.path.join(RESULTS, "main"), os.path.join(RESULTS + "_scaling", "main")]


def runs(cfg, c, rp):
    out = []
    for d in DIRS:
        for p in sorted(glob.glob(os.path.join(d, f"{cfg}_c{c}_rp{rp}_r*.json"))):
            if os.path.basename(p)[:-5] not in DROP:
                out.append(ta.load(p[:-5]))
    return out

CONFIGS = ("baseline", "viewpooled")
READPCT = (99, 95)


def clients():
    found = {int(re.search(r"_c(\d+)_", p)[1]) for d in DIRS for p in glob.glob(os.path.join(d, "*.json"))}
    return sorted(found)


def series(cfg, rp, cs):
    thr, ret = [], []
    for c in cs:
        rs = runs(cfg, c, rp)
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
    fig, axes = plt.subplots(3, 2, figsize=(7.0, 6.2), sharex=True,
                             gridspec_kw=dict(hspace=0.3, wspace=0.25, height_ratios=[1.9, 0.65, 0.95]))
    for col, rp in enumerate(READPCT):
        data = {cfg: series(cfg, rp, cs) for cfg in CONFIGS}
        ax = axes[0, col]
        for cfg in CONFIGS:
            line(ax, cs, data[cfg][0], cfg)
        lo, hi = [p[0] for p in data["baseline"][0]], [p[0] for p in data["viewpooled"][0]]
        ax.fill_between(cs, lo, hi, color=STYLE["viewpooled"]["color"], alpha=0.15, lw=0, zorder=1)
        for c, b, v in list(zip(cs, lo, hi))[-2:]:          # label the absolute gap at the two largest client counts
            ax.annotate(f"+{v - b:.0f}K", xy=(c, (b + v) / 2), xytext=(-7, 0), textcoords="offset points",
                        ha="right", va="center", fontsize=6.8, color=STYLE["viewpooled"]["color"], fontweight="bold")
        ax.set_ylim(0, 1900)
        ax.set_yticks([0, 250, 500, 750, 1000, 1250, 1500, 1750])
        ax.set_title(f"{100 - rp}% writes", loc="left", color=INK, fontsize=8.5, fontweight="bold")
        if col == 0:
            ax.set_ylabel("Whole-run throughput\n(K ops/s, 45 s, 6 checkpoints)")
        ax.grid(axis="y", color=GRID, lw=0.5, zorder=0)

        ax = axes[1, col]
        base = [p[0] for p in data["baseline"][0]]
        gain = [100 * (v[0] / b - 1) for v, b in zip(data["viewpooled"][0], base)]
        ax.plot(cs, gain, color=STYLE["viewpooled"]["color"], lw=1.3, marker="o", ms=5, zorder=3)
        for c, g in zip(cs, gain):
            ax.text(c, g + 1.6, f"{g:.1f}", ha="center", va="bottom", fontsize=6.3, color=INK)
        ax.axhline(0, color=QUIET, lw=0.6, zorder=1)
        ax.set_ylim(0, 22)
        ax.set_yticks([0, 5, 10, 15, 20])
        if col == 0:
            ax.set_ylabel("Gain (%)")
        ax.grid(axis="y", color=GRID, lw=0.5, zorder=0)

        ax = axes[2, col]
        for cfg in CONFIGS:
            line(ax, cs, data[cfg][1], cfg)
        ax.axhline(100, color=QUIET, lw=0.6, ls=(0, (3, 2)), zorder=1)
        ax.set_ylim(0, 120)
        ax.set_yticks([0, 25, 50, 75, 100])
        if col == 0:
            ax.set_ylabel("During checkpoints\n(% of reference)")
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
    for col, rp in enumerate(READPCT):
        print(f"{100 - rp}% writes")
        for i, c in enumerate(cs):
            b, v = series("baseline", rp, [c]), series("viewpooled", rp, [c])
            print(f"  c={c:3d}  whole {b[0][0][0]:.0f} -> {v[0][0][0]:.0f} K ops/s ({100 * (v[0][0][0] / b[0][0][0] - 1):+.1f}%)"
                  f"  ckpt {b[1][0][0]:.0f}% -> {v[1][0][0]:.0f}%  runs {b[0][0][3]}/{v[0][0][3]}")
    fig.align_ylabels(axes[:, 0])
    fig.legend(handles=handles, loc="lower center", ncol=3, frameon=False, bbox_to_anchor=(0.5, 0.0))
    for ext in ("pdf", "png"):
        fig.savefig(os.path.join(HERE, f"paper1_readheavy_scaling.{ext}"), bbox_inches="tight")
    plt.close(fig)


if __name__ == "__main__":
    main()
