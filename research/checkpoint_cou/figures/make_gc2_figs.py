#!/usr/bin/env python3
"""Throughput figures for the 2026-12-06 cygnus run (delta/results_cygnus_gc2): four configurations, 16 / 128 clients,
5% / 50% ZINCRBY (rest ZSCORE), 20 sorted sets x 1M members, 6 checkpoints per run, one run per setting.

gc2_throughput_timeline: requests/s per 100 ms, checkpoints shaded, one panel per configuration; 128 clients, 50% writes.
gc2_throughput_during_ckpt: throughput during each checkpoint (from its start, over max(its duration, 1 s)) as a share of
  the throughput before the first checkpoint; panels 16 / 128 clients; bar = mean of the 6 checkpoints, whisker = min..max.

Writes PDF (TrueType fonts) and PNG next to this script.
"""
import os

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Patch
from matplotlib.lines import Line2D

import make_throughput_figs as base  # rcParams, colours, checkpoint_windows

HERE = os.path.dirname(os.path.abspath(__file__))
RESULTS = os.path.join(HERE, "..", "delta", "results_cygnus_gc2")
INK, QUIET, GRID = base.INK, base.QUIET, base.GRID

STYLE = {
    "baseline":   {"label": "Garnet (unmodified)",            "color": "#8a8a8a", "face": "white",   "hatch": "////"},
    "viewpooled": {"label": "Member views",                   "color": "#eb6834", "face": "#eb6834", "hatch": ""},
    "delta_prev": {"label": "Views + deltas (before GC work)", "color": "#2a78d6", "face": "white",   "hatch": "...."},
    "delta":      {"label": "Views + deltas (current)",        "color": "#2a78d6", "face": "#2a78d6", "hatch": ""},
}
CONFIGS = list(STYLE)


def load(cfg, clients, read):
    import json
    prefix = os.path.join(RESULTS, f"churn_{cfg}{'' if clients == 16 else f'_c{clients}'}_read{read}")
    return prefix, json.load(open(prefix + ".json"))


def fig_timeline(clients=128, read=50):
    fig, axes = plt.subplots(4, 1, figsize=(7.0, 4.4), sharex=True, sharey=True)
    ymax = 0
    for ax, cfg in zip(axes, CONFIGS):
        prefix, d = load(cfg, clients, read)
        tl, step = d["timeline"], 10  # completions per 10 ms
        per100 = [sum(tl[i:i + step]) * 10 / 1e6 for i in range(0, len(tl) - step + 1, step)]
        ymax = max(ymax, max(per100))
        xs = [i * 0.1 + 0.05 for i in range(len(per100))]
        for a, b in base.checkpoint_windows(prefix + "_trace.csv", d["startUnixMs"]):
            ax.axvspan(a, b, color="#d9d9d9", alpha=0.55, lw=0, zorder=0)
        st = STYLE[cfg]
        ax.plot(xs, per100, color=st["color"], lw=0.9, ls=":" if cfg == "delta_prev" else "--" if cfg == "baseline" else "-", zorder=2)
        ax.grid(axis="y", color=GRID, lw=0.5, zorder=0)
        ax.text(0.005, 0.97, st["label"], transform=ax.transAxes, ha="left", va="top", color=INK, fontsize=8)
    axes[0].set_ylim(0, ymax * 1.3)
    axes[1].set_ylabel("Throughput (M ops/s)")
    axes[-1].set_xlabel("Time (s)")
    axes[-1].set_xlim(0, d["runS"])
    axes[0].legend(handles=[Patch(facecolor="#d9d9d9", alpha=0.55, label="checkpoint in progress")],
                   loc="upper right", frameon=False, borderaxespad=0.1)
    fig.tight_layout(h_pad=0.4)
    for ext in ("pdf", "png"):
        fig.savefig(os.path.join(HERE, f"gc2_throughput_timeline.{ext}"), bbox_inches="tight")
    plt.close(fig)


def ratios(cfg, clients, read):
    prefix, d = load(cfg, clients, read)
    tl = d["timeline"]
    rate = lambda a, b: sum(tl[int(a * 100):int(b * 100)]) / (int(b * 100) - int(a * 100)) * 100
    steady = rate(0.5, d["saveIssuedMs"][0] / 1000)
    return [rate(a, max(b, a + base.MIN_WINDOW_S)) / steady * 100
            for a, b in base.checkpoint_windows(prefix + "_trace.csv", d["startUnixMs"])]


def fig_during_ckpt():
    writes = [5, 50]
    fig, axes = plt.subplots(1, 2, figsize=(7.0, 2.4), sharey=True)
    width = 0.19
    for ax, clients in zip(axes, (16, 128)):
        for j, cfg in enumerate(CONFIGS):
            st = STYLE[cfg]
            for i, w in enumerate(writes):
                vals = ratios(cfg, clients, 100 - w)
                mean = sum(vals) / len(vals)
                x = i + (j - 1.5) * (width + 0.02)
                ax.bar(x, mean, width, color=st["face"], edgecolor=st["color"], hatch=st["hatch"], lw=0.8, zorder=2)
                ax.vlines(x, min(vals), max(vals), color=INK, lw=0.7, zorder=3)
                ax.text(x, max(vals) + 2, f"{mean:.0f}", ha="center", va="bottom", fontsize=6.5, color=QUIET)
        ax.axhline(100, color=QUIET, lw=0.6, ls=":", zorder=1)
        ax.set_xticks(range(len(writes)))
        ax.set_xticklabels([f"{w}% writes" for w in writes])
        ax.set_title(f"{clients} clients", color=INK)
        ax.set_ylim(0, 135)
        ax.set_yticks([0, 25, 50, 75, 100])
        ax.grid(axis="y", color=GRID, lw=0.5, zorder=0)
    axes[0].set_ylabel("Throughput during checkpoint\n(% of normal)")
    handles = [Patch(facecolor=STYLE[c]["face"], edgecolor=STYLE[c]["color"], hatch=STYLE[c]["hatch"], label=STYLE[c]["label"])
               for c in CONFIGS]
    handles.append(Line2D([0], [0], color=INK, lw=0.7, label="min–max of 6 checkpoints"))
    fig.legend(handles=handles, loc="upper center", ncol=3, frameon=False, bbox_to_anchor=(0.5, 1.13), columnspacing=1.2, handlelength=1.6)
    fig.tight_layout()
    for ext in ("pdf", "png"):
        fig.savefig(os.path.join(HERE, f"gc2_throughput_during_ckpt.{ext}"), bbox_inches="tight")
    plt.close(fig)


if __name__ == "__main__":
    fig_timeline()
    fig_during_ckpt()
    print("wrote", [f for f in sorted(os.listdir(HERE)) if f.startswith("gc2_")])
