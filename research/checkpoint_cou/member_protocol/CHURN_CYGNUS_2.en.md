English version of [CHURN_CYGNUS_2.md](CHURN_CYGNUS_2.md). The Chinese original is authoritative if they differ.

# Continuous insert/delete load (round 2): attribution of scan stalls and server GC cost

2026-11-06 11:55–12:10 JST, cygnus. The program is a self-contained linux-x64 build published locally from `f51a071`.
CPU range `numactl --physcpubind=1,3,5,7,9,11,13,15 --membind=1`; server GC heap count 8. Before starting, these 8 CPUs were 0–2% busy.
Raw data: `results/churn_jit_cygnus.jsonl` (A, 24 records), `results/churn_servergc_cygnus.jsonl` (B, 24 records).
`~/member-protocol/` on the server was deleted after the runs.

## A: two sources of scan stalls

100K members, `scan1` (scan code runs for the first time) and `scan1warm` (scan code has already run once on another small set), 3 runs each:

| GC | Length | Variant | Longest lock hold of a single scan batch μs | Index of that longest batch | Slowest foreground operation during the scan μs |
| --- | --- | --- | --- | --- | --- |
| server | 16 | scan1 | 405, 377, 375 | 1, 1, 1 | 1,505, 1,785, 1,675 |
| server | 16 | scan1warm | 20, 22, 19 | 117, 94, 5 | 1,564, 1,726, 2,041 |
| server | 128 | scan1 | 382, 380, 378 | 1, 1, 1 | 2,416, 4,133, 4,196 |
| server | 128 | scan1warm | 31, 25, 26 | 61, 135, 79 | 3,871, 4,306, 4,258 |
| workstation | 16 | scan1 | 359, 364, 411 | 1, 1, 1 | 389, 397, 425 |
| workstation | 16 | scan1warm | 16, 17, 16 | 280, 254, 225 | 68, 75, 74 |

**Source 1: JIT compilation of the first batch.** When the scan code runs for the first time, the 1st batch holds the lock for about 360–410 μs; after one prior run this drops to 16–31 μs.
Under workstation/16B, this is exactly the source of the maximum latency during the scan (about 400 → about 70 μs).

**Source 2: lock unfairness (newly confirmed).** Under server GC (and in most runs of workstation/128B), after warm-up the longest single-batch lock hold is only 20–31 μs,
yet during the scan one foreground operation is still 1.5–4.3 ms slow, and:
- these 1.5–4.3 ms are **almost entirely lock wait time** (gateWait and latency differ by < 5 μs);
- they have **no overlap** with GC stalls (no GC happened during the scan under server GC);
- there is 1 per run, with a length of about 20–45% of the total scan time (7–10 ms).

One foreground operation waiting far longer than any batch holds the lock shows that the scan thread re-took the lock between batches, and the foreground thread failed to get it over several consecutive batches.
`lock` (Monitor) does not guarantee fairness. Before a thread that was blocked and went to sleep is woken, the running thread can re-acquire the lock repeatedly.
This mechanism is inferred from timing; the lock acquisition order was not traced directly.

The only longer stall during a scan (workstation/128B scan1, run 3, 73 ms) is entirely a GC stall and unrelated to the lock.

**Fix direction**: both are needed. Warm-up (running the scan code once at startup) removes source 1. Source 2 needs writer priority,
for example: the foreground registers when it waits for the lock, and after each batch, if someone is waiting, the scan thread does not re-acquire immediately but waits until the other thread has acquired and released the lock.

## B: Owner's GC cost under server GC (10M operations)

This time server GC did happen during measurement (4–6 GCs per run, 1 of them gen2). Median of 3 runs:

| Size / length | GC count g0/g1/g2: baseline → owner | Total stall ms: baseline → owner | Longest stall ms (3 runs): baseline → owner |
| --- | --- | --- | --- |
| 10K / 16 | 2/1/1 → 3/2/1 | 34.6 → 31.5 | 33, 33, 34 → 28, 28, 28 |
| 10K / 128 | 3/2/1 → 4/3/1 | 23.9 → 26.2 | 21, 21, 21 → 20, 19, 19 |
| 100K / 16 | 2/1/1 → 2/1/1 | 49.2 → 48.5 | 45, 45, 46 → 46, 46, 45 |
| 100K / 128 | 3/2/1 → 3/1/1 | 51.1 → **124.3** | 32, 46, 32 → **78, 183, 79** |

- In 3 of the 4 groups, Owner's total GC stall and longest stall are comparable to baseline;
- **The 100K/128B group is clearly heavier**: the longest stall is about 2.5–4 times longer (78–183 ms), in every run. This group has the most live objects (members + nodes).
  A candidate explanation is that a gen2 collection has more objects to mark, but this experiment did not break the stall down into phases, so this cannot be confirmed;
- Each run has only 4–6 GCs, and the longest stall is essentially determined by the single gen2 collection; the sample is very small;
- p99 of normal updates: baseline 0.69–1.42 μs, owner 1.04–1.95 μs.

## Conclusions and next steps

1. The cause of the scan stalls is essentially identified (JIT + lock unfairness); it can be fixed in the prototype and re-measured (stage 1.2);
2. Under server GC, the gen2 stall of the large set (100K/128B) is clearly longer. **The cost of one node object per member is real**,
   so the segmented-arrays design (stage 1.5) should be done; no difference was observed in the other three groups;
3. Batch buffer reuse (stage 1.4) is still to be measured separately, as agreed.
