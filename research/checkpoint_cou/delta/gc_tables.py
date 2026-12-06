#!/usr/bin/env python3
"""GC and lock-wait table for a churn run (paper_eval.py churn with GARNET_GC_EVENTS): per config, clients and write share,
inside the benchmark window: throughput (steady / mean during checkpoints / lowest 100 ms window during checkpoints), max
latency, GC pauses by generation (count, longest; background gen2 split into its start and its final phase), pauses >= 100 ms, and for delta configs the longest CommitBase hold and the
longest writer wait at the gate.

Usage: gc_tables.py <results_dir>
"""
import csv, glob, json, os, re, sys

d = sys.argv[1]
names = {"baseline": "原版", "viewpooled": "视图+池化", "delta_prev": "增量（旧）", "delta": "增量（新）"}


def pauses(path, lo, hi):
    """(kind, pause ms) per suspension inside [lo, hi] unix ms (suspend begin -> restart end). kind 0 / 1: a blocking gen0 / gen1
    GC started in it; 2: a background gen2 GC started in it (its initial mark); 3: no GC started in it, i.e. a later phase of a
    background gen2 GC (final mark). A suspension holding both a background start and a blocking ephemeral GC counts as that
    ephemeral GC."""
    out, started, t_susp = [], [], None
    for r in csv.DictReader(open(path)):
        t, ev = float(r["unix_ms"]), r["event"]
        if ev.startswith("GCStart"):
            started.append((int(r["depth"] or 0), int(r["type"] or 0)))
        elif ev.startswith("GCSuspendEEBegin"):
            t_susp, started = t, []
        elif ev.startswith("GCRestartEEEnd") and t_susp is not None:
            blocking = [dep for dep, typ in started if typ != 1]
            kind = max(blocking) if blocking else 2 if started else 3
            if lo <= t_susp <= hi:
                out.append((kind, t - t_susp))
            t_susp = None
    return out


rows = []
for js in sorted(glob.glob(os.path.join(d, "churn_*.json"))):
    m = re.match(r"churn_(baseline|viewpooled|delta_prev|delta)(?:_c(\d+))?_read(\d+)\.json", os.path.basename(js))
    cfg, clients, read = m.group(1), int(m.group(2) or 16), int(m.group(3))
    j = json.load(open(js))
    lo, hi = j["startUnixMs"], j["startUnixMs"] + j["runS"] * 1000
    tl, step = j["timeline"], j["timelineMs"]
    saves = j["saveIssuedMs"]
    first = int(saves[0] / step)
    steady = sum(tl[:first]) / (first * step / 1000) / 1e3 if first else 0
    # checkpoint windows: from each save to 2 s after it
    win = sorted({i for s in saves for i in range(int(s / step), min(len(tl), int((s + 2000) / step)))})
    during = sum(tl[i] for i in win) / (len(win) * step / 1000) / 1e3
    low = min(tl[i] for i in win) / (step / 1000) / 1e3
    maxlat = max(h["maxUs"] for h in j["hist"]) / 1000
    base = js[:-5]
    p = pauses(base + "_gcevents.csv", lo, hi) if os.path.exists(base + "_gcevents.csv") else []
    g = {k: [ms for kind, ms in p if kind == k] for k in (0, 1, 2, 3)}
    hold = wait = ""
    if os.path.exists(base + "_delta.csv"):
        tr = [r for r in csv.DictReader(open(base + "_delta.csv")) if lo <= float(r["unix_ms"]) <= hi + 30000]
        if tr and "commitbase_hold_us" in tr[0]:
            hold = max(int(r["commitbase_hold_us"] or 0) for r in tr) / 1000
            wait = max(int(r["max_writer_wait_us"] or 0) for r in tr) / 1000
    rows.append((clients, 100 - read, cfg, steady, during, low, maxlat, g, sum(ms >= 100 for _, ms in p), max([ms for _, ms in p] or [0]), hold, wait))

order = list(names)
rows.sort(key=lambda r: (r[0], r[1], order.index(r[2])))
print("| 连接 | 写 | 方式 | 平时 kops | ckpt 期间 kops | 最低 100ms kops | 最大延迟 ms | gen0 次/最长 ms | gen1 次/最长 ms | 后台 gen2 开始 次/最长 ms | 后台 gen2 收尾 次/最长 ms | ≥100ms 停顿 | 最长停顿 ms | CommitBase 持锁 ms | 写线程等锁 ms |")
print("|" + "---|" * 15)
for c, w, cfg, st, du, lw, ml, g, n100, mx, hold, wait in rows:
    gs = [f"{len(g[k])}/{max(g[k] or [0]):.0f}" for k in (0, 1, 2, 3)]
    f = lambda x: f"{x:.1f}" if x != "" else "—"
    print(f"| {c} | {w}% | {names[cfg]} | {st:.0f} | {du:.0f} | {lw:.0f} | {ml:.0f} | {' | '.join(gs)} | {n100} | {mx:.0f} | {f(hold)} | {f(wait)} |")
