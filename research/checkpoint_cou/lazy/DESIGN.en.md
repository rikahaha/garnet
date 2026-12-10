English version of [DESIGN.md](DESIGN.md). The Chinese original is authoritative if they differ.

# On-demand loading (instant recovery): design

2026-12-03. Based on `ckpt-gc` (snapshot views + member-level deltas + side store). **Not implemented yet.**

## Goal

At recovery, a large SortedSet restores only the stub in the snapshot (set id + chain file sequence number + member count) and **does not read the chain files**. The server starts serving immediately after it has loaded the checkpoint
and replayed the AOF. A set's members are read back from the side store only when the set is accessed for the first time (by AOF replay or a client command).
At the same time, a background thread prefetches the remaining sets in order, so that most sets are already loaded before they are accessed.

Questions to answer: with AOF on, can the time to "recovered and able to serve" stay roughly independent of the total size of the large sets; and how large is the cost (latency of the first access to an unloaded set,
and the effect of background prefetch on throughput).

This is a natural extension of the delta design: the snapshot already holds only stubs, and the member data is in immutable chain files, so "read it later" works naturally. Unmodified Garnet's snapshot
stores the full object bytes, which must all be deserialized at recovery.

## Verified facts from the code

1. **AOF replay goes through the normal RMW path**: `AofProcessor.ObjectStoreRMW` calls `objectContext.RMW(...)` (`libs/server/AOF/AofProcessor.cs`),
   the same as client commands, and finally reaches the object's `Operate`. So when AOF replay touches a set, it triggers loading just like a client command.
2. **At recovery, objects are deserialized when log pages are loaded**: `RecoveryLoadObjectsPass2` calls deserialization page by page. When `SortedSetObject(BinaryReader)` reads a stub marker
   (member count = -1), it currently calls `LoadChain` immediately. On-demand loading means recording only uid / seq / member count here, without reading the chain.
3. **The SortedSet object has many public entry points that access internal data directly, not only `Operate`**: `Dictionary`, `Add`, `Equals`, `Scan`, `CopyDiff`,
   `InPlaceDiff`, `TryGetScore`, `Count`, `IsExpired`, `DoSerialize`, and the implementation methods in `SortedSetObjectImpl.cs`.
   Multi-key commands (ZUNION / ZDIFF / ZINTER, etc.) call these methods directly. **Every one of them must first ensure the set is loaded.**
4. **A copy-update clone shares internal structures with the original object** (`new SortedSetObject(this)` copies the references to `sortedSet` / `sortedSetDict`).
5. **Chain files are immutable**: read-only after being written, numbers only increase (`AllocateSeq`, `FileMode.CreateNew`), and cleanup deletes only chains that are no longer referenced.

## Design

### 1. Object state

The SortedSet object gets an "unloaded" state: it holds a **shared loader** (uid, seq, expected member count, chain start), and its internal `sortedSetDict` and
`sortedSet` start out empty. The loader is shared by the object and all its clones (a clone copies the reference). Loading fills the members into these two **shared** structures, so whichever clone
triggers loading, all clones see the full data. After loading, the loader is marked "loaded", and later checks are a single read.

### 2. `EnsureLoaded()` at every entry point

- Every method that reads or writes internal data calls `EnsureLoaded()` at its start. To avoid missing an entry point, the approach is the same as in the member store: route access to `sortedSetDict` / `sortedSet`
  through private properties that call `EnsureLoaded()`; direct field access remains only in the constructors and the load function (checked with grep at build time).
- `EnsureLoaded()`: loaded → return immediately; unloaded → take the loader's lock, check again (double-checked), call `LoadChain`, fill in the members, record the actual size,
  mark as loaded. Concurrent first accesses to the same set load it only once; the others wait.
- Loading runs synchronously on the request thread. This request (and requests queued on the same set) waits for loading to complete: about 0.3–0.6 s for 1 million members (read 18–20 MB and parse).
  This is the cost of "moving loading from startup to first access"; background prefetch tries to do it earlier (Section 4).

### 3. Interaction with checkpoints

- **A snapshot flush meets an unloaded set**: write the same stub again (same uid / seq) without reading the chain, and record this chain in this checkpoint's references.
  A cold set costs nothing to checkpoint.
- **A copy-update meets an unloaded set** (first modification during a checkpoint): version v is exactly the content of the chain files, which is immutable, so **no view needs to be opened**:
  writing a stub when the old record is flushed is enough. The clone has to perform the modification, so the clone calls `EnsureLoaded()` first.
- **After loading completes**: the set keeps the stub's uid, and its chain state is set to `BaseSeq = seq`, `ChainStart = chain start`, `lastSeq = seq`. The loaded members do not count as
  "changes" (the bulk-load path does not call `CountChange`, the modification round is set to 0, and `baseEpoch` takes the current round). Then the next checkpoint can write a delta directly on the
  pre-recovery chain, **without first writing a full version after recovery as is done now**. This item can be implemented in a second step; the first step keeps the current approach (new uid, full write next time).

### 4. Background prefetch

- After recovery completes (AOF replay finished), start a background thread that calls `EnsureLoaded()` in some order on all sets that are still unloaded.
- Order: by default, the order in which sets were met during recovery; optionally, "most recently accessed in the AOF first".
- Configurable parallelism (reading chain files and parsing can be multithreaded; they are independent). It competes with request threads for CPU, so its effect on post-recovery throughput must be measured.
- With prefetch switched off, it is pure on-demand loading, used for comparison.

### 5. Main log

Stubs must not appear in the main log (a rule ckpt-delta already has). When an unloaded set has to be written into the main log (read-only region flush, eviction), call `EnsureLoaded()` first, then write the full data.

### 6. Cleanup rules

- Post-recovery cleanup (`OnRecoveryCompleted`) currently relies on the references recorded by `LoadChain`. Change it to record the reference **when the stub is deserialized** (without reading the chain),
  so that chains of unloaded sets are not deleted.
- Cleanup after each later checkpoint completes is unchanged: an unloaded set rewrites its stub in the snapshot, and the reference is recorded as usual.
- If the old chain is kept after loading (Section 3), the old chain stays referenced until a new chain starts; the cleanup rules are unchanged.

### 7. Memory accounting

The stub contains the member count. While unloaded, `HeapMemorySize` is estimated as "member count × average size per member"; after loading it is changed to the actual value. It must be verified how, in Garnet / Tsavorite,
a change in object size is reported to the log size tracker (confirm before implementation).

### 8. Failure semantics (different from now; must be made explicit)

Now: a missing or corrupted chain file → error at recovery, and the server does not start. With on-demand loading, this error is deferred to the first access. Handling:

- At recovery, do a **lightweight check** on each stub: every file in the chain exists, and the file header's uid / seq / baseSeq match (read only the header, not the content). On failure, fail recovery
  as now.
- The full checksum check is done at load time. If loading fails, the command returns an error, and the set stays in the "unloaded + failed" state and is logged. It must not silently return an empty set.

### 9. Switches

`GARNET_SORTEDSET_LAZY=1` (requires delta mode); `GARNET_SORTEDSET_PREFETCH_THREADS` (0 = no prefetch).

## Not done

**Deferring AOF replay per key** (buffering AOF commands for unloaded sets and running them when the set is accessed): multi-key commands, transactions and Lua scripts make ordering hard to guarantee, and the correctness risk is high.
The AOF is still replayed in the original order; only loading is deferred until a command touches the set.

## Risks

1. Missing an entry point that accesses internal data → wrong results for an unloaded set. Mitigation: route access through private properties + grep check + run regression tests in the "all unloaded" state.
2. The first-access latency (0.3–0.6 s) will, under uniform access, concentrate right after recovery; this effectively moves the stall to after recovery. Must be measured, and mitigated by prefetch.
3. Inaccurate memory accounting may trigger unwanted eviction after recovery (which loses data in cache mode).
4. Under uniform access the AOF touches almost all sets, so on-demand loading saves little; the benefit is mainly in scenarios with concentrated hot spots and many large sets.

## Test list

1. Unit: every public entry point of an unloaded object triggers loading and gives the same result as a loaded object (method by method); concurrent first accesses load only once; after a clone triggers loading, the original object sees the data.
2. Unit: a snapshot in the unloaded state writes a stub whose content matches the original chain; after a copy-update, the old record writes a stub and the clone gets the full data.
3. End-to-end (AOF): checkpoint + writes (AOF) → kill -9 → on-demand recovery → content exactly identical to before the crash; in both settings, without prefetch and with prefetch.
4. End-to-end: after recovery, do not access some sets, checkpoint again, recover again; cold sets have correct content and their chains have not been cleaned up.
5. End-to-end: a chain file deleted or corrupted → the lightweight check at recovery reports an error; only the content corrupted (header correct) → the first access returns an error, not an empty set.
6. Regression: SortedSet tests pass with `GARNET_SORTEDSET_LAZY=1` and everything unloaded after recovery.

## Experiments

- AOF on, 20 × 1 million members (and 200 × 100,000 members); after a checkpoint, keep writing for a while, then kill -9.
- Compare: unmodified Garnet, delta (load everything at recovery), delta + parallel loading, on-demand loading (no prefetch / prefetch).
- Metrics: time until recovered and able to serve, time until everything is loaded, throughput and latency in the first 10 seconds after recovery (including the latency of the first access to a cold set).
- Workloads: uniform access across sets, hot spots across sets (Zipf; requires adding a "Zipf over sets" option to the benchmark client).

## Implementation order

1. Parallel loading (multithreaded chain reading at recovery), as a comparison point; also useful on its own.
2. The object's "unloaded" state + routing through `EnsureLoaded` + unit tests 1 and 2.
3. Recovery path: stubs only record references, lightweight check, cleanup rules; end-to-end tests 3–5.
4. Background prefetch.
5. Keep the old chain after loading (no full write needed after recovery).
6. Experiments.
