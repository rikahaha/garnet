#!/usr/bin/env python3
"""Paper 1 read-heavy overall throughput of the four configurations at 128 clients, from throughput/results_cygnus_readheavy
(same runs as make_paper1_readheavy_fig.py; Garnet and views + pooling from main/, pooling only and views only from ablation/).
The disk-stall runs listed in make_paper1_readheavy_fig.DROP are left out, so Garnet at 1% writes has 4 runs and pooling only
at 1% writes has 3.

paper1_readheavy_throughput
  (a) throughput per 100 ms at 1% writes, mean of the runs of each configuration; each run's checkpoint windows shaded lightly;
  (b) whole-run throughput (completed commands / 45 s) at 1% and 5% writes: dots = runs, tick = mean,
      label = mean and change vs Garnet; x = run that overlapped other users' load above 10 cores (kept in the mean, as in
      RESULTS.md). The x axis does not start at zero (dot plot, not bars).

Writes PDF (TrueType fonts) and PNG next to this script.
"""
import os, statistics

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Patch

from make_paper1_readheavy_fig import HERE, INK, QUIET, GRID, SHADE, STYLE, RESULTS, runs, whole
import readheavy_tables as rt  # noqa: E402  (throughput/ is on sys.path via make_paper1_readheavy_fig)

BUSY = 1000.0  # other users above 10 cores in a 30 s sample, as in RESULTS.md
SAMPLES = rt.busy_samples(os.path.join(RESULTS, "bg_load.log"))

CONFIGS = list(STYLE)
CLIENTS = 128


def cfg_runs(cfg, rp):
    return runs("main" if cfg in ("baseline", "viewpooled") else "ablation", cfg, CLIENTS, rp)


def main():
    fig = plt.figure(figsize=(7.0, 3.0))
    gs = fig.add_gridspec(4, 2, width_ratios=[2.0, 1.15], wspace=0.5, hspace=0.18)

    for row, cfg in enumerate(CONFIGS):
        ax = fig.add_subplot(gs[row, 0])
        rs, st = cfg_runs(cfg, 99), STYLE[cfg]
        step = 100 // rs[0]["timelineMs"]
        n = min(len(r["timeline"]) for r in rs) // step
        y = [statistics.mean(sum(r["timeline"][i * step:(i + 1) * step]) * 10 / 1e6 for r in rs) for i in range(n)]
        x = [i * 0.1 + 0.05 for i in range(n)]
        for r in rs:
            for a, b in r["ckpts"]:
                ax.axvspan(a / 1000, b / 1000, color=SHADE, alpha=0.12, lw=0, zorder=0)
        ax.plot(x, y, color=st["color"], lw=0.8, zorder=2)
        ax.set_xlim(0, 45)
        ax.set_ylim(0, 2.1)
        ax.set_yticks([0, 1, 2])
        ax.grid(axis="y", color=GRID, lw=0.5, zorder=0)
        ax.text(0.005, 0.07, f"{st['label']} ({len(rs)} runs)", transform=ax.transAxes, ha="left", va="bottom",
                fontsize=7.0, color=INK, bbox=dict(fc="white", ec="none", pad=0.8))
        if row < len(CONFIGS) - 1:
            ax.tick_params(labelbottom=False)
        else:
            ax.set_xlabel("Time (s)", labelpad=1)
        if row == 0:
            ax.set_title(f"(a) Throughput over time, 1% writes, {CLIENTS} clients", loc="left", color=INK, fontsize=8)
            ax.legend(handles=[Patch(facecolor=SHADE, alpha=0.35, label="checkpoint (runs overlaid)")],
                      loc="lower right", frameon=False, borderaxespad=0.1, fontsize=6.8)
    fig.text(0.075, 0.5, "Throughput (M ops/s)", rotation=90, va="center", ha="center", color=INK, fontsize=8)

    ax = fig.add_subplot(gs[:, 1])
    ticks, labels = [], []
    for g, rp in enumerate((99, 95)):
        base = statistics.mean(whole(r) for r in cfg_runs("baseline", rp))
        for i, cfg in enumerate(CONFIGS):
            st = STYLE[cfg]
            vals = [whole(r) / 1e3 for r in cfg_runs(cfg, rp)]
            mean = statistics.mean(vals)
            yy = -(g * 5 + i)
            busy = [rt.run_busy(r, SAMPLES) > BUSY for r in cfg_runs(cfg, rp)]
            ok = [v for v, b in zip(vals, busy) if not b]
            ax.scatter(ok, [yy] * len(ok), s=12, facecolors=st["face"], edgecolors=st["color"], linewidths=0.7,
                       zorder=3, alpha=0.85)
            bad = [v for v, b in zip(vals, busy) if b]
            ax.scatter(bad, [yy] * len(bad), s=16, marker="x", color=st["color"], linewidths=0.9, zorder=3)
            ax.vlines(mean, yy - 0.3, yy + 0.3, color=INK, lw=1.4, zorder=4)
            delta = "" if cfg == "baseline" else f" ({100 * (mean * 1e3 / base - 1):+.1f}%)"
            ax.text(1.9, yy, f"{mean:.2f}{delta}", ha="left", va="center", fontsize=6.3, color=INK)
            ticks.append(yy)
            labels.append(st["label"])
        ax.text(1.15, -(g * 5) + 0.75, f"{100 - rp}% writes", ha="left", va="bottom", fontsize=7.3, color=INK,
                fontweight="bold")
    ax.set_yticks(ticks)
    ax.set_yticklabels(labels)
    ax.tick_params(axis="y", length=0)
    ax.set_ylim(-8.6, 1.5)
    ax.set_xlim(1.15, 2.25)
    ax.set_xticks([1.2, 1.4, 1.6, 1.8])
    ax.set_xlabel("M ops/s over 45 s", x=0.33)
    ax.grid(axis="x", color=GRID, lw=0.5, zorder=0)
    ax.spines["bottom"].set_bounds(1.15, 1.88)
    ax.spines["left"].set_visible(False)
    ax.set_title("(b) Over the 45 s run", loc="left", color=INK, fontsize=8)
    ax.text(0.0, -0.2, "× = overlapped another user's load (> 10 cores)", transform=ax.transAxes, ha="left", va="top",
            fontsize=6.3, color=QUIET)

    for ext in ("pdf", "png"):
        fig.savefig(os.path.join(HERE, f"paper1_readheavy_throughput.{ext}"), bbox_inches="tight")
    plt.close(fig)
    for rp in (99, 95):
        for cfg in CONFIGS:
            vals = [whole(r) for r in cfg_runs(cfg, rp)]
            print(f"{100 - rp}% writes {cfg:10s} {statistics.mean(vals):.0f} K ops/s  runs {[round(v) for v in vals]}")


if __name__ == "__main__":
    main()
