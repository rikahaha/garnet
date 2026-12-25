# Read-heavy client sweep, added points (1, 4, 8, 32 clients, cygnus, 2026-12-24)

Same settings as main/ in `results_cygnus_readheavy`: ckpt-cou-measure build, 20 x 10^6 members (20 sets x 10^6), 1% or 5% writes (ZINCRBY), the rest ZSCORE;
45 s per run with BGSAVE at 5, 12, 19, 26, 33 and 40 s, `-m 32g`, server on NUMA node 1 and client on node 0; Garnet vs views + pooling, 5 runs per cell.
Command: `MAIN_CLIENTS="1 4 8 32" SKIP_B=1 SKIP_C=1 ./run_paper1_readheavy.sh`. Tables in `tables.md` (`readheavy_tables.py ... --busy-threshold 1000`).

- All 80 runs are clean: no set evicted, no stalled checkpoint (longest 2.1 s), no overlap with other users above 10 cores.
- Together with 16, 64 and 128 clients (figure: `figures/paper1_readheavy_scaling`):

| Clients | 1% writes: whole-run Garnet → V+P (K ops/s) | Gain | During checkpoints | 5% writes: whole-run | Gain | During checkpoints |
|---|---|---|---|---|---|---|
| 1 | 27 → 31 | +13.2% | 8% → 99% | 27 → 31 | +14.3% | 2% → 98% |
| 4 | 105 → 120 | +13.8% | 6% → 99% | 107 → 119 | +11.5% | 15% → 99% |
| 8 | 207 → 232 | +12.5% | 12% → 100% | 213 → 232 | +8.5% | 36% → 100% |
| 16 | 388 → 447 | +15.3% | 20% → 101% | 414 → 447 | +8.1% | 53% → 103% |
| 32 | 792 → 892 | +12.7% | 21% → 99% | 825 → 888 | +7.6% | 51% → 99% |
| 64 | 1244 → 1439 | +15.7% | 37% → 99% | 1249 → 1417 | +13.4% | 46% → 97% |
| 128 | 1564 → 1776 | +13.6% | 42% → 96% | 1567 → 1666 | +6.3% | 57% → 96% |

- Views + pooling keeps 96–103% during checkpoints at every client count. Garnet loses more with fewer clients (2–8% left at one client):
  with few clients each of them soon hits a large set that is being serialized and blocks, and no other client makes up the throughput.
- At 1% writes the gain hardly depends on the client count (12.5–15.7%). At 5% writes it is larger with few clients (+14.3% at one client) and about +8% at 8–32 clients.
