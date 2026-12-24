#!/usr/bin/env python3
"""Tables for the read-heavy runs (run_paper1_readheavy.sh).

usage: readheavy_tables.py <results dir> [--exclude-busy] [--busy-threshold PCT] [--drop name,name,...]

main/ and ablation/: per configuration x clients x read percentage, over the runs:
  checkpoint-window throughput as % of the run's reference (as in throughput_analyze.py), mean (min-max over all windows);
  checkpoint duration; whole-run throughput mean +- sample SD; shortfall per run (s of reference service, sum over windows of
  duration x (1 - window/reference)); max latency per window.
steady/: whole-run throughput without checkpoints, view / baseline.

Interference: bg_load.log has one line every 30 s with other users' processes above 20% CPU ("user:comm:pcpu"). A run is "busy"
if any sample within its benchmark window (or up to 30 s after its start, since a sample covers the preceding 30 s) shows other
users above PCT% CPU in total (default 100). With --exclude-busy those runs are left out. --drop leaves out named runs
(e.g. runs in which a checkpoint stalled on disk I/O for minutes).
"""
import glob, json, os, re, statistics as st, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import throughput_analyze as ta

def busy_samples(path):
    out = []
    for line in open(path):
        t, _, rest = line.partition(" ")
        procs = rest.split("|", 1)[1].split() if "|" in rest else []
        cpu = sum(float(p.rsplit(":", 1)[1]) for p in procs if p.count(":") >= 2)
        out.append((int(t) * 1000, cpu))
    return out

def run_busy(d, samples):
    a, b = d["startUnixMs"], d["startUnixMs"] + d["runS"] * 1000 + 30000
    return max((cpu for t, cpu in samples if a <= t <= b), default=0.0)

BUSY = 100.0
DROP = set()

def cell_stats(prefixes, samples, exclude):
    r = dict(ret=[], dur=[], whole=[], short=[], mx=[], busy=[], n=0)
    for p in prefixes:
        if os.path.basename(p) in DROP:
            continue
        d = ta.load(p)
        cpu = run_busy(d, samples)
        if cpu > BUSY:
            r["busy"].append((os.path.basename(p), cpu))
            if exclude: continue
        r["n"] += 1
        r["whole"].append(d["totalOps"] / d["runS"] / 1e3)
        if not d["ckpts"]: continue
        ref = ta.summarize(d, [(500, d["saveIssuedMs"][0]), (d["ckpts"][-1][1] + 1000, d["runS"] * 1000)])["kops"]
        short = 0
        for a, b in d["ckpts"]:
            s = ta.summarize(d, [(a, b)])
            r["ret"].append(100 * s["kops"] / ref); r["dur"].append(b - a); r["mx"].append(s["max"] / 1000)
            short += (b - a) / 1000 * (1 - s["kops"] / ref)
        r["short"].append(short)
    return r

def rng(v, f):
    return f"{f.format(st.mean(v))} ({f.format(min(v))}–{f.format(max(v))})" if v else "—"

def sd(v):
    return f"{st.mean(v):.0f} ± {st.stdev(v):.0f}" if len(v) > 1 else (f"{v[0]:.0f}" if v else "—")

def main():
    global BUSY, DROP
    d, exclude = sys.argv[1], "--exclude-busy" in sys.argv
    if "--busy-threshold" in sys.argv: BUSY = float(sys.argv[sys.argv.index("--busy-threshold") + 1])
    if "--drop" in sys.argv: DROP = set(sys.argv[sys.argv.index("--drop") + 1].split(","))
    samples = busy_samples(os.path.join(d, "bg_load.log"))
    busy_all = []
    for sub, title in (("main", "Main: Garnet vs views + pooling"), ("ablation", "Ablation (pooling only, views only)")):
        cells = {}
        for j in glob.glob(f"{d}/{sub}/*.json"):
            m = re.search(r"/(\w+?)_c(\d+)_rp(\d+)_r(\d+)\.json$", j)
            cells.setdefault((int(m[3]), int(m[2]), m[1]), []).append(j[:-5])
        if not cells: continue
        print(f"## {title}{' (busy runs excluded)' if exclude else ''}\n")
        print("| Writes | Clients | Config | Runs | Checkpoint throughput % | Duration ms | Whole-run K ops/s | Shortfall s/run | Max latency ms |")
        print("| --- | --- | --- | --- | --- | --- | --- | --- | --- |")
        for (rp, c, cfg) in sorted(cells, key=lambda k: (-k[0], k[1], ["baseline", "pooled", "view", "viewpooled"].index(k[2]))):
            s = cell_stats(sorted(cells[(rp, c, cfg)]), samples, exclude)
            busy_all += s["busy"]
            print(f"| {100 - rp}% | {c} | {cfg} | {s['n']} | {rng(s['ret'], '{:.0f}')} | {rng(s['dur'], '{:.0f}')} | "
                  f"{sd(s['whole'])} | {st.mean(s['short']):.2f} | {rng(s['mx'], '{:.0f}')} |")
        print()
    steady = {}
    for j in glob.glob(f"{d}/steady/*.json"):
        m = re.search(r"/(\w+?)_c(\d+)_rp(\d+)_r(\d+)\.json$", j)
        x = json.load(open(j))
        cpu = run_busy(x, samples)
        if cpu > BUSY:
            busy_all.append((os.path.basename(j[:-5]), cpu))
            if exclude: continue
        steady.setdefault((int(m[3]), int(m[2])), {}).setdefault(m[1], []).append(x["totalOps"] / x["runS"] / 1e3)
    if steady:
        print("## Steady state without checkpoints\n")
        print("| Writes | Clients | baseline K ops/s | view (member mode) K ops/s | view / baseline |")
        print("| --- | --- | --- | --- | --- |")
        for (rp, c) in sorted(steady, key=lambda k: (-k[0], k[1])):
            b, v = steady[(rp, c)].get("baseline", []), steady[(rp, c)].get("view", [])
            print(f"| {100 - rp}% | {c} | {rng(b, '{:.0f}')} | {rng(v, '{:.0f}')} | {100 * st.mean(v) / st.mean(b):.1f}% |")
        print()
    print(f"## Runs overlapping other users' load (> {BUSY:.0f}% CPU in a 30 s sample): {len(busy_all)}{' (excluded)' if exclude else ''}\n")
    if DROP: print(f"Dropped: {', '.join(sorted(DROP))}\n")
    for name, cpu in sorted(busy_all):
        print(f"- {name}: up to {cpu:.0f}%")

if __name__ == "__main__":
    main()
