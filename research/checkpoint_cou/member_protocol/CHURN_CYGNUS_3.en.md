English version of [CHURN_CYGNUS_3.md](CHURN_CYGNUS_3.md). The Chinese original is authoritative if they differ.

# Round 3 (cygnus): writer priority, batch buffer reuse, array layout

2026-11-06 12:35–12:55 JST, cygnus. The program is a linux-x64 build published locally from `2add8fa`. The CPU range is the same as in the previous two rounds
(`numactl --physcpubind=1,3,5,7,9,11,13,15 --membind=1`, server GC heap count 8). Before starting, the target CPUs were 0–1% busy.
Raw data: `results/round3_*.jsonl` (72 records). `~/member-protocol/` on the server was deleted after the runs.

## C: stalls during the scan (100K members, scan code warmed up, 3 runs each)

Slowest foreground operation during the scan (μs); the three numbers are the three runs:

| GC | Length | Neither enabled | Writer priority only | Writer priority + batch buffer reuse |
| --- | --- | --- | --- | --- |
| server | 16 | 1,829, 1,928, 1,455 | 74, 52, 44 | 51, 50, 44 |
| server | 128 | 5,269, 2,222, 4,218 | 54, 58, 52 | 54, 53, 53 |
| workstation | 16 | 64, 94, 66 | 49, 44, 48 | 50, 66, 51 |
| workstation | 128 | 29,627, 1,539, 2,493 | 49, **73,580, 73,378** | 56, 50, 53 |

- **Writer priority eliminates the millisecond-level lock waits caused by lock unfairness**: under server GC the maximum latency during the scan drops from 1.5–5.3 ms to 44–74 μs.
  The time of these operations is almost entirely lock wait time; with writer priority enabled, the longest lock wait is 42–72 μs.
- **workstation/128B with writer priority only still has 73 ms stalls** (2 of 3 runs): GC happened during these scans (3 stalls in total across 3 runs).
  These are GC stalls, not a lock problem. **With batch buffer reuse added, no GC happened during the scan in any of the 3 runs**, and the maximum latency is 50–56 μs.
  This is consistent with the inference that "allocating a new list for each scan batch triggers GC during the scan"; there are only 3 runs and GC timing is itself random, so more runs are needed to confirm.
- Scan time: about 8–12 ms under server GC, slightly longer with writer priority (the scan yields); the 86 ms for workstation/128B with writer priority only is stretched by GC.
- p99 during the scan is 27–75 μs, with no consistent ordering among the three configurations.

## D: server GC, 10M operations, baseline / object version / array version

Median of 3 runs; the longest-stall column lists each of the 3 runs' values (ms):

| Size / length | Allocation per operation B: baseline / object / array | Total stall ms: baseline / object / array | Longest stall ms: baseline / object / array |
| --- | --- | --- | --- |
| 10K / 16 | 48 / 84 / **48** | 35 / 31 / 44 | 33, 34, 130 / 28, 27, 115 / 33, 105, 43 |
| 10K / 128 | 104 / 140 / **104** | 24 / 28 / 26 | 21, 21, 41 / 20, 19, 136 / 21, 22, 21 |
| 100K / 16 | 48 / 84 / **48** | 50 / 49 / 51 | 46, 76, 46 / 45, 136, 46 / 45, 47, 77 |
| 100K / 128 | 104 / 140 / **104** | 50 / **122** / 69 | 32, 49, 32 / **78, 168, 79** / 35, 42, 35 |

- The array version's allocation per operation is **exactly the same** as baseline; it no longer allocates an extra object for each inserted member;
- The problem group found in the previous round (100K/128B): the object version's longest stall is 78–168 ms, **the array version's is 35–42 ms, back to the baseline level (32–49 ms)**;
  its total stall is 69 ms, between baseline (50) and the object version (122);
- Every group occasionally has a single stall above 100 ms (baseline too); with only 3 runs, no conclusion is drawn from a single outlier;
- p99 of normal updates: baseline 0.69–1.46 μs, array version 1.09–2.04 μs, similar to the object version. The array layout reduces GC cost, not the per-update lock and lookup cost.

## Conclusions

1. Writer priority + warm-up at startup: eliminates the millisecond-level lock-wait stalls during the scan (maximum ≤ 74 μs under server GC in this round);
2. Batch buffer reuse: under workstation/128B, avoids triggering GC during the scan (small sample, needs confirmation);
3. Array layout: no extra object per member; the longest GC stall of the large set returns to the baseline level;
4. Still present: p99 of normal updates is about 0.4–0.8 μs higher than baseline (lock and extra lookup). This is an inherent overhead of normal operation.

The goals of stage 1 (no millisecond-level stalls during the scan, acceptable extra cost under server GC) were essentially met in this round of measurements.
