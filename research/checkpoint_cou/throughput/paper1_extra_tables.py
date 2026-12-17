#!/usr/bin/env python3
"""Tables for the paper 1 extra experiments (run_paper1_extra.sh).

usage: paper1_extra_tables.py <results_extra dir>

fourway/: per configuration (mean over runs, with min-max where useful)
  - checkpoint-window throughput as % of the run's reference (same definition as throughput_analyze.py), duration, whole-run
    throughput, p99.9 / max latency per window;
  - server RSS: median over the last second before the first BGSAVE, and peak from the first BGSAVE to the end;
  - allocated MB and GC pause ms inside checkpoint windows (from the 10 ms GC samples), and GC pause over the whole run;
  - foreground whole-set serializations (cou_serialize) and view registrations (cou_view) per run.
saturation/: whole-run throughput per configuration, client count and read percentage, and view / baseline.
"""
import csv, glob, json, os, re, statistics as st, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import throughput_analyze as ta

CONFIGS = ["baseline", "pooled", "view", "viewpooled"]

def rows(path):
    return list(csv.DictReader(open(path))) if os.path.exists(path) else []

def at(samples, t, key):
    """Value of key in the last sample at or before unix ms t (samples sorted by unix_ms)."""
    v = None
    for s in samples:
        if int(s["unix_ms"]) > t: break
        v = float(s[key])
    return v

def fourway(d):
    out = {}
    for c in CONFIGS:
        runs = sorted(glob.glob(f"{d}/{c}_m*_r*.json"))
        if not runs: continue
        r = out[c] = dict(ret=[], dur=[], whole=[], p999=[], mx=[], rss_pre=[], rss_peak=[], alloc_ck=[], pause_ck=[], pause_run=[],
                         cou_ser=[], cou_view=[], short=[])
        for j in runs:
            p = j[:-5]
            x = ta.load(p)
            run_ms = x["runS"] * 1000
            ref = ta.summarize(x, [(500, x["saveIssuedMs"][0]), (x["ckpts"][-1][1] + 1000, run_ms)])["kops"]
            r["whole"].append(x["totalOps"] / x["runS"] / 1000)
            short = 0
            for a, b in x["ckpts"]:
                s = ta.summarize(x, [(a, b)])
                r["ret"].append(100 * s["kops"] / ref); r["dur"].append(b - a)
                r["p999"].append(s["p999"] / 1000); r["mx"].append(s["max"] / 1000)
                short += (b - a) / 1000 * (1 - s["kops"] / ref)
            r["short"].append(short)
            t0 = x["startUnixMs"]
            rss = rows(f"{p}_rsstl.csv")
            save0 = t0 + x["saveIssuedMs"][0]
            pre = [int(s["rss_kb"]) for s in rss if save0 - 1000 <= int(s["unix_ms"]) < save0]
            if pre: r["rss_pre"].append(st.median(pre) / 1024)
            post = [int(s["rss_kb"]) for s in rss if int(s["unix_ms"]) >= save0]
            if post: r["rss_peak"].append(max(post) / 1024)
            gc = rows(f"{p}_gc.csv")
            if gc:
                alloc = pause = 0
                for a, b in x["ckpts"]:
                    a0, b0 = at(gc, t0 + a, "alloc_mb"), at(gc, t0 + b, "alloc_mb")
                    p0, p1 = at(gc, t0 + a, "pause_ms"), at(gc, t0 + b, "pause_ms")
                    if None not in (a0, b0, p0, p1): alloc += b0 - a0; pause += p1 - p0
                r["alloc_ck"].append(alloc); r["pause_ck"].append(pause)
                q0, q1 = at(gc, t0, "pause_ms"), at(gc, t0 + run_ms, "pause_ms")
                if None not in (q0, q1): r["pause_run"].append(q1 - q0)
            kinds = [row["kind"] for row in rows(f"{p}_trace.csv")]
            r["cou_ser"].append(kinds.count("cou_serialize")); r["cou_view"].append(kinds.count("cou_view"))
    return out

def fmt(v, f="{:.0f}"):
    if not v: return "—"
    return f.format(st.mean(v)) if len(v) == 1 else f"{f.format(st.mean(v))} ({f.format(min(v))}–{f.format(max(v))})"

def main():
    d = sys.argv[1]
    fw = fourway(f"{d}/fourway")
    if fw:
        n = {c: len(glob.glob(f"{d}/fourway/{c}_m*_r*.json")) for c in fw}
        print("## Four-way comparison (20 x 1M members, 16 clients, 50% ZINCRBY, BGSAVE at 5 s and 12 s)\n")
        print("Mean over all runs, (min–max) over runs or windows.\n")
        print("| | " + " | ".join(f"{c} (n={n[c]})" for c in fw) + " |")
        print("| --- |" + " --- |" * len(fw))
        lines = [
            ("Checkpoint throughput, % of reference", "ret", "{:.1f}"),
            ("Checkpoint duration (ms)", "dur", "{:.0f}"),
            ("Whole-run throughput (K ops/s)", "whole", "{:.1f}"),
            ("Shortfall per run (s of reference service)", "short", "{:.2f}"),
            ("Window p99.9 (ms)", "p999", "{:.2f}"),
            ("Window max latency (ms)", "mx", "{:.0f}"),
            ("RSS before first BGSAVE (MiB)", "rss_pre", "{:.0f}"),
            ("Peak RSS after first BGSAVE (MiB)", "rss_peak", "{:.0f}"),
            ("Allocated in checkpoint windows (MB per run)", "alloc_ck", "{:.0f}"),
            ("GC pause in checkpoint windows (ms per run)", "pause_ck", "{:.0f}"),
            ("GC pause over the run (ms)", "pause_run", "{:.0f}"),
            ("Foreground whole-set serializations per run", "cou_ser", "{:.0f}"),
            ("View registrations per run", "cou_view", "{:.0f}"),
        ]
        for label, k, f in lines:
            print(f"| {label} | " + " | ".join(fmt(fw[c][k], f) for c in fw) + " |")
        print()
        for c in fw:
            w = fw[c]["whole"]
            if len(w) > 1:
                print(f"- {c} whole-run per run: " + ", ".join(f"{v:.1f}" for v in w) + f"; sample SD {st.stdev(w):.1f}")
        print()

    sat = {}
    for j in glob.glob(f"{d}/saturation/*.json"):
        m = re.search(r"/(\w+?)_c(\d+)_rp(\d+)_r(\d+)\.json$", j)
        if not m: continue
        x = json.load(open(j))
        sat.setdefault((int(m[2]), int(m[3])), {}).setdefault(m[1], []).append(x["totalOps"] / x["runS"] / 1000)
    if sat:
        print("## Steady state without checkpoints (20 x 1M members, pipeline 1, 20 s)\n")
        print("| Clients | Reads | baseline K ops/s | view (member mode) K ops/s | view / baseline |")
        print("| --- | --- | --- | --- | --- |")
        for (c, rp) in sorted(sat):
            b, v = sat[(c, rp)].get("baseline", []), sat[(c, rp)].get("view", [])
            ratio = f"{100 * st.mean(v) / st.mean(b):.1f}%" if b and v else "—"
            print(f"| {c} | {rp}% | {fmt(b, '{:.0f}')} | {fmt(v, '{:.0f}')} | {ratio} |")

if __name__ == "__main__":
    main()
