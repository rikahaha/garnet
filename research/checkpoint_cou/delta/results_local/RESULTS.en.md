English version of [RESULTS.md](RESULTS.md). The Chinese original is authoritative if they differ.

# Member-level delta checkpoints: step 1, delta size estimation (local)

2026-11-27, Apple M4 laptop, branch `ckpt-delta`. `delta_estimate.py`, 10 SortedSets × 100,000 members (member names like `m12345`; each member writes about 18 bytes).

**Estimation only; the write path is unchanged**: the snapshot is still written in full as usual. When the switch `GARNET_DELTA_TRACE=<csv>` is on, each set additionally records, when writing its snapshot view,
how many bytes the full write takes, and how many bytes it would take to "write only the members added/changed since the previous checkpoint + the keys of deleted members".
The estimate assumes the previous checkpoint has completed (in the real implementation, the base advances only after a checkpoint completes).

## Method

- The member store records a modification epoch for each member (the epoch increases by 1 each time a view is opened). When the view records a member it reads, it uses the epoch "as of the view boundary"
  (if the member was changed again after the view opened, the epoch saved before that change is used), so writes during the checkpoint count toward the next delta.
- Deletions: a deleted member that already existed at the previous view boundary is counted by epoch.
- The workload modifies data between two checkpoints, with no writes during checkpoints; the script knows which members of each set it changed and compares them one by one with the server's counts.

## Results (total over 10 sets)

| Workload between two checkpoints (per set) | Full write | Delta | Delta / full | Count check |
| --- | --- | --- | --- | --- |
| Uniform, 0.1% of members changed (+0.01% deletions and additions) | 17.9 MB | 0.021 MB | 0.12% | Match |
| Uniform, 1% changed | 17.9 MB | 0.21 MB | 1.2% | Match |
| Uniform, 10% changed | 17.9 MB | 2.1 MB | 11.6% | Match |
| Uniform, 50% changed | 18.0 MB | 10.4 MB | 57.9% | Match |
| Zipf(1.0), operations = 1% of member count | 18.0 MB | 0.11 MB | 0.62% | Match |
| Zipf(1.0), operations = 10% | 18.0 MB | 0.77 MB | 4.3% | Match |
| Zipf(1.0), operations = 100% | 18.0 MB | 4.4 MB | 24.4% | Match |

Under the uniform workload, the delta is slightly larger than the change ratio because it also includes deletions and additions (each 1/10 of the number of changes). Under Zipf, a hot member changed repeatedly is counted only once,
so even when the number of operations equals the number of members, the delta is only about 1/4 of the full write.

## Other checks

- Recovery correctness scenario C (member mode, continuous writes during 3 checkpoints, recovery after kill -9): PASS.
- SortedSet tests in `Garnet.test.collections` (member mode): all 351 pass.

## Conclusion and next steps

When the change ratio is small or there are hot spots, the delta is only 0.1%–5% of the full write, so real delta writing is worthwhile (Option B: the snapshot stores only a stub, and Garnet keeps the member data per set as a
full version + delta chain). When the delta exceeds about 25% of the full size, write a full version directly (the case of uniform 50% changes).

Not yet measured: the estimate when there are writes during the checkpoint (then some changes count toward the next delta); the 1-million-member scale (the ratio should not depend on scale).

## After step 2: recovery time (local, 2026-11-28)

`recovery_time.py`, `-m 32g` (in cache mode, `-m 8g` evicts whole sets because of the memory limit, see `../upstream_bug/`), 20 sets × 1 million members,
a checkpoint every 3 seconds under a write workload, with 0–4 deltas on the chain of the last checkpoint; after kill -9, the time from restart to responding is measured, and every set is checked to have 1 million members.
Single measurement. An empty server starts in 0.6 s.

| Configuration | Recovery time | Side store size |
| --- | --- | --- |
| Unmodified Garnet | 3.7 s | — |
| Delta, 0 deltas | 6.8 s | 398 MB |
| Delta, 1 delta | 7.6 s | 404 MB |
| Delta, 2 deltas | 6.0 s | 408 MB |
| Delta, 3 deltas | 6.4 s | 415 MB |
| Delta, 4 deltas | 6.3 s | 413 MB |

The number of delta layers has little effect on recovery time (each delta is about 6 MB). But even with no deltas, delta mode is about 3 seconds slower than unmodified Garnet: the chain-file reading implementation
(byte-by-byte FNV checksum, building a temporary dictionary first and then adding members to the set one by one) is slower than Tsavorite's deserialization and can be optimized.
