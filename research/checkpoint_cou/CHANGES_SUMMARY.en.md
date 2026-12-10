English version of [CHANGES_SUMMARY.md](CHANGES_SUMMARY.md). The Chinese original is authoritative if they differ.

# Improving checkpoints of large collections: summary of changes so far

Updated 2026-11-28. Branches: `ckpt-cou` (member-level snapshot views) and `ckpt-delta` (member-level delta checkpoints on top of it). `main` is unchanged.

## 1. The problem

Garnet uses CPR for consistent checkpoints: at the start, the version switches from v to v+1, and then the version-v data is written to disk. A SortedSet is a single record in the log.
So when a large collection is modified for the first time during a checkpoint, Garnet must first preserve its version v. It does this by serializing the whole collection
on the thread that handles the request, while holding the record lock (`HeapObjectBase.CacheSerializedObjectData`). For a collection with 1 million members this takes tens to hundreds of milliseconds. This request, and every later request that accesses
the collection, is blocked. We measured that during a checkpoint, unmodified Garnet keeps only 1–56% of its steady-state throughput, and the slowest requests wait 0.1–1.5 s.
A lower write share makes it worse, not better: when writes are only 1% of requests, a single write triggers serialization of the whole collection and blocks all reads that access it, and throughput falls to 1–3%.

The original Garnet paper (VLDB 2026) says checkpoints are non-blocking. This refers to how threads coordinate the version switch. The paper's experiments do not measure "request latency during a checkpoint
while large objects are continuously updated". This is what we study.

Core idea: move the CPR version boundary from "one record" down to "each member of the collection".

## 2. Branches and switches

| Switch (environment variable) | Effect | Branch |
| --- | --- | --- |
| `GARNET_SORTEDSET_MEMBER_CHECKPOINT=1` | Member store + snapshot views | ckpt-cou |
| `TSAVORITE_SERIALIZE_POOLED=1` | Serialization writes into pooled 64 KB chunks (fewer large array allocations and less GC) | ckpt-cou |
| `GARNET_SORTEDSET_DELTA=1` | Large collections are written to chain files + a stub is placed in the snapshot (delta) | ckpt-delta |
| `GARNET_SORTEDSET_DELTA_MIN` | Minimum member count for using deltas, default 10000 | ckpt-delta |
| `GARNET_SORTEDSET_DELTA_RATIO` | If the changed share exceeds this ratio, the collection is written inline into the snapshot, default 0.10 | ckpt-delta |
| `GARNET_SORTEDSET_DELTA_LIST` | Read the delta from the change list (default 1); 0 = scan all members (for comparison) | ckpt-delta |
| `TSAVORITE_COU_TRACE`, `GARNET_DELTA_TRACE`, `GARNET_GC_TRACE`, `GARNET_GC_EVENTS` | Research logging: checkpoint phases, chain file writes and per-step timing, GC sampling, GC events | both |

With all switches off, the behavior is the same as unmodified Garnet.

## 3. Phase 1 (ckpt-cou): member-level snapshot views

### 3.1 Approaches tried first, later abandoned or kept as a comparison

- **Pre-serializing large objects before the checkpoint** (`b0e81a2`): a background thread serializes large objects ahead of time, and copy-update uses the result directly. This removes part of the waiting,
  but if the object is modified after pre-serialization, the work must be redone, and the stall remains.
- **Pooled buffers** (`1a0aa9b`): serialization writes into reused 64 KB chunks instead of one large MemoryStream. This reduces large object heap allocations and GC. It was later kept as
  `TSAVORITE_SERIALIZE_POOLED`.
- **Capture first, then write to disk, during flush** (`dfcd0eb`): the flush thread releases the object as soon as serialization is done, so the disk write does not hold the object, and the result is given to copy-update for reuse.
  This removes the "waiting for the disk write" part, but the part where copy-update serializes by itself remains.
- **A standalone member-level snapshot protocol** (from `0528853`): we first implemented and tested, outside Garnet, a data structure that "keeps old values per member". On cygnus we measured
  stalls under continuous inserts and deletes, writer priority, batch reuse, and a segmented array layout, and then integrated it into Garnet.

### 3.2 Final approach

1. **Member store** (`SortedSetMemberStore`, `66a7cdf`): all member writes of a SortedSet go through it. Members are kept in segmented arrays (4096 per segment,
   each array below the large object threshold). Each member has a monotonically increasing id, and members are linked in id order.
2. **Snapshot view** (`9cf889d`): when a collection is modified for the first time during a checkpoint, the whole collection is no longer serialized. Only a boundary is recorded (the largest id and the member count at that moment).
   This takes about 2.5 µs, and the request continues immediately. When a member within the boundary is modified for the first time, its old score is recorded first, and deleted members are kept for the time being. So version v can be read without copying the whole collection.
3. **Background read**: the thread that writes the snapshot reads the view in batches (128 members per batch) and writes exactly the same format as before, so the snapshot format and the recovery code are unchanged.
   During the read, write requests have priority (when a writer is waiting, the reader yields once).
4. **New states in Tsavorite**: `VIEW_OPEN`, `VIEW_FLUSHING`, `VIEW_FLUSHING_SUPERSEDED`, and the registry `CheckpointSnapshotViews`
   (enabled when a checkpoint starts; when it ends or aborts, all views are closed together to avoid leaks).
5. **Fallback**: collections with member expiration times do not use views and take the original whole-object serialization path.

## 4. Phase 2 (ckpt-delta): member-level delta checkpoints

### 4.1 First, estimating the savings (`d0ddf9e`)

For each member we record "the last round in which it was modified". At checkpoint time we count how many bytes "writing everything" and "writing only the changes" would each take, without changing what is written. Local results: when 1% of members are modified, the delta
is about 1% of the full size; under hotspot workloads it is 0.6–24%. The counts were checked member by member against the members the script actually modified, and they match.

### 4.2 Design choice (`15f9bfc`, `delta/DESIGN.md`)

A delta cannot refer to files of an older checkpoint, because Garnet keeps only the latest checkpoint and also deletes all other checkpoints during recovery. So we chose option B:
Garnet stores the member data itself in a separate directory, and the snapshot contains only a "stub".

### 4.3 Implementation (`ff1f8c5`)

- **Chain files**: `checkpoints/sortedset-members/<collection id>/<sequence number>.m`. One chain per collection: one full version, followed by at most 4 deltas
  (new or modified members, and the keys of deleted members). The end of each file holds the entry count and a checksum (currently XxHash64).
- **Stub**: the record of this collection in the snapshot contains only "collection id + sequence number + member count".
- **Write order**: the chain file is written and fsync'ed on the flush thread before the stub is written. A checkpoint commits only after the snapshot is fully written, so a file referenced by a committed stub is always on disk.
- **When the base advances**: this depends only on whether the chain file has reached disk, not on whether the checkpoint succeeds. If the checkpoint aborts, the file is still there and the next checkpoint can still refer to it.
- **File numbers only increase** (fixed 2026-11-29, pointed out by an external review): each collection's file numbers are issued by `AllocateSeq()` and do not go back to 1 after the base version is discarded.
  Files are created with `FileMode.CreateNew`, which fails if a file with the same name already exists. Previously the number was "base version + 1". After the base version was discarded, a new chain would start at number 1 and overwrite the old file.
  If a crash happened before the new chain was committed, the last completed checkpoint would read the overwritten file number 1. The checksum would still pass, and recovery would silently produce wrong scores.
- **Base version information is read in one step** (fixed 2026-11-29, pointed out by an external review): when writing a chain file, under a single lock acquisition we confirm that the view's base version is still valid and take the base version number,
  the chain start, and the delta count (`TryGetBase`); after that only these values are used. Previously the check and the reads were separate. If a foreground write discarded the base version in between, a delta with "base version number 0"
  could be written, and recovery would report an error.
- **Recovery**: when a stub is read, the chain is read from the side store, starting from the full version and applying the deltas in order (deletes first, then adds). A missing file, a checksum failure, or a chain mismatch all report an error; wrong data is never silently recovered.
- **Cleanup**: after a checkpoint completes and after recovery completes, chains not used by the latest checkpoint are deleted.
- **Stubs never go into the main log**: objects in the main log may be deserialized later, but chain files get cleaned up. Tsavorite's flush code sets a thread flag while writing the snapshot
  (`HeapObjectBase.InSnapshotFlush`), and stubs are written only then; writes to the main log always write the full data. If a superseded old object holds only bytes that are "valid only for the snapshot",
  an empty object is written to the main log (the object is already unreachable).
- **Fallback**: member expiration times, cluster mode, databases other than database 0 (once any other database takes a checkpoint, stubs are no longer written).

### 4.4 Change list (`e49dbb1`)

Opening a view no longer copies the deleted keys (fixed 2026-11-29, pointed out by an external review): only the end position of the list is recorded, and the background thread that writes the chain file reads it, filtered by round
(`ReadDeletedKeys`). If the base version is discarded while a view is open, clearing the list is deferred until the view closes. Previously, opening a view copied D deleted keys under the lock, which is O(D),
and when the open was triggered by the first write, this time was charged to the request.

In the first version, finding the modified members required scanning all members of every collection. This was changed: when a member is modified (or newly added) for the first time in a round, an entry is appended to the change list
(round, slot, member id). Writing a delta reads only this list, and the member id prevents misreading a slot after it has been reused. Closing a view also no longer walks all members;
it only processes a list of "slots that kept an old value".

### 4.5 Writing inline into the snapshot when many members changed (`9ef59ed`, `2cc2be9`)

Under high load we found that writing the full version to the side store is slow (encoding 20 collections of one million members takes more than 2 seconds), and that a delta with about 20% changed members is also slower than view mode. Therefore:

- When more than 10% (`GARNET_SORTEDSET_DELTA_RATIO`) of members changed between two checkpoints, the collection is written inline into the snapshot, the same as in view mode. Once the changes drop again, a full version is written
  to the side store once more to rebuild the chain. The first checkpoint and the first checkpoint after recovery also are written inline into the snapshot (all members count as newly added).
- When the change list exceeds half of the collection (or the deleted-key list exceeds 1/4), the base version is discarded and the next checkpoint writes a full version. This cap is separate from the 10% threshold. Previously the cap was 1/4.
  Writes during a long full-version write would overflow the list, causing the base version to be discarded and the next checkpoint again to write only a full version, which formed a loop.
  More precisely: if a view is reading when the base is discarded, clearing the lists is deferred until the view closes. On the ckpt-gc branch, nothing more is appended to the two lists after the discard (later entries are no longer useful),
  so the list length never exceeds its length at the time of the discard. On the ckpt-delta branch, entries are still appended during this period, and the peak has not been measured.

### 4.6 Research logging

Per-step timing (finding changes, encoding, commit, fsync), server memory, GC sampling every 10 ms, and runtime GC events (generation, type, reason, and start and end of the thread suspension for each GC).

### 4.7 Fewer memory allocations and less work under the lock (branch ckpt-gc, 2026-12-03)

The GC logs show that our configuration has more intermediate-generation (gen1) collections than unmodified Garnet. Unmodified Garnet also has young-generation pauses of 100–300 ms (caused by Garnet's own data structures). On `ckpt-gc`:

- The change list, the deleted-key list, and the list of slots that kept old values are now chunked queues (`ChunkedQueue`, 64 KB per chunk, below the large object threshold; when entries are removed from the head, whole chunks are returned for reuse),
  instead of reallocating a large array as a List does.
- Reading the change list no longer uses a HashSet for deduplication: only the entry from "the round in which the member was last modified" is emitted, with no memory allocation.
- When `CommitBase` (which holds the member store lock) trims the lists, it uses binary search to find the number of entries to remove, instead of scanning entry by entry (an external review pointed out O(n) work under the lock).
- While the base version has been discarded and the view has not yet closed, nothing more is appended to the two lists (an external review pointed out that the lists could temporarily exceed the cap).
- Research timing: the lock hold time of `CommitBase` and the longest time a foreground write waited for the lock since the view was opened, written to the delta trace (`commitbase_hold_us`, `max_writer_wait_us`).

**Server results (2026-12-06, `delta/results_cygnus_gc2`, tables generated by `delta/gc_tables.py`; each setting was run only once): no improvement was observed.**
The new version (ckpt-gc) and the old version (ckpt-delta `730b346`) have the same throughput, but under all 4 workloads the new version has higher maximum latency
(143 / 281 / 277 / 675 ms, vs. 55 / 201 / 177 / 404 ms for the old version). Single measurements vary a lot, so this difference cannot yet be taken as a conclusion.
Breaking down the GC events shows:

- In **unmodified Garnet**, the long stalls come mainly from the start phase of background gen2 collections. There are 7–9 per run, triggered by large object allocations (serialization buffers), and the longest is 487–845 ms.
- **Our configurations** almost never trigger background gen2 (0–2 times), but they have blocking gen0 / gen1 collections, the longest being 100–650 ms.
  These collections are all triggered by small object allocations, and the heap holds tens of millions of member objects, so each collection has a large range to scan. This is a cost of Garnet's object layout itself;
  the allocations removed by ckpt-gc are not enough to change it.
- The lock hold time of `CommitBase` is always below 0.1 ms. Writer threads waited for the lock for up to 99–133 ms, but holding the lock itself is not slow,
  so such long waits are probably caused by GC pauses that happen to occur while the lock is held or being waited for (not yet verified by aligning events one by one).

Conclusion: under this workload, the long stalls of all configurations are determined by the .NET GC. Reducing them further requires changing the storage layout of members (fewer objects)
or tuning the GC settings, not further reducing allocations on the checkpoint path.

### 4.8 Reading chain files in parallel during recovery (`f61b92d`)

When a checkpoint completes, a manifest (`prefetch.manifest`) is written that lists the chains this checkpoint refers to. During recovery, chain files are first read on N threads according to the manifest and the deltas are merged;
when deserialization reaches a stub, it takes the result that has already been read. The number of threads is set by `GARNET_SORTEDSET_RECOVERY_THREADS`, default 8; 0 disables it.

Server results (20 × 1 million members, each setting repeated 3 times, `delta/results_cygnus_gc2/recovery.csv`):

| Method | Recovery time (3 runs) |
|---|---|
| Baseline | 7.25 / 7.23 / 7.39 s |
| Delta, not parallel | 12.33 / 12.22 / 12.19 s |
| Delta, 4 threads | 5.08 / 5.06 / 5.07 s |
| Delta, 8 threads | 3.94 / 4.01 / 4.00 s |
| Delta, 16 threads | 3.72 / 3.74 / 3.68 s |

- The 3 runs of each setting differ by at most 2%. Locally, one anomalous run of 83 s occurred; it did not occur again on the server.
- Without parallelism, delta recovery is 1.7 times slower than unmodified Garnet, because it must read chain files and merge deltas. With 4 threads it is already faster than unmodified Garnet; with 8 threads it takes only 55% of the unmodified Garnet time.
  Beyond 8 threads it gets hardly any faster.
- In this run the chains held at most 1 delta: the first checkpoint after loading the data had a high change ratio and was written inline into the snapshot as a whole; the second wrote a full file; only the third wrote a delta.
- In the first run on the server, the benchmark program sent BGSAVE before the previous checkpoint had completed, was refused, and exited. Now `recovery_time.py`
  sends BGSAVE itself: it waits for the previous one to complete before sending, and retries if refused. The partial results of the interrupted run are in `recovery_aborted_run/` and agree with the rerun.

## 5. Correctness validation

- **Unit tests** (`test/standalone/Garnet.test.collections/`):
  - `SortedSetSideStoreTests` (7 tests): writing and reading chains, delete and re-add, a missing / corrupted / truncated file or a file of another collection must all report an error, uncommitted files are deleted, cleanup rules.
  - `SortedSetMemberStoreDeltaTests` (4 tests): randomly and repeatedly change scores, delete, and re-insert the same member, with writes happening before the view boundary, after it, and during the read;
    "base version + delta" is compared member by member against the state at the boundary. When a bug is planted on purpose (ignoring old scores when reading the delta), the tests fail.
- **End to end** (`delta/delta_correctness.py`, run in both cache mode and with `--storage-tier`): kill -9 and recover after continuous writes during 7 checkpoints
  (the result is a consistent prefix); delete a collection and recreate it, continue writing after recovery and recover again; kill -9 during a checkpoint, 8 times in total (the result is always the previous checkpoint or the one in progress);
  checkpoint + AOF replay.
- **Regression**: with all collections forced to use deltas (threshold 1), all 362 SortedSet tests and all 853 collection-related tests pass. The main Garnet test suite gives the same results with the switches on and off
  (the same 4 local port detection tests fail, unrelated to the changes).

## 6. Experiments and main results (cygnus)

Setup: the server is pinned to NUMA node 1 (48 logical CPUs) and the benchmark client to node 0; 20 SortedSets × 1 million members; ZSCORE / ZINCRBY, uniformly random;
`-m 32g`, cache mode. All result directories are under `research/checkpoint_cou/`, and each has a RESULTS.md.

1. **Throughput during checkpoints** (16 connections): unmodified Garnet keeps only 1–56% of steady-state throughput; views + pooled serialization and delta both stay at about 90–110%. Steady-state throughput is the same for all three configurations.
2. **Checkpoint duration vs. change ratio** (`delta/results_cygnus_churn/`, 16 connections, checkpoints 3–6):

   | Members changed between two checkpoints | Baseline | Views + pooled | Delta |
   | --- | --- | --- | --- |
   | 0.16% | 0.58–0.88 s | about 0.95 s | 20–34 ms |
   | 0.8% | 0.49–0.76 s | about 0.97 s | 63–114 ms |
   | 3.1% | 0.46–0.69 s | about 0.99 s | 0.22–0.32 s |
   | 7.4% | 0.51–0.66 s | about 1.0 s | 0.51–0.60 s |
   | about 14% (above the threshold, is written inline into the snapshot) | 0.45–0.69 s | about 1.05 s | about 1.03 s |

   The delta duration is roughly proportional to the number of changed members; the crossover with view mode is at about 13–15% changed.
3. **Costs**: the first delta checkpoint is written inline into the snapshot (about 1.8 s, the same as views), and the second, which builds the chain, takes about 2.5 s; recovery takes 11.3–11.8 s, vs. 7.4 s for unmodified Garnet.
4. **SAVE without load** (following Section 8.6 of the paper): the second SAVE after changing 1%: unmodified Garnet 0.93 s, views 0.98 s, delta 0.37 s (writes only 4 MB).
5. **Small-collection comparison** (following Figure 7a of the paper, Resp.bench ZADDREM, 1024 nearly empty collections): member mode is 8–16% slower at 1–16 connections and shows no difference at 64 connections.
6. **High load** (64 / 128 connections, `delta/results_cygnus_churn_hi/`): before the 10% threshold, delta checkpoints took 2–4 s, slower than view mode (about 1.5 s).
   After the threshold was set to 10%: with about 0.5–0.6% changed, delta takes 56–106 ms (views about 1.3 s); with about 2.5–3%, 0.26–0.59 s; with about 9%, 0.85–1.05 s (views about 1.36 s);
   above 10% it automatically is written inline into the snapshot, the same as views. Throughput during checkpoints: unmodified Garnet 8–55%, views and delta mostly 80–110%. The chain-building checkpoint takes 3.2–3.3 s under high load.

## 7. Findings and clarifications

- **The "lost data" in collections under `-m 8g` is not a Garnet bug**: our experiments did not enable `--storage-tier`, so the main log is a null device and Garnet effectively acts as a cache; when the memory limit is exceeded,
  whole keys are evicted. With the storage tier enabled, the same workload loses nothing. All later experiments use `-m 32g` and check the collection sizes at the end. (This was pointed out by an external review.)
- **All remaining long stalls come from GC**: every case in which all connections stall at the same time for ≥ 100 ms coincides, in the view and delta configurations, 100% with times when the .NET runtime actually suspended threads
  (for example 700 ms vs. 713 ms). In unmodified Garnet about 2/3 are GC and the rest is serialization blocking. The trigger is almost always ordinary small object allocation; even young-generation collections pause for 150–630 ms,
  and the member store makes this worse (each member adds references).
- **Garnet uses Server GC**, and background GC is enabled by default, yet there are still pauses of 1.1–1.4 s.

## 8. Known limitations and next steps

Limitations:

- **Multiple Garnet instances in the same process share the side store**: the side store's directory and reference table are static variables, so an instance started later overwrites the directory, and cleanup may also delete files of another instance
  (pointed out by an external review). This does not affect the server experiments, which run one instance per process; it affects embedded use and in-process tests. Fix: make the side store per instance, and let deserialization during recovery find the instance it belongs to.
- **Wording in the paper**: we can say "the first modification of a large collection does not need to serialize the whole collection synchronously", and "opening a view does not scan all members and does not copy the deleted keys".
  Opening a view still iterates over the per-round summary counts (proportional to the number of checkpoints since the last base version, usually only one or two entries), and each write also has constant overheads such as recording the old value and the change list,
  so we do not write "strictly O(1)".

- Small collections are 8–16% slower at low concurrency (the member store applies to all collections).
- Writing the full version to the side store is slow (encoding is the bottleneck), so the chain-building checkpoint takes about 2.5 s, and recovery is also about 4 s slower than unmodified Garnet.
- Only SortedSet is supported; cluster mode and multiple databases do not support deltas.
- All experiments are in cache mode on a single machine.

Candidate next steps:

1. Speed up full-version encoding in the side store (accumulate into large blocks before writing), to shorten the chain-building checkpoint and recovery.
2. Reduce GC stalls: make the member store GC-friendly (for example, put keys into large contiguous memory blocks and reduce the references per member), or evaluate GC settings.
3. Do not use the member store for small collections (threshold + conversion), or state the limitation in the paper.
4. Related-work survey (Redis/Valkey fork snapshots, Valkey fork-less save, Dragonfly snapshots, Zigzag / Ping-Pong / CALC), to confirm novelty.

## 9. Code changes by file

Relative to the branch point `66172eb` (`git diff 66172eb..ckpt-delta -- libs test`): 20 files in total, about 2760 lines added.

### Tsavorite (storage layer, `libs/storage/Tsavorite/cs/src/core/`)

- **`Allocator/HeapObjectBase.cs`** (base class of large objects; the most changes, about 400 lines)
  - Three new virtual methods, implemented by SortedSet: `TryOpenSnapshotView()` (opens a view; not supported by default), `WriteSnapshotView(BinaryWriter)`
    (writes from the view; returns "whether the written content is valid only for the snapshot"), and `CloseSnapshotView()`.
  - `CacheSerializedObjectData()` (where copy-update preserves version v): during a checkpoint, it first tries to open a view and register it, sets the state to `VIEW_OPEN`,
    and returns immediately, no longer serializing the whole object on the request thread. If the object's view is being read by a flush, it marks the object "superseded" instead of waiting. The path outside checkpoints is unchanged.
  - `Serialize()` (called during flush): when the object is idle, it first tries to open a view and writes from the view (`FlushFromView`); when it meets an object in `VIEW_OPEN`, it takes over reading its view.
  - New `FlushFromView()`: reads bytes from the view and then writes them out; if the object is superseded during the read, the bytes are kept for later flushes of the same checkpoint.
  - New `EndSnapshotView()`: at the end of a checkpoint, closes views that were not read and releases leftover bytes.
  - For deltas: the thread flag `InSnapshotFlush` (whether the snapshot file is currently being written) and `serializedDataSnapshotOnly`; bytes valid only for the snapshot are written as an empty object when writing to the main log.
  - Early prototypes: publishing and reusing pre-serialization results (`PublishPreSerialized`, `TryPreSerialize`, `ResetPreSerialized`), and capture-then-write during flush
    (`SerializeViaCapture`). These are controlled by switches and disabled by default.
- **`Allocator/SerializationPhase.cs`**: new states `PRESERIALIZED`, `VIEW_OPEN`, `VIEW_FLUSHING`, `VIEW_FLUSHING_SUPERSEDED`.
- **`Allocator/CheckpointSnapshotViews.cs`** (new file): registry of the views opened by the current checkpoint, `Begin()` / `TryRegister()` / `End()`;
  all are closed together at the end.
- **`Allocator/SerializedObjectData.cs`** (new file): cached serialized data. By default it is one array; with `TSAVORITE_SERIALIZE_POOLED=1` it is a sequence of
  pooled 64 KB chunks (reference counted; returned to the pool after the last user releases them). `Capture(Action<BinaryWriter>)` is used to capture what a view writes.
- **`Allocator/CheckpointPreSerializer.cs`** (new file, early prototype): at the start of a checkpoint, background threads serialize large objects ahead of time
  (`TSAVORITE_PRESERIALIZE_THREADS`), and sharing of flush captures (`TSAVORITE_FLUSH_CAPTURE`). Disabled by default.
- **`Allocator/CheckpointObjectTrace.cs`** (new file): research trace (`TSAVORITE_COU_TRACE`) that records serialization time in copy-update / flush
  and checkpoint phases (`ckpt_prepare`, `ckpt_flushed`).
- **`Allocator/ObjectAllocatorImpl.cs`**: sets the `InSnapshotFlush` flag before and after the snapshot flush calls `WriteRecordObjects`; implements
  `CollectPreSerializeCandidates()` (finds large objects in memory, for the pre-serialization prototype).
- **`Allocator/AllocatorScan.cs`**: default empty implementation of `CollectPreSerializeCandidates()`.
- **`Index/Checkpointing/SnapshotCheckpointSMTask.cs`**: enables view registration in the checkpoint's PREPARE phase (`BeginSnapshotViews`),
  and closes it at PERSISTENCE_CALLBACK and in `OnAbort` (`EndSnapshotViews`); starting and stopping the pre-serialization prototype; trace points.

### Garnet (server, `libs/server/`)

- **`Objects/SortedSet/SortedSetMemberStore.cs`** (new file, about 660 lines): the member store.
  - In default mode it is a plain dictionary (as before); in member mode it is segmented arrays + a chain linked by id + a write lock. It exposes the dictionary interface
    (`TryGetValue`, indexer, `Add`, `Remove`, enumeration).
  - Snapshot views: `TryOpenView()` (records the boundary), `ReadInto()` (reads in batches along the chain, writer priority), `Done()`, `Close()` (processes only the slots that kept old values);
    `Capture()` records the old score when a member is modified for the first time.
  - For deltas: each member's modification round (`ModEpoch`), per-round change / delete counts, deleted keys (`deletedKeys`), the change list (`changedSlots`),
    `TryBeginChangeListRead()` / `ReadChanged()` (read only modified members), chain state (`Uid`, `BaseSeq`, `ChainStart`, `ChainDeltas`),
    `CommitChainFile()` / `ResetChain()` / `DropBase()`.
- **`Objects/SortedSet/SortedSetObject.cs`**
  - The type of the internal dictionary `sortedSetDict` changes from `Dictionary<byte[], double>` to `SortedSetMemberStore`; in member mode the `Dictionary` property returns a copy,
    to ensure that all writes go through the member store.
  - Implements `TryOpenSnapshotView()` / `WriteSnapshotView()` / `CloseSnapshotView()`. `WriteSnapshotView` decides how to write: writing to the main log, a small collection,
    or changes above the threshold → write inline (`WriteViewInline`, same format as before); otherwise write a chain file + stub (`WriteViewToSideStore`: choose full version or delta,
    read from the change list, fsync, commit the chain state, record the reference).
  - Constructor (recovery from bytes): when it reads the stub marker `-1`, it reads the chain from the side store (`SortedSetSideStore.LoadChain`) and checks the member count.
- **`Objects/SortedSet/SortedSetSideStore.cs`** (new file, about 420 lines): the side store. Writing chain files (`Writer`: writes entries; `Commit` writes the trailer and fsyncs;
  deleted if not committed), reading (`LoadChain`: walks back along the chain to the full version and then applies the rest in order, verifying each file), cleanup (`OnCheckpointCompleted` / `OnRecoveryCompleted`),
  configuration (`Configure`, `DisableWrites`), switches (`DeltaMode`, `MinMembers`, `MaxDeltaRatio`).
- **`Objects/SortedSet/SortedSetDeltaTrace.cs`** (new file): research trace (`GARNET_DELTA_TRACE`): for each collection and each write, the write method, byte count, change count, and per-step timing.
- **`Objects/SortedSet/GcTrace.cs`** (new file): research GC logging (`GARNET_GC_TRACE` samples every 10 ms; `GARNET_GC_EVENTS` runtime GC events).
- **`StoreWrapper.cs`**: at startup, configures the side store directory (`<checkpoint directory>/sortedset-members`, except in cluster mode) and starts GC logging.
- **`Databases/DatabaseManagerBase.cs`**: after a successful checkpoint, calls `SortedSetSideStore.OnCheckpointCompleted()`; after recovery, calls
  `OnRecoveryCompleted()`; when a database other than database 0 takes a checkpoint, calls `DisableWrites()`.

### Configuration (`libs/host/`)

- **`Configuration/Options.cs`, `defaults.conf`**: new option `--use-fold-over-checkpoints` (uses fold-over instead of snapshot checkpoints;
  requires the storage tier), used early on to compare the stalls of fold-over and snapshot.

### Tests (`test/standalone/Garnet.test.collections/`)

- **`SortedSetSideStoreTests.cs`** (new file, 7 tests): writing and reading chain files, and various corruption cases.
- **`SortedSetMemberStoreDeltaTests.cs`** (new file, 4 tests): the delta read from the change list is correct member by member; an unread view does not leak after it is closed.

## 10. Main files

- Tsavorite: `libs/storage/Tsavorite/cs/src/core/Allocator/HeapObjectBase.cs`, `SerializationPhase.cs`, `CheckpointSnapshotViews.cs`,
  `ObjectAllocatorImpl.cs`, `Index/Checkpointing/SnapshotCheckpointSMTask.cs`
- Garnet: `libs/server/Objects/SortedSet/SortedSetMemberStore.cs`, `SortedSetObject.cs`, `SortedSetSideStore.cs`, `SortedSetDeltaTrace.cs`,
  `GcTrace.cs`; `libs/server/StoreWrapper.cs`, `libs/server/Databases/DatabaseManagerBase.cs`
- Design: `research/checkpoint_cou/INTEGRATION_DESIGN.md` (views), `research/checkpoint_cou/delta/DESIGN.md` (delta)
- Experiment scripts: `research/checkpoint_cou/throughput/`, `research/checkpoint_cou/delta/paper_eval.py`, `delta_correctness.py`, `recovery_time.py`
