English version of [SORTEDSET_LOSS_UNDER_MEMORY_LIMIT.md](SORTEDSET_LOSS_UNDER_MEMORY_LIMIT.md). The Chinese original is authoritative if they differ.

# Clarified: SortedSet "data loss" under `-m 8g` is normal eviction in cache mode, not a Garnet bug

Recorded 2026-11-27 / 28. Found while measuring the recovery time of delta checkpoints (`delta/recovery_time.py`).

## Conclusion

None of our experiments used `--storage-tier`. Garnet's default is `EnableStorageTier = false` (`libs/host/defaults.conf`). In this case the main log device is
`NullDevice` (`kvSettings.LogDevice = new NullDevice()` in `GarnetServerOptions.cs`), and Garnet acts as a **cache**: when the memory limit `-m`
is exceeded, evicted records are simply discarded. What is discarded is the whole key (one SortedSet is one record). The ZINCRBY in the workload then re-creates the set,
so we see "only a few thousand to a little over ten thousand members left": that is the number of distinct members written again after the eviction.

Verification (completely unmodified `main`, `66172eb`, same `-m 8g`, same workload, BGSAVE at seconds 1/4/7, `diag_loss.py`):

| Main log | Eviction occurred? | Sets that shrank |
| --- | --- | --- |
| Default (NullDevice, cache mode) | Yes (the whole log was evicted at the 3rd BGSAVE) | 11–14 of 20 |
| `--storage-tier --logdir ...` (real log device) | Yes (HeadAddress 64 → 1984) | **0**; after eviction, read back from disk, all 1,000,000 members |

Thanks to an external reviewer for pointing this out. The initial guess ("some record was written to disk as an empty object") was wrong and has been removed.

## Observations that still hold

- `-m` includes object heap memory. After loading 20 × 1,000,000 members, `Log.CurrentHeapSizeBytes` = 3.2 GB; each checkpoint under a write workload adds about 3.2 GB
  (measured 3.2 → 6.4 GB in storage-tier mode; 9.6 GB after 2 checkpoints in cache mode). These are measured values from `INFO STORE`; exactly which objects or buffers are being accounted
  was not confirmed from the source code (the copy-update clone shares internal collections with the old object, and the old version also has serialized bytes; both may be counted).
- Therefore, under `-m 8g`, large sets + consecutive checkpoints quickly trigger eviction.

## Impact on this research

1. **All earlier experiments ran in cache mode (NullDevice).** This is fine for in-memory throughput and stall measurements, but the configuration must be stated in the paper;
   and the memory limit must be large enough, otherwise we measure "eviction + rebuild" behavior. From now on, use a large `-m` (for example 32g; `-m` is a limit, not a preallocation) and check set sizes at the end of each run.
2. The earlier throughput experiment with `-m 8g`, 1,000,000 members, 2 checkpoints: the trace of member mode shows the sets were complete at both checkpoints;
   the unmodified Garnet configuration did not record set sizes, so we cannot confirm whether eviction occurred. "With pooled serialization, the 2nd checkpoint takes only about 0.9 s" is marked as to be verified, and will be re-measured with a large `-m`.
3. **The protection of delta checkpoints that "a stub never enters the main log" is never exercised in cache mode** (the main log is not written to disk). The scenarios of
   `delta_correctness.py` must additionally be tested under `--storage-tier`.

## Reproduction

```
# Unmodified Garnet: git worktree add --detach <dir> main && dotnet build <dir>/main/GarnetServer/GarnetServer.csproj -c Release
GARNET_DLL=<dir>/main/GarnetServer/bin/Release/net10.0/GarnetServer.dll python3 research/checkpoint_cou/delta/diag_loss.py
STORAGE_TIER=1 GARNET_DLL=... python3 research/checkpoint_cou/delta/diag_loss.py
# MEM (default 8g), SAVEAT (default 1,4,7), MEMBERS (default 1000000) can be changed via environment variables
```
