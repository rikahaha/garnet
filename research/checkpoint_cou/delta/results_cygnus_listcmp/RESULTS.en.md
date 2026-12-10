English version of [RESULTS.md](RESULTS.md). The Chinese original is authoritative if they differ.

# cygnus: change list vs scan, per-phase timing, memory, GC (2026-11-28)

GarnetServer `ckpt-delta` `e49dbb1`, `paper_eval.py listcmp`. Server NUMA 1 / client NUMA 0, `-m 32g` cache mode, load 0.16 before starting.
Uniform workload (half ZSCORE / half ZINCRBY), 20 × 1 million members, 16 / 64 / 128 connections, 45 s, 6 BGSAVEs at 5, 12, …, 40 s, 2 runs per group.
Configurations: baseline, viewpooled, delta_scan (`GARNET_SORTEDSET_DELTA_LIST=0`, scans all members to find changes), delta (change list).
Set sizes were normal at the end of all runs (no WARNING). The server directory was deleted. For per-checkpoint phase breakdowns, see the output of the commands below (scan_us / encode_us /
fsync_us in `*_delta.csv`, `*_gc.csv`, `*_trace.csv`, `*_rss.txt`).

## 1. Steady-state throughput and throughput during checkpoints

Steady state (before the first BGSAVE): the four configurations are at the same level: 441–451 K/s with 16 connections, 1246–1425 K/s with 64, 1515–1639 K/s with 128 (single-run noise ±10%).
During checkpoints, as a share of steady state: baseline 18–56%; viewpooled / delta_scan / delta mostly 88–113%, occasionally 71–80%.

## 2. Checkpoint duration and write mode (2 repetitions, checkpoints 2–6)

| Connections | baseline | viewpooled | delta_scan | delta (change list) |
| --- | --- | --- | --- | --- |
| 16 | 0.44–1.21 s | 0.98–1.05 s | 0.62–0.66 s (all deltas) | **0.50–0.70 s** (all deltas) |
| 64 | 0.57–1.20 s | 1.44–1.60 s | 1.4–2.8 s (mix of deltas/full) | 1.9–3.2 s (mostly full) |
| 128 | 0.69–1.87 s | 1.51–2.24 s | 1.8–4.8 s (mostly full) | 3.1–4.3 s (almost all full) |

Checkpoint 1 and every 6th checkpoint are full (chain length limit): delta about 2.2–3.8 s, viewpooled about 1.9–2.8 s.

**Why delta is slower under high load (confirmed by per-phase timing)**:

- With 64 / 128 connections, more than 1/4 of the members change between two checkpoints, and most sets fall back to full writes.
- **A full write to the side store is about twice as slow as viewpooled's full snapshot write**: for the 20 sets in total, scanning takes about 0.42–0.49 s, **encoding 2.1–2.6 s**, and fsync about 0.4 s,
  while viewpooled's whole checkpoint takes about 1.5 s. The bottleneck is encoding (field-by-field writes + hashing stream), not finding changes.
- The change list is faster only when there are few changes: with 16 connections, "finding changes" for the 20 sets takes 167–245 ms in total (scan 302–315 ms); with 64 connections there are many changes and the list itself is very long,
  so it takes 600–870 ms instead (scan 430–480 ms).

## 3. Long stalls and GC

The max request latency of each checkpoint window was compared with the longest GC pause in the same window (consecutive increments of `GC.GetTotalPauseDuration`, sampled every 10 ms):

| Configuration | Windows with max latency ≥ 100 ms | Of these, with a GC pause ≥ half the max latency |
| --- | --- | --- |
| viewpooled | 9 | 8 (e.g. 721 ms vs GC 713 ms, 541 vs 540) |
| delta_scan + delta | 19 | 18 (e.g. 654 vs 652, 231 vs 212) |
| baseline | 31 | 6 (the rest are waits caused by whole-object serialization) |

**Conclusion: under the view / delta configurations, the remaining 100–700 ms long stalls are almost all GC pauses** (mostly accompanied by gen2 collections). The long stalls of unmodified Garnet are mostly not GC.

## 4. Memory (server RSS at the end of the run)

16 connections: delta 4.9–5.1 GB, delta_scan 4.8–4.9 GB, viewpooled 5.0–5.1 GB, baseline 5.9–6.6 GB. With 64 / 128 connections, all are at 6.3–7.8 GB.
The extra memory of the change list is not visible at this precision.

## Next steps

1. **Speed up full writes to the side store** (accumulate encoding into large blocks before writing, reduce per-row stream calls; match viewpooled's snapshot write).
2. **Take the snapshot's full-write path under high change**: when more than 1/4 changed, instead of writing a full version to the side store, write inline into the snapshot as viewpooled does (and start the chain from a full version next time).
   Then delta is never slower than viewpooled under any load.
3. **Reduce GC**: the remaining long stalls come from GC. Find the allocation sources during checkpoints (row lists read by views, key arrays, chain file buffers, etc.), or try GC settings.
