English version of [RESULTS.md](RESULTS.md). The Chinese original is authoritative if they differ.

# cygnus: read-heavy workloads (paper 1, 2026-12-22)

GarnetServer `ckpt-cou-measure` `dde7add` (the ckpt-cou algorithm + GC sampling), linux-x64 self-contained. Server on node 1, client on
node 0, `-m 32g`. Script `run_paper1_readheavy.sh`; tables by `readheavy_tables.py` (full output in `tables.md`). `~/member-delta/` on the
server was deleted after the runs. In every run all 20 sets had 1 million members at the end (no eviction).

Load: 20 sets × 1 million members, pipeline 1, random set and existing member, 1% or 5% writes (ZINCRBY), the rest ZSCORE.
45 s per run with BGSAVE at 5, 12, 19, 26, 33 and 40 s (6 checkpoints), 5 runs per cell, repetition as the outer loop.

## Problems with the environment (must be stated)

1. **Other users' load**: during the runs another user intermittently ran tests (java / pytest), usually on 3–7 cores, occasionally on more
   than 20. `bg_load.log` records other users' processes above 20% CPU every 30 s. 6 of the 104 runs overlap periods in which other users
   exceeded 10 cores (listed at the end of `tables.md`); excluding them changes none of the conclusions
   (`readheavy_tables.py ... --busy-threshold 1000 --exclude-busy`).
2. **Three runs had checkpoint stalls of tens to hundreds of seconds and are excluded from the tables**:
   - `baseline_c128_rp99_r3`: checkpoint 2 lasted 139 s (13:10:31–13:12:50);
   - `pooled_c128_rp99_r3`: checkpoint 1 lasted 457 s (13:46:26–13:54:03);
   - `pooled_c128_rp99_r4`: checkpoint 5 lasted 50 s.
   During the stall the checkpoint thread made almost no progress serializing one set (normally about 0.1 s), a foreground CopyUpdate waited
   on the same set, and all 128 clients gradually blocked, with zero throughput. There was no GC and almost no allocation in that time, RSS
   did not change, and the load average stayed at 57–71 although the server was idle and other users used almost no CPU, so many threads
   were waiting for disk I/O. The server disk was 90% full. We judge this to be a disk I/O stall of unknown cause.
   All three occurred in configurations without views (Garnet, pooling only): on the original path the checkpoint thread serializes straight
   into the disk write stream and the foreground CopyUpdate waits for that serialization, so a disk stall blocks the foreground; on the view
   path the foreground never waits for disk writes. This shows the robustness of views, but it happened under an abnormal environment and is
   not used as regular data.

## Main experiment: Garnet vs views + pooling (the 3 runs above excluded)

| Writes | Clients | Checkpoint throughput (share of steady state) | Whole-run K ops/s | Whole-run gain | Shortfall per run (s) | Window max latency ms (mean) |
| --- | --- | --- | --- | --- | --- | --- |
| 1% | 16 | Garnet 20% (2–44) / views + pooling 101% (96–106) | 387.9 / 447.2 | **+15.3%** | 5.29 / −0.08 | 211 / 8 |
| 1% | 64 | 37% (23–51) / 99% (88–104) | 1243.9 / 1439.3 | **+15.7%** | 5.93 / 0.14 | 307 / 31 |
| 1% | 128 | 42% (29–56) / 96% (87–102) | 1563.9 / 1776.2 | **+13.6%** | 5.42 / 0.40 | 246 / 47 |
| 5% | 16 | 53% (33–67) / 103% (99–106) | 413.6 / 446.9 | +8.1% | 3.32 / −0.22 | 195 / 9 |
| 5% | 64 | 46% (14–68) / 97% (71–102) | 1249.4 / 1417.1 | +13.4% | 5.46 / 0.37 | 571 / 55 |
| 5% | 128 | 57% (39–73) / 96% (78–113) | 1566.6 / 1666.0 | +6.3% | 3.86 / 0.52 | 373 / 85 |

(Garnet at 1% / 128 has 4 runs; every other cell has 5. Parentheses in the checkpoint-throughput column are the min–max over 30 windows.
Checkpoint durations are similar for the two: about 1.1–1.6 s.)

## Ablation: 128 clients

| Writes | Pooling only | Views only | Views + pooling (main) |
| --- | --- | --- | --- |
| 1% checkpoint throughput | 60% (36–72), 3 runs | 94% (73–100) | 96% (87–102) |
| 1% checkpoint duration | 1.31 s | 2.27 s | 1.59 s |
| 5% checkpoint throughput | 75% (48–90) | 90% (70–108) | 96% (78–113) |
| 5% checkpoint duration | 1.20 s | 2.41 s | 1.63 s |

## Steady-state cost without checkpoints (3 runs per cell)

| Writes | Clients | Garnet K ops/s | Member mode K ops/s | Ratio |
| --- | --- | --- | --- | --- |
| 1% | 128 | 1820 | 1814 | 99.7% |
| 1% | 256 | 2167 | 2126 | 98.1% |
| 5% | 128 | 1745 | 1768 | 101.3% |
| 5% | 256 | 2005 | 2009 | 100.2% |

## Observations

1. **Garnet suffers most when reads dominate**: with 1% writes and 16 clients, it keeps only 20% (as low as 2%) during checkpoints and
   loses 5.3 s of service per run (about 12% of 45 s). A single write to a set during a checkpoint triggers whole-set serialization, and all
   reads of that set wait meanwhile.
2. **Views + pooling stays at 96–103% in every condition**, with whole-run gains of 6–16%; with 1% writes all three client counts are at
   +13.6% or more.
3. **Almost no steady-state cost when reads dominate**: with 1% / 5% writes, member mode reaches 98–101% of Garnet's steady-state throughput
   (94% with half writes and 256 clients, see `../results_cygnus_extra/`).
4. The ablation agrees with the half-write runs: views give most of the throughput gain, and pooling shortens the view checkpoint
   (2.3–2.4 s → 1.6 s). Pooling only still has foreground whole-set serialization (60–75%).
5. Checkpoints here run every 7 s, more often than in `../results_cygnus_extra/` (two in 20 s); the whole-run gain depends on this frequency.
