English version of [RESULTS.md](RESULTS.md). The Chinese original is authoritative if they differ.

# cygnus: experiments designed after Section 8 of the Garnet paper (2026-11-28)

GarnetServer `8301d0d` of `ckpt-delta` (Garnet code identical to later commits), `paper_eval.py` (`0b163f4`), `run_paper_server.sh`.
Server `numactl --cpunodebind=1 --membind=1`, client `--cpunodebind=0 --membind=0`; load 0.64 before starting. `-m 32g`, cache mode (no
`--storage-tier`). 2 repetitions per group. At the end of every run, the ZCARD of every large set equals the preloaded member count (`*_sizes.txt`, no WARNING). The server directory was deleted.

Configurations: `baseline` (all off), `viewpooled` (snapshot views + pooled buffers), `delta` (additionally member-level deltas, threshold 10,000 members).
Per-checkpoint summaries: `summary_tables.txt` (generated from `run_paper.log`), `rounds.csv`, `savetime.csv`, `zaddrem.csv`.

## 1. Small-set comparison (setup of Figure 7a in the paper)

Resp.bench `--op ZADDREM --dbsize 1024 -b 1024`, 10 s per cell. Each batch adds and then removes the same members, so the sets are almost empty. With checkpoints, one BGSAVE every 2 s
(23 during the run). Unit M ops/s, average of two runs:

| Threads | baseline | baseline + ckpt | delta | delta + ckpt | delta / baseline (no ckpt) |
| --- | --- | --- | --- | --- | --- |
| 1 | 1.19 | 1.08 | 1.01 | 0.94 | −15% |
| 4 | 3.99 | 3.79 | 3.37 | 3.28 | −16% |
| 16 | 12.86 | 12.41 | 11.80 | 11.46 | −8% |
| 64 | 24.20 | 23.34 | 24.42 | 22.81 | +1% |

**The overhead comes from the member store itself** (it is slower even without checkpoints): in member mode, every SortedSet (including those with only a few members) uses segmented arrays + a write lock.
Fix: keep using a dictionary for small sets, and convert above a threshold.

## 2. SAVE duration without load (as in Section 8.6 of the paper)

20 × 1 million members: SAVE once, then change 1% of the members of each set (ZINCRBY), then SAVE again. Checkpoint duration (ms):

| | Checkpoint 1 (full) | Checkpoint 2 (after changing 1%) | Written by checkpoint 2 |
| --- | --- | --- | --- |
| baseline | 1221, 1220 | 932, 933 | Everything (about 380 MB) |
| viewpooled | 1318, 1464 | 977, 982 | Everything |
| delta | 2171, 2383 | **374, 372** | Deltas 4.0 MB (full 398 MB) |

## 3. 6 consecutive checkpoints (16 connections, BGSAVE at 5, 12, …, 40 s)

Each cell: duration / throughput during the checkpoint as a share of steady state / max latency. Range over two repetitions:

| | Checkpoint 1 | Checkpoints 2–5 | Checkpoint 6 |
| --- | --- | --- | --- |
| baseline, uniform | 0.6–0.8 s / 47–48% / 133–282 ms | 0.44–1.15 s / 24–60% / 89–763 ms | 0.45–1.1 s / 30–55% / 97–678 ms |
| viewpooled, uniform | 1.9–2.0 s / 93–94% / 94–128 ms | 0.97–1.11 s / 99–103% / 0–6 ms | 0.99–1.03 s / 100–102% / 0 ms |
| **delta, uniform** | 2.4 s / 99–101% / 4–5 ms | **0.55–0.59 s / 97–102% / 0–1 ms** | 2.0–2.1 s (chain full with 4 deltas, full version rewritten) / 95–99% / 1–119 ms |
| baseline, Zipf | 0.67–0.73 s / 40–47% / 163–172 ms | 0.40–1.12 s / 24–65% / 71–770 ms | 0.40–0.45 s / 63–65% / 75–77 ms |
| viewpooled, Zipf | 1.6–1.8 s / 84–101% / 4–297 ms | 0.96–1.04 s / 99–103% / 0–1 ms | 0.98–1.21 s / 89–101% / 0–168 ms |
| **delta, Zipf** | 2.4 s / 101–102% / 4–5 ms | **0.47–0.58 s / 87–104% / 0–102 ms** | 2.0 s (full version rewritten) / 101% / 0–1 ms |

Bytes written per checkpoint (`rounds.csv`): viewpooled 378 MB every time; delta checkpoints 2–5: 27–30 MB under uniform (6.8–7.5% of members changed between two checkpoints),
16–17 MB under Zipf (4.1–4.3%).

**Conclusion** (wording usable in the paper): in an experiment where 16 connections continuously access 20 SortedSets of one million members each, after the first full checkpoint, four consecutive delta
checkpoints (checkpoints 2–5) each complete within 0.47–0.59 s. Compared with viewpooled, which writes about 378 MB per round, each delta round writes 16–30 MB (about 92–96% less),
and throughput during the checkpoint stays close to steady state. Checkpoint 6 rewrites a full version because of the chain length limit (4 deltas) and takes about 2 s. This cycle (the gain in ordinary rounds + the cost of the periodic rewrite) should be shown in the paper.

Contributions of views and deltas separately: in checkpoints 2–5, viewpooled already keeps the max latency within 6 ms, and deltas further shorten the checkpoint from about 1 s to about 0.5 s.
One delta round has a max latency of 102 ms, so while "throughput close to steady state" holds, individual requests may still be noticeably slower.

Limits of applicability: with a no-load SAVE after changing only 1%, delta writes 4 MB in 0.37 s (baseline 0.93 s); but under high load, when uniform updates cover 20–25% of members, delta's checkpoint 2
takes 1.1–1.9 s, longer than baseline's 0.6–0.75 s (Section 4). How much of the cost comes from the change ratio and how much from concurrency pressure needs to be confirmed with per-phase timing.

## 4. Scaling the number of connections (16 / 64 / 128)

20 s, BGSAVE at 5 and 12 s, only 2 checkpoints. Full tables in `summary_tables.txt`. Key points:

- The server is essentially saturated at 64–128 connections: steady-state throughput 1.1–1.7 M ops/s, with no systematic difference among the three configurations (single-run noise about ±10%).
- Throughput during checkpoints as a share of steady state: baseline 29–60% (max latency 165–1075 ms); viewpooled 76–114%; delta 62–113%.
  viewpooled / delta still occasionally show max latencies of 150–660 ms at 64–128 connections (at 16 connections, basically ≤ 10 ms).
- **Under high load, delta's checkpoint 2 becomes longer**: under the uniform workload with 64 / 128 connections, 1.1–1.9 s, longer than baseline (0.58–0.75 s).
  Cause: the members changed between two checkpoints reach 20.7% / 24.5% (close to the 25% limit), with deltas of 82–97 MB; and to find the changed members, all members of each set are still
  scanned (O(set size)), and this scan competes with foreground requests for CPU. Under the Zipf workload there are fewer changes (about 12%), and delta's checkpoint 2 takes 0.9–1.0 s, shorter than viewpooled (1.5 s).
- delta's checkpoint 1 takes 3.0–3.4 s under high load.

## How far the claim about steady-state overhead can go

Large sets show no systematic difference in steady-state throughput at 64–128 connections; small sets (Section 1) show an 8–16% degradation at 1–16 connections. Both hold at the same time:
"the steady-state overhead is small" applies only to large sets, and the small-set overhead must be reported explicitly in the paper (or reported after it is removed with a threshold).

## To improve (derived from this experiment)

1. Do not use the member store for small sets (threshold + conversion), eliminating the 8–16% overhead.
2. Maintain a "list of changed members", so that delta checkpoints no longer scan all members and their duration is proportional to the amount of change.
3. The 150–660 ms stalls that remain under high load: record GC events to confirm the source.
4. Recovery speed (see `../results_cygnus/RESULTS.md`: 7.4 s vs 11.3–11.8 s).
