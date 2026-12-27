#!/usr/bin/env python3
"""Paper 1 read-heavy figures, from throughput/results_cygnus_readheavy (run_paper1_readheavy.sh: 20 x 10^6 members,
1% or 5% ZINCRBY, rest ZSCORE, 45 s with BGSAVE every 7 s from 5 s, -m 32g, 5 runs per cell).

Three runs in which a checkpoint stalled on disk I/O for 50-457 s are left out (see the results' RESULTS.md):
baseline_c128_rp99_r3, pooled_c128_rp99_r3, pooled_c128_rp99_r4.

paper1_readheavy
  (a) throughput per 100 ms at 1% writes and 64 clients, mean of the 5 runs; checkpoint windows of each run shaded lightly;
  (b) throughput during each checkpoint as % of the run's own reference throughput outside checkpoints ("normal throughput";
      reference as in readheavy_tables.py):
      dots = checkpoint windows (6 per run), bar mark = mean;
  (c) whole-run throughput relative to the mean of Garnet in the same cell: dots = runs, bar mark = mean, label = mean change.

paper1_readheavy_ablation (128 clients)
  (a) throughput during checkpoints as in (b) above, four configurations;
  (b) checkpoint duration.

Writes PDF (TrueType fonts) and PNG next to this script.
"""
import glob, os, random, statistics, sys

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.patches import Patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "throughput"))
import throughput_analyze as ta  # noqa: E402

RESULTS = os.path.join(HERE, "..", "throughput", "results_cygnus_readheavy")
DROP = {"baseline_c128_rp99_r3", "pooled_c128_rp99_r3", "pooled_c128_rp99_r4"}
INK, QUIET, GRID, SHADE = "#1f1f1f", "#5f5f5f", "#e6e6e6", "#9a9a9a"
STYLE = {
    "baseline":   {"label": "Original",          "color": "#8a8a8a", "face": "white"},
    "pooled":     {"label": "Pooling only",    "color": "#4d4d4d", "face": "#4d4d4d"},
    "view":       {"label": "View",           "color": "#eb6834", "face": "#eb6834"},
    "viewpooled": {"label": "View + Pooling", "color": "#2a78d6", "face": "#2a78d6"},
}
CLIENTS = [16, 64, 128]
READPCT = [99, 95]

plt.rcParams.update({
    "font.family": "DejaVu Sans", "font.size": 8, "axes.labelsize": 8, "axes.titlesize": 8.5, "xtick.labelsize": 7.5,
    "ytick.labelsize": 7.5, "legend.fontsize": 7.5, "axes.edgecolor": QUIET, "axes.labelcolor": INK, "xtick.color": QUIET,
    "ytick.color": QUIET, "axes.spines.top": False, "axes.spines.right": False, "axes.linewidth": 0.6,
    "pdf.fonttype": 42, "ps.fonttype": 42, "savefig.dpi": 300,
})


def runs(sub, cfg, c, rp):
    out = []
    for p in sorted(glob.glob(os.path.join(RESULTS, sub, f"{cfg}_c{c}_rp{rp}_r*.json"))):
        if os.path.basename(p)[:-5] not in DROP:
            out.append(ta.load(p[:-5]))
    return out


def windows(d):
    """Per checkpoint: (throughput % of the run's reference, duration ms)."""
    ref = ta.summarize(d, [(500, d["saveIssuedMs"][0]), (d["ckpts"][-1][1] + 1000, d["runS"] * 1000)])["kops"]
    return [(100 * ta.summarize(d, [(a, b)])["kops"] / ref, b - a) for a, b in d["ckpts"]]


def whole(d):
    return d["totalOps"] / d["runS"] / 1e3


def dots(ax, x, vals, cfg, rng, width=0.22, size=7):
    st = STYLE[cfg]
    xs = [x + rng.uniform(-width / 2, width / 2) for _ in vals]
    ax.scatter(xs, vals, s=size, facecolors=st["face"], edgecolors=st["color"], linewidths=0.6, alpha=0.75, zorder=3)
    m = statistics.mean(vals)
    ax.hlines(m, x - width / 2 - 0.06, x + width / 2 + 0.06, color=INK, lw=1.4, zorder=4)
    return m


def cell_axis(ax):
    """x positions: 1% writes at 0..2, 5% writes at 3.6..5.6."""
    pos = {}
    for g, rp in enumerate(READPCT):
        for i, c in enumerate(CLIENTS):
            pos[(rp, c)] = g * 3.6 + i
    ax.set_xticks([pos[k] for k in pos])
    ax.set_xticklabels([str(c) for _ in READPCT for c in CLIENTS])
    ax.set_xlim(-0.6, 3.6 + 2.6)
    for g, rp in enumerate(READPCT):
        ax.text(g * 3.6 + 1, -0.15, f"{100 - rp}% writes", transform=ax.get_xaxis_transform(), ha="center", va="top",
                fontsize=7.5, color=INK)
    ax.axvline(2.8, color=GRID, lw=0.8, zorder=0)
    return pos


def main_fig():
    rng = random.Random(7)
    fig = plt.figure(figsize=(7.0, 4.6))
    outer = fig.add_gridspec(2, 1, height_ratios=[1.6, 2.0], hspace=0.42)
    top = outer[0].subgridspec(2, 1, hspace=0.18)
    bottom = outer[1].subgridspec(1, 2, wspace=0.3)

    # (a) timeline
    tl = {cfg: runs("main", cfg, 64, 99) for cfg in ("baseline", "viewpooled")}
    for row, cfg in enumerate(tl):
        ax = fig.add_subplot(top[row])
        rs, st = tl[cfg], STYLE[cfg]
        step = 100 // rs[0]["timelineMs"]
        n = min(len(r["timeline"]) for r in rs) // step
        y = [statistics.mean(sum(r["timeline"][i * step:(i + 1) * step]) * 10 / 1e6 for r in rs) for i in range(n)]
        x = [i * 0.1 + 0.05 for i in range(n)]
        for r in rs:
            for a, b in r["ckpts"]:
                ax.axvspan(a / 1000, b / 1000, color=SHADE, alpha=0.12, lw=0, zorder=0)
        ax.plot(x, y, color=st["color"], lw=0.8, zorder=2)
        ax.set_xlim(0, 45)
        ax.set_ylim(0, 1.75)
        ax.set_yticks([0, 0.5, 1.0, 1.5])
        ax.grid(axis="y", color=GRID, lw=0.5, zorder=0)
        ax.text(0.005, 0.07, st["label"], transform=ax.transAxes, ha="left", va="bottom", fontsize=7.3, color=INK,
                bbox=dict(fc="white", ec="none", pad=0.8))
        if row == 0:
            ax.tick_params(labelbottom=False)
            ax.set_title("(a) Throughput over time, 1% writes, 64 clients, mean of 5 runs", loc="left", color=INK,
                         fontsize=8)
            ax.legend(handles=[Patch(facecolor=SHADE, alpha=0.35, label="checkpoint (5 runs overlaid)")],
                      loc="lower right", frameon=False, borderaxespad=0.1, fontsize=6.8)
        else:
            ax.set_xlabel("Time (s)", labelpad=1)
            ax.set_ylabel("Throughput (M ops/s)", y=1.09)

    # (b) checkpoint-window throughput
    ax = fig.add_subplot(bottom[0])
    pos = cell_axis(ax)
    for (rp, c), x in pos.items():
        ms = []
        for k, cfg in enumerate(("baseline", "viewpooled")):
            vals = [w[0] for r in runs("main", cfg, c, rp) for w in windows(r)]
            ms.append(dots(ax, x + (k - 0.5) * 0.42, vals, cfg, rng, width=0.3))
        ax.text(x, 121, f"{ms[0]:.0f}→{ms[1]:.0f}", ha="center", va="bottom", fontsize=5.9, color=INK)
    ax.axhline(100, color=QUIET, lw=0.6, ls=(0, (3, 2)), zorder=1)
    ax.set_ylim(-5, 132)
    ax.set_yticks([0, 25, 50, 75, 100])
    ax.set_ylabel("% of reference throughput")
    ax.grid(axis="y", color=GRID, lw=0.5, zorder=0)
    ax.set_title("(b) Throughput during each checkpoint", loc="left", color=INK, fontsize=8)
    ax.text(-0.02, -0.035, "clients", transform=ax.transAxes, ha="right", va="top", fontsize=7, color=QUIET)

    # (c) whole-run throughput relative to Garnet
    ax = fig.add_subplot(bottom[1])
    pos = cell_axis(ax)
    for (rp, c), x in pos.items():
        base = statistics.mean(whole(r) for r in runs("main", "baseline", c, rp))
        for k, cfg in enumerate(("baseline", "viewpooled")):
            vals = [100 * (whole(r) / base - 1) for r in runs("main", cfg, c, rp)]
            m = dots(ax, x + (k - 0.5) * 0.42, vals, cfg, rng, width=0.2, size=10)
            if cfg == "viewpooled":
                ax.text(x + 0.21, max(vals) + 0.8, f"{m:+.1f}%", ha="center", va="bottom", fontsize=6.3, color=INK)
    ax.axhline(0, color=QUIET, lw=0.6, zorder=1)
    ax.set_ylim(-8, 24)
    ax.set_yticks([-5, 0, 5, 10, 15, 20])
    ax.set_ylabel("Change vs Original (%)")
    ax.grid(axis="y", color=GRID, lw=0.5, zorder=0)
    ax.set_title("(c) Over the 45 s run (6 checkpoints)", loc="left", color=INK, fontsize=8)
    ax.text(-0.02, -0.035, "clients", transform=ax.transAxes, ha="right", va="top", fontsize=7, color=QUIET)

    handles = [Line2D([], [], ls="", marker="o", ms=4.5, mfc=STYLE[c]["face"], mec=STYLE[c]["color"], mew=0.8,
                      label=STYLE[c]["label"]) for c in ("baseline", "viewpooled")]
    handles.append(Line2D([], [], color=INK, lw=1.4, label="mean"))
    fig.legend(handles=handles, loc="lower center", ncol=3, frameon=False, bbox_to_anchor=(0.5, -0.04))
    for ext in ("pdf", "png"):
        fig.savefig(os.path.join(HERE, f"paper1_readheavy.{ext}"), bbox_inches="tight")
    plt.close(fig)


def ablation_fig():
    rng = random.Random(11)
    cfgs = list(STYLE)
    fig, axes = plt.subplots(1, 2, figsize=(7.0, 2.3), gridspec_kw=dict(wspace=0.3))
    for col, (title, idx, ylim, yl) in enumerate((
            ("(a) Throughput during each checkpoint", 0, (-5, 125), "% of reference throughput"),
            ("(b) Checkpoint duration", 1, (0, 3.3), "Seconds"))):
        ax = axes[col]
        for g, rp in enumerate(READPCT):
            for k, cfg in enumerate(cfgs):
                sub = "main" if cfg in ("baseline", "viewpooled") else "ablation"
                vals = [w[idx] if idx == 0 else w[idx] / 1000 for r in runs(sub, cfg, 128, rp) for w in windows(r)]
                x = g * 5 + k
                m = dots(ax, x, vals, cfg, rng, width=0.5)
                ax.text(x, ylim[1] * 0.985, f"{m:.0f}" if idx == 0 else f"{m:.2f}", ha="center", va="top",
                        fontsize=6.3, color=INK)
        ax.set_xticks([g * 5 + 1.5 for g in range(len(READPCT))])
        ax.set_xticklabels([f"{100 - rp}% writes" for rp in READPCT])
        ax.tick_params(axis="x", length=0)
        ax.set_xlim(-0.7, 8.7)
        ax.axvline(4, color=GRID, lw=0.8, zorder=0)
        ax.set_ylim(*ylim)
        ax.set_ylabel(yl)
        ax.grid(axis="y", color=GRID, lw=0.5, zorder=0)
        if idx == 0:
            ax.axhline(100, color=QUIET, lw=0.6, ls=(0, (3, 2)), zorder=1)
            ax.set_yticks([0, 25, 50, 75, 100])
        ax.set_title(title + ", 128 clients", loc="left", color=INK, fontsize=8, pad=10)
    handles = [Line2D([], [], ls="", marker="o", ms=4.5, mfc=STYLE[c]["face"], mec=STYLE[c]["color"], mew=0.8,
                      label=STYLE[c]["label"]) for c in cfgs]
    handles.append(Line2D([], [], color=INK, lw=1.4, label="mean"))
    fig.legend(handles=handles, loc="lower center", ncol=5, frameon=False, bbox_to_anchor=(0.5, -0.1))
    for ext in ("pdf", "png"):
        fig.savefig(os.path.join(HERE, f"paper1_readheavy_ablation.{ext}"), bbox_inches="tight")
    plt.close(fig)


if __name__ == "__main__":
    main_fig()
    ablation_fig()
