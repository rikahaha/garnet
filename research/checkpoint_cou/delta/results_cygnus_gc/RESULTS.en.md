English version of [RESULTS.md](RESULTS.md). The Chinese original is authoritative if they differ.

# cygnus: high change: written inline into the snapshot (25% threshold) + GC events (2026-11-28)

GarnetServer `ckpt-delta` `af75a98` (`9ef59ed`'s "written inline into the snapshot when more than 1/4 changed" + GC event recording). `paper_eval.py listcmp`,
`LISTCMP_CONFIGS="baseline viewpooled delta"`, uniform workload, 16 / 64 / 128 connections, 6 checkpoints, 2 runs per group. `-m 32g`, NUMA binding as before.
Set sizes were normal at the end of all runs. The server directory was deleted. Duration and throughput of each run are in `summary_durations.txt`.

## 1. The 25% threshold did not solve the problem under high load

16 connections: checkpoint 1 inline (about 1.9–2.0 s, the same as viewpooled), checkpoint 2 builds the chain (full write to the side store, 2.5–2.6 s), checkpoints 3–6 deltas 0.45–0.66 s.
64 / 128 connections: still 2.1–4.0 s, slower than viewpooled (about 1.45–1.77 s).

Cause (per-checkpoint breakdown of `listcmp_delta_c64_r1`): about 20% changed between two checkpoints (below 25%) → written to the side store; the chain-building full write takes about 3.4 s, writes continue during it,
the change list exceeds its memory limit (1/4 of the set) → the base version is dropped → the next one is again a full write, and the cycle repeats. In each checkpoint, 14–15 of the 20 sets wrote a full version.
Moreover, even when written as a delta, a delta of about 20% takes about 1.9 s (data from the previous round), slower than the snapshot path.

Fixed (`2cc2be9`): the threshold was lowered to 10% (adjustable with `GARNET_SORTEDSET_DELTA_RATIO`), and the change list's memory limit was relaxed to half of the set and decoupled from the threshold.

## 2. GC type and trigger of long stalls

From runtime events (`*_gcevents.csv`: GCSuspendEEBegin → GCRestartEEEnd is one actual pause; the generation / type / reason of the GC that starts within it), pauses
≥ 100 ms were counted:

| Configuration | Generation and type | Trigger | Count ≥100 ms / all of this kind | Longest few (ms) |
| --- | --- | --- | --- | --- |
| viewpooled | gen0 blocking | small object allocation | 12 / 31 | 629, 332, 295 |
| viewpooled | gen2 background (pauses during it) | small object allocation | 11 / 31 | 1390, 1342, 709 |
| viewpooled | gen1 blocking | small object allocation | 8 / 14 | 1251, 515, 302 |
| delta | gen2 background | small object allocation | 10 / 28 | 1134, 674, 339 |
| delta | gen0 blocking | small object allocation | 10 / 28 | 566, 559, 352 |
| delta | gen1 blocking | small object allocation | 8 / 15 | 1001, 524, 294 |
| baseline | gen2 background | small object allocation | 10 / 31 | 1224, 1110, 880 |
| baseline | gen2 background | large object allocation | 9 / 106 | 748, 245, 178 |
| baseline | gen0 blocking | small object allocation | 6 / 15 | 183, 163, 160 |

Observations:

- The trigger is almost always ordinary small object allocation, not large objects (LOH). Reducing large array allocations is not the key.
- **Young generation (gen0) blocking collections alone pause for 150–630 ms**, where milliseconds would be normal. This usually means the collection has to scan many "old object points to new object" references:
  each of the 20 million members has a key byte array, and Garnet's SortedSet inserts a new node into a very large old tree on every score change.
- Young-generation pauses for viewpooled / delta (up to about 600 ms) are longer than for baseline (about 180 ms): the member store adds references per member (key references in segmented arrays, etc.).
- Pauses during background gen2 collections can reach 1.1–1.4 s (in all three configurations).

**Implication**: the remaining long stalls come from the .NET GC handling a heap that is "very large, has many references, and is continuously modified"; all three configurations are affected, and our member store makes young-generation pauses longer.
Possible improvements: make the member store GC-friendly (e.g. store keys in large contiguous memory blocks, reducing per-member references), and evaluate GC settings.
