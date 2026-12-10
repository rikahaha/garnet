English version of [RESULTS.md](RESULTS.md). The Chinese original is authoritative if they differ.

# cygnus: unmodified Garnet vs snapshot views vs deltas (2026-11-28)

GarnetServer is `8301d0d` of `ckpt-delta` (linux-x64 self-contained). `run_delta_server.sh`. Server `numactl --cpunodebind=1 --membind=1`,
client `--cpunodebind=0 --membind=0`; load 0.2 before starting. `-m 32g` (cache mode, no `--storage-tier`; the limit is large enough that nothing is evicted).
`~/member-delta/` on the server was deleted after the runs.

Setup: 20 SortedSets (100,000 or 1 million members), 16 connections, pipeline 1, half ZSCORE / half ZINCRBY, random set and existing member; 20 seconds, BGSAVE at seconds 5 and 12;
3 runs per group. Configurations: `baseline` (all off), `viewpooled` (`GARNET_SORTEDSET_MEMBER_CHECKPOINT=1 TSAVORITE_SERIALIZE_POOLED=1`),
`delta` (additionally `GARNET_SORTEDSET_DELTA=1`, threshold 10,000 members).

**Eviction check**: at the end of each run, the ZCARD of every set was recorded (`throughput/*_sizes.txt`); in all 18 runs it equals the preloaded member count.

## 1 million members

| | baseline | viewpooled | delta |
| --- | --- | --- | --- |
| Checkpoint 1 duration ms | 801, 729, 589 | 1724, 1986, 1717 | 2237, 2369, 2273 (writes full chain files) |
| **Checkpoint 2 duration ms** | 1055, 777, 668 | 1024, 1046, 1096 | **571, 561, 585** (writes deltas) |
| Throughput during checkpoint 1 / steady state | 41%, 51%, 41% | 103%, 90%, 99% | 100%, 101%, 103% |
| Throughput during checkpoint 2 / steady state | 24%, 37%, 38% | 104%, 103%, 102% | 101%, 101%, 103% |
| Max latency during checkpoint 1 ms | 143, 152, 166 | 4, 231, 4 | 5, 6, 26 |
| Max latency during checkpoint 2 ms | 520, 323, 298 | 1, 1, 1 | 2, 1, 2 |
| Written by checkpoint 2 | All members (about 380 MB) | Same as left | Deltas total 28–30 MB (full 398 MB) |

Steady-state throughput is 434–450 k ops/s for all three configurations.

## 100,000 members

| | baseline | viewpooled | delta |
| --- | --- | --- | --- |
| Checkpoint 1 duration ms | 134, 118, 117 | 556, 660, 503 | 1062, 940, 742 |
| Checkpoint 2 duration ms | 372, 258, 502 | 316, 319, 503 | 202, 210, 201 |
| Throughput during checkpoint 1 / steady state | 54%, 45%, 59% | 102%, 77%, 103% | 89%, 83%, 104% |
| Throughput during checkpoint 2 / steady state | 7%, 10%, 5% | 102%, 101%, 108% | 106%, 108%, 110% |
| Max latency during checkpoint 2 ms | 186, 189, 460 | 1, 1, 1 | 1, 1, 1 |

With 100,000 members, more than 25% changed between the two checkpoints, so delta wrote full chain files both times (37.8 MB each) and no deltas.

## Recovery time (`delta/recovery_time.py`, 1 million members × 20, single run)

| Configuration | Recovery time | Side store |
| --- | --- | --- |
| baseline | 7.36 s | — |
| delta, 0 deltas | 11.32 s | 398 MB |
| delta, 1 delta | 11.46 s | 411 MB |
| delta, 2 deltas | 11.49 s | 424 MB |
| delta, 3 deltas | 11.68 s | 437 MB |
| delta, 4 deltas | 11.84 s | 449 MB |

Each additional delta adds about 0.1–0.2 s; but delta itself is about 4 s slower than baseline (the chain-file reading implementation is slow; to be optimized).

## Observations

1. **Deltas shorten checkpoint 2 to 0.56–0.59 s**, about half the time of viewpooled (1.0–1.1 s), and also shorter than baseline (0.67–1.06 s);
   throughput during the checkpoint stays at the steady-state level.
2. Cost: the first checkpoint is longer (2.2–2.4 s, writing full chain files + fsync), and recovery is about 4 s slower.
3. viewpooled's checkpoint 2 is shorter than checkpoint 1 (about 1.0 s vs 1.7–2.0 s). This still holds with no eviction, which rules out the earlier suspicion that it "might come from eviction".
4. During checkpoint 1 there is still an occasional max latency of 150–230 ms (both viewpooled and delta, in 1–2 of 3 runs). The cause is the same whole-process stall as before; not yet attributed.
