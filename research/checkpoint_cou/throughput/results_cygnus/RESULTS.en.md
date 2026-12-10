English version of [RESULTS.md](RESULTS.md). The Chinese original is authoritative if they differ.

# Multi-client throughput: unmodified Garnet vs snapshot views (cygnus)

2026-11-25, cygnus. GarnetServer is a linux-x64 self-contained build of `9cf889d` (Garnet code unchanged since then); load generator `ThroughputBench`.
Server `numactl --cpunodebind=1 --membind=1`, client `numactl --cpunodebind=0 --membind=0`; before starting, CPU busy on both nodes was 0%.
After the runs, `~/member-tput/` on the server was deleted.

Setup: 20 SortedSets (100,000 or 1,000,000 members); 16 connections, each sends one command and waits for the reply before sending the next (pipeline 1);
each command picks a random set and an existing member, half ZSCORE and half ZINCRBY; each run lasts 20 seconds, with one BGSAVE each at seconds 5 and 12; 3 runs per group (6 checkpoints per group).
Configurations: `baseline` (switch off), `view` (`GARNET_SORTEDSET_MEMBER_CHECKPOINT=1`), `viewpooled` (additionally `TSAVORITE_SERIALIZE_POOLED=1`).

**Note on load**: in a prior sweep over connection counts (no checkpoint, 100,000 members), throughput grew roughly linearly with the number of connections
(4 / 8 / 16 / 32 connections: 117 / 230 / 429 / 828 k ops/s), so with 16 connections the server is **not saturated**.
The results below are under moderate load and do not represent throughput at full server load.

Raw data: `*_r*.json` (completions per 10 ms, latency histogram per 100 ms), `*_trace.csv` (checkpoint start and end), `*_server.log`, `run.log`.
Summary: `throughput_analyze.py`.

## Throughput during checkpoints (k ops/s)

Steady-state throughput (before the first BGSAVE, and from 1 second after the end of the last checkpoint) is 431–446 k ops/s for all three configurations, with no visible difference.

| Members | Configuration | During checkpoint (6 checkpoints) | Average fraction of steady state | Checkpoint duration ms |
| --- | --- | --- | --- | --- |
| 100K | baseline | 269, 41, 255, 26, 207, 56 | about 32% | 115–367 |
| 100K | view | 252, 455, 250, 405, 181, 447 | about 76% | 170–622 |
| 100K | viewpooled | 346, 452, 446, 454, 345, 457 | about 95% | 323–659 |
| 1M | baseline | 146, 135, 188, 173, 197, 197 | about 39% | 664–861 |
| 1M | view | 427, 422, 415, 388, 410, 400 | about 94% | 1684–1860 |
| 1M | viewpooled | 410, 449, 420, 451, 375, 446 | about 97% | 899–1975 |

## Latency during checkpoints

| Members | Configuration | p99.9 (µs, 6 checkpoints) | Max (ms, 6 checkpoints) |
| --- | --- | --- | --- |
| 100K | baseline | 10111, 188858, 332, 134218, 11147, 41617 | 29, 189, 34, 161, 33, 172 |
| 100K | view | 366, 385, 248, 260, 108, 93 | 166, 23, 150, 20, 378, 1 |
| 100K | viewpooled | 93, 63, 349, 332, 63, 81 | 150, 1, 5, 1, 158, 1 |
| 1M | baseline | 385, 2986, 316, 385, 349, 349 | 140, 384, 287, 262, 154, 306 |
| 1M | view | 316, 316, 60, 316, 73, 70 | 76, 87, 143, 227, 149, 180 |
| 1M | viewpooled | 70, 63, 332, 316, 60, 93 | 88, 1, 98, 0, 168, 2 |

(p99.9 comes from a histogram with 5% precision; the maximum is exact.)

## Observations

1. **Throughput during checkpoints**: baseline keeps on average only about 1/3 of steady-state throughput; view keeps about 94% with 1,000,000 members, and viewpooled keeps about 95–97% at both sizes.
2. **With 100,000 members, baseline's p99.9 reaches 42–189 ms** (whole-object serialization blocks requests); view / viewpooled both stay below 0.4 ms.
3. **Pooled serialization** (viewpooled) further raises checkpoint-time throughput with 100,000 members (76% → 95%), and the maximum latency of several checkpoints drops to 0–5 ms.
4. **There are still stalls of over 100 ms in which all connections stop at the same time**: 100 ms windows with 0 completions appear in all three configurations,
   **and they also appear in steady state without any checkpoint** (steady-state max latency: baseline 2–539 ms, view 110–643 ms, viewpooled 2–191 ms).
   All connections stop at once, which looks like a whole-process pause (for example GC), but GC events were not recorded this time, so **the cause is unconfirmed**.
   Therefore the 100–378 ms maxima of view / viewpooled in the table cannot be attributed directly to the checkpoint.
5. **Cost**: checkpoints take longer (1,000,000 members: baseline 0.66–0.86 s, view 1.7–1.9 s), because the work of saving the old data moves to the flush thread;
   the second checkpoint of viewpooled takes about 0.9 s, possibly because it reuses the chunks returned to the pool by the first one.
6. Steady-state throughput is the same for all three configurations, but the server is not saturated, so the steady-state overhead is not visible under this load; it needs a saturating load to be measured.

## Next steps

- Record server GC stalls (for example EventPipe under `DOTNET_gcServer` / sampling `GC.GetTotalPauseDuration`) to confirm whether the all-connection stalls come from GC;
- Re-measure under saturating load (more connections or pipelining) to obtain numbers for the steady-state overhead and the throughput drop during checkpoints.
