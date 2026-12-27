#!/usr/bin/env python3
"""GC pauses inside checkpoint windows, by generation, GC type and trigger reason (four-way experiment, 32 GB).

A pause is one runtime suspension (GCSuspendEEBegin -> GCRestartEEEnd). It is attributed to the GC that starts inside it, or,
for the later suspension of a background GC, to the background GC still in progress. A pause is in a window if it begins
between ckpt_prepare and ckpt_flushed of the same trial. Usage: gc_breakdown.py [dir]  (default results_cygnus_extra_32g/fourway)
"""
import collections, csv, glob, os, sys

D = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "results_cygnus_extra_32g/fourway")
REASON = {0: "small-object alloc", 4: "large-object alloc", 5: "SOH out of space", 6: "LOH out of space"}
TYPE = {0: "blocking", 1: "background", 2: "foreground"}
for cfg in ["baseline", "pooled", "view", "viewpooled"]:
    agg, ntr = collections.defaultdict(lambda: [0, 0.0]), 0
    for f in sorted(glob.glob(f"{D}/{cfg}_m1000000_r*_gcevents.csv")):
        ntr += 1
        tr = list(csv.DictReader(open(f.replace("_gcevents", "_trace"))))
        wins = list(zip([float(r["unix_ms"]) for r in tr if r["kind"] == "ckpt_prepare"],
                        [float(r["unix_ms"]) for r in tr if r["kind"] == "ckpt_flushed"]))
        live, cur = {}, None
        for e in csv.DictReader(open(f)):
            t, k = float(e["unix_ms"]), e["event"]
            if k.startswith("GCStart"):
                live[e["count"]] = (int(e["depth"]), TYPE.get(int(e["type"]), e["type"]), REASON.get(int(e["reason"]), e["reason"]))
                if cur is not None and cur["gc"] is None: cur["gc"] = live[e["count"]]
            elif k.startswith("GCEnd"):
                live.pop(e["count"], None)
            elif k.startswith("GCSuspendEEBegin"):
                cur = {"t0": t, "gc": None}
            elif k.startswith("GCRestartEEEnd") and cur:
                g = cur["gc"]
                if g is None:
                    bg = [v for v in live.values() if v[1] == "background"]
                    g = (bg[-1][0], "background, later phase", bg[-1][2]) if bg else ("?", "unattributed", "")
                if any(a <= cur["t0"] <= b for a, b in wins):
                    agg[g][0] += 1; agg[g][1] += t - cur["t0"]
                cur = None
    tot = sum(v[1] for v in agg.values()) / max(ntr, 1)
    print(f"== {cfg}: {tot:.1f} ms of pause per trial inside checkpoint windows ({ntr} trials)")
    for g in sorted(agg, key=lambda k: -agg[k][1]):
        print(f"   gen{g[0]} {g[1]:<25} {g[2]:<19} {agg[g][1] / ntr:6.1f} ms/trial  ({agg[g][0]} pauses in {ntr} trials)")
