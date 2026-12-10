English version of [INTEGRATION_DESIGN.md](INTEGRATION_DESIGN.md). The Chinese original is authoritative if they differ.

# Design for integrating member-level copy-on-write into Garnet (phase 2)

2026-11-06, based on the `ckpt-cou` branch. This document is design only; no Garnet code was changed.
"Verified" means confirmed in the current code; "to verify" means an assumption that must be confirmed before implementation.
For the protocol itself, see `member_protocol/` (prototype, correctness tests, and cygnus measurements).

## 0. Goal and scope of the first version

Goal: when a large SortedSet is modified during a checkpoint, the request thread no longer serializes the whole object. The extra foreground cost depends only on the modified members.

Scope of the first version:

- Only SortedSet changes (including GEO, which reuses the SortedSet dictionary); other object types are unchanged;
- Only sets whose member count exceeds a threshold use the new structure; small sets take the original path entirely;
- Sets with member TTLs do not create a view and take the original path; if a TTL operation occurs after a view is created, it takes the "materialization fallback" (§7);
- Controlled by a switch, off by default; when off, behavior is byte-for-byte identical to today.

## 1. Core argument: view creation point = the point where the whole object is serialized today

Current code (verified): after IN_PROGRESS, modifying an in-memory record of version v makes `InternalRMW.CheckCPRConsistencyRMW` force a new v+1 record.
After the CAS of the new record succeeds and before `PostCopyUpdater`, `HeapObjectBase.CacheSerializedObjectData`, while holding that key's record lock (tag-chain XLock),
serializes the whole v object. After that, modifications to the v+1 object (a shallow copy that shares its internal collections with v) no longer affect the saved bytes.

Proposal: at the **same call site, under the same lock**, do not serialize. Instead, create a snapshot view in O(1) (record the boundary sequence number and the member count). After that:

- Every modification of the shared collection goes through the member store (§2). While the view is active, the member's old value is recorded first;
- At flush time, the content as of the boundary is read from the view.

Therefore, as long as the following invariant holds, what the proposal saves is exactly the same as today's whole-object serialization:

> **Invariant I: while a view is active, every modification of the shared member collection goes through the member store's Set/Remove; no write bypasses it.**

The list of modification points in §2 exists to satisfy I. Missing any one of them produces a wrong snapshot.

## 2. Member store (Garnet server side)

### 2.1 Structure

`SortedSetObject` currently has four shared structures (verified, `SortedSetObject.cs:144–160`, `Clone` at `:222–229`):

| Field | Purpose | Written into the snapshot? |
| --- | --- | --- |
| `sortedSetDict`: member → score | Lookup | Yes (`DoSerialize` iterates only over it) |
| `sortedSet`: (score, member) sorted tree | Rank and range queries | No |
| `expirationTimes`: member → expiration time | Member TTL | Yes |
| `expirationQueue` | TTL cleanup hints | No |

Change: when the member count exceeds the threshold, replace `sortedSetDict` with the **member store `MemberStore`** (the Garnet version of the prototype `ArrayOwner`: segmented array + member → slot dictionary + view + gate).
The sorted tree and the TTL structures are unchanged. `Clone()` shares the `MemberStore` reference, just as it shares the dictionary today.

`MemberStore` exposes: `TryGetScore`, `Set` (add or change score), `Remove`, `Count`, read-only enumeration, and the view operations `OpenView`, `ReadInto`, `Done`, `Close`, `Materialize` (§7).

### 2.2 Write points that must change (verified; 14 member-dictionary writes + 5 TTL writes in total)

| File:line | Method | Change to |
| --- | --- | --- |
| `SortedSetObject.cs:204` | Deserialization constructor | Build directly into `MemberStore` (on recovery, choose the structure by threshold) |
| `SortedSetObject.cs:319` | `Add` (used when building new objects, e.g. ZUNIONSTORE) | `store.Set` |
| `SortedSetObject.cs:695` | `DeleteExpiredItemsWorker` | `store.Remove` |
| `SortedSetObject.cs:720` | `SetExpiration` (delete if already expired) | `store.Remove` |
| `SortedSetObjectImpl.cs:148`, `:191` | `SortedSetAdd` (ZADD) | `store.Set` |
| `SortedSetObjectImpl.cs:230` | `SortedSetRemove` (ZREM) | `store.Remove` |
| `SortedSetObjectImpl.cs:360`, `:366` | `SortedSetIncrement` (ZINCRBY) | `store.Set` |
| `SortedSetObjectImpl.cs:638` | `SortedSetRemoveRangeByRank` | `store.Remove` one by one |
| `SortedSetObjectImpl.cs:811` | `PopMinOrMax` | `store.Remove` |
| `SortedSetObjectImpl.cs:866` | `SortedSetPopMinOrMaxCount` | `store.Remove` |
| `SortedSetObjectImpl.cs:1053` | `GetElementsInRangeByLex` (with removal) | `store.Remove` one by one |
| `SortedSetObjectImpl.cs:1133` | `GetElementsInRangeByScore` (with removal) | `store.Remove` one by one |
| `SortedSetGeoObjectImpl.cs:61`, `:71` | `GeoAdd` | `store.Set` |
| `SortedSetObject.cs:211`, `:737`, `:749`, `:777`, `InitializeExpirationStructures` | TTL writes | If a view is active, do the materialization fallback first (§7) |

Range deletes and POP become one-by-one `Remove` calls. The old value of each deleted member is recorded only once, and the cost is proportional to the number of deletions (as it already is).
Expired-member cleanup is only called on write paths (verified: all 8 call sites of `DeleteExpiredItems` are in write commands). This matches the convention stated in the `DoSerialize` comment, "serialization does not modify the object".

### 2.3 The public `Dictionary` property (verified, `SortedSetObject.cs:237`)

External read-only use: union/intersection in `SortedSetOps.cs` use it (`:1221`, `:1256`, `:1538`, `:1543`).
However, for a single-key `ZINTER`, `:1538` **returns a reference to the live dictionary directly** to the caller.
After switching to `MemberStore`, this property returns a copy instead (these commands are O(N) reads anyway). No writable reference to the `MemberStore` is exposed externally.

### 2.4 Read path and gate

- Write path: every `Set`/`Remove` takes the `MemberStore` gate. Foreground writes are already mutually excluded by the record lock; the gate is only used for mutual exclusion with the background scan thread.
  In the prototype, steady-state p99 increased by about 0.4–0.8 µs.
- Read path (ZSCORE, ZRANGE, etc.): the scan thread only changes linked-list pointers, deleted slots, and the `HasOld` flag. It changes neither the dictionary nor the scores of live members,
  so the read path **may** not need the gate. **To verify**: confirm item by item against the `ArrayOwner` implementation; if it cannot be confirmed, the read path also takes the gate.
- Writer priority, startup warm-up (`WarmUpScanPath`), and batch buffer reuse all follow the prototype.

## 3. Serialization state machine (Tsavorite side, `HeapObjectBase`)

Existing states: `REST`, `SERIALIZING`, `PRESERIALIZED` (research prototype), `SERIALIZED`. New:

- `VIEW_OPEN`: the object (the wrapper of version v) has an active view; v data can be read from the view;
- `VIEW_DRAINED`: the flush has written out the v data from the view and closed the view.

There is also a flag `superseded`: this v wrapper has been replaced by a CopyUpdate (a new version exists).

| Who | State seen | Action |
| --- | --- | --- |
| First CopyUpdate (`CacheSerializedObjectData`, during a checkpoint) | `REST` and the object supports views | CAS `REST→SERIALIZING`, `OpenView()`, set `VIEW_OPEN`, `superseded=true`, **no serialization** |
| First CopyUpdate | `REST` but views not supported (small set, has TTL) | Current behavior: serialize the whole object |
| First CopyUpdate | `VIEW_OPEN` / `VIEW_DRAINED` | Only set `superseded=true` (v data already has a view or has already been written out) |
| First CopyUpdate | `SERIALIZING` | Wait (at this point it can only be the flush doing the O(1) view creation, or a whole-object serialization of a small set) |
| Flush (`Serialize`) | `REST` and views supported | CAS `REST→SERIALIZING`, `OpenView()`, set `VIEW_OPEN`, then read the view in batches and write out |
| Flush | `VIEW_OPEN` | Read the view in batches and write out |
| Flush finished writing | — | `Close()`, set `VIEW_DRAINED` |
| Flush | `SERIALIZED` (materialization fallback, or bytes of a small set) | Write out the cached bytes (existing logic) |

Key points:

- Whether the CopyUpdate or the flush arrives first, only the O(1) view creation is done. **A request no longer waits for flush serialization** (the 181–230 ms waits measured on cygnus).
- The flush reads in batches: each batch holds the gate for at most 128 members. Encoding and writing happen outside the gate, so writer threads can interleave.
- The view belongs to the v wrapper. `MemberStore` is shared; at most one view is active at a time.
- The output format is unchanged: the v wrapper's own `WriteType` + `base.DoSerialize` (object-level metadata), followed by the boundary member count and the members one by one. Recovery code does not need to change.

**To verify**: whether writing out in batches inside `Serialize` is safe on the flush path of the object log (including the chunked writes of PR #2081), and whether `Serialize` can be called from other contexts (cluster migration `MigrationChunkWriterAccumulator`, replication) on a v wrapper in `VIEW_OPEN`.

## 4. Checkpoint lifecycle

- **Registration**: every `OpenView` registers the object in the list of the current checkpoint (same as the registration in the prototype `CheckpointPreSerializer`; the same lock guarantees "no registration after reset begins").
- **Normal completion**: before `SnapshotCheckpointSMTask` enters `PERSISTENCE_CALLBACK` (the same place as today's `StopPreSerializer`; at this point sessions are still in WAIT_FLUSH and do not modify v records in place):
  - Views that are `VIEW_OPEN` but were not fully read by a flush (for example, the record is below `FlushedUntilAddress` and not in the range of this snapshot flush): `Close()` releases the retained nodes and old values and produces no data;
  - v wrappers with `superseded=true` → `SERIALIZED` (no data; consistent with today's semantics of "write empty after being superseded");
  - Objects with `superseded=false` (only the flush created a view; never modified) → `REST`; they are still live objects.
- **Abort** (`OnAbort`) and flush failure: close all registered views as above; the state recovery rules are the same. Another checkpoint can be taken afterwards.
- **Next checkpoint**: all views must be closed before it starts (`MemberStore` allows only one active view). This is guaranteed by the closing step above.

## 5. Version boundary and transactions

- The boundary is the same as today: at the first CopyUpdate, at the moment the record lock is held (§1).
- Version-v transactions (MULTI, Lua) hold their key locks until commit. A v+1 thread's CopyUpdate on the same key must wait for the lock, so the boundary is after the transaction commits.
  The state machine waits for v transactions to drain before leaving IN_PROGRESS (`StateMachineDriver.TrackLastVersion`). **To verify**: this argument relies on the same premise as the existing whole-object serialization; it needs to be confirmed with transaction tests.
- A v thread in the PREPARE phase that encounters a v+1 record retries with `CPR_SHIFT_DETECTED` (verified), so it does not modify the shared collection after v+1 exists.

## 6. Size threshold and structure conversion

- Threshold T (initial value about 10,000 members, to be determined during evaluation).
- When an object's member count crosses T during a write, the dictionary is converted to a `MemberStore` **within that write**: cost O(T), independent of how large the object eventually grows.
- Convert only when no view is active. If the conversion happens during a checkpoint: the v wrapper has already been saved by whole-object serialization (the small-set path); the conversion only replaces the field of the v+1 wrapper, and the v wrapper keeps the old dictionary, which is no longer modified, so this is safe. **To verify**: the field is currently `readonly`; it must be made replaceable, and we must confirm there are no other aliases.
- When the member count falls back below T, do not convert back (to avoid converting back and forth).
- On recovery (deserialization constructor), choose the structure directly by member count.

## 7. Materialization fallback

When an unsupported operation occurs while a view is active (first version: any member TTL write), perform the "materialization fallback":

1. Under the record lock of the current write, read the entire boundary content from the view and produce the serialized bytes (O(N); this request will stall; counted);
2. Hand the bytes to the v wrapper (`SERIALIZED`) and close the view;
3. Then execute the operation with the existing logic.

Note: once the view has recorded old values, the current collection already contains modifications of the new version. The whole object **cannot** be serialized directly from the shared collection; it must be read through the view.
Materialization is the protocol's general fallback; other unsupported cases will also use it later. Fallbacks are counted separately and not mixed into the data of the new path.

## 8. Memory accounting and limits

- Steady state: about 42 B more per member than the dictionary (prototype, segmented array); included in the object's `HeapMemorySize` and in log size accounting (`logSizeTracker`).
- During a checkpoint: retained nodes of deleted members; old scores are stored inside the nodes, with no extra allocation.
- The first version sets no hard limit. In the prototype, "reject when over quota" throws an exception after the CAS, so it cannot be copied into Garnet as is. **To decide**: whether to set a limit, and when it is exceeded, whether to do the materialization fallback or refuse to create a view before the CopyUpdate.

## 9. Paths that are unaffected and paths to verify

| Path | Assessment |
| --- | --- |
| AOF and replay | Unaffected (records commands; does not involve object internals) |
| Recovery (reading a checkpoint) | Format unchanged; only the deserialization chooses the structure by threshold |
| Upsert / DEL overwriting a whole key | Creates a new record and a new object; does not modify the shared collection; **to verify** |
| Serialization during page eviction | Only happens in the read-only region, where objects are no longer modified in place; **to verify** |
| Compaction | Runs before the checkpoint (`TakeCheckpointAsync`); **to verify** whether it can overlap with a view |
| Object serialization for cluster migration and replication | May call `Serialize` on a v wrapper in `VIEW_OPEN` or on a v+1 wrapper; **to verify**; if necessary, let them read live data through the gate |
| Other object types (Hash, List, Set) | Unchanged |

## 10. Test plan

1. Switch off: Tsavorite recovery tests and all existing Garnet tests pass; behavior unchanged;
2. Switch on:
   - Mix ZADD, ZINCRBY, ZREM, range deletes, POP, GEOADD during checkpoints, recover after `kill -9`, and compare set by set (extend `correctness_check.py`);
   - Both orders: flush first and CopyUpdate first;
   - Materialization fallback: run member TTL commands while a view is active;
   - Transactions: checkpoints spanning MULTI/EXEC and Lua;
   - 3 or more consecutive checkpoints; checkpoint again after a mid-way failure and after an abort;
   - Threshold-crossing conversion before and after a checkpoint;
3. Use traces to show that the number of whole-object serializations on request threads is 0 on supported paths, with materialization fallbacks counted separately.

## 11. Implementation order

1. `MemberStore` (ported from `ArrayOwner`, adding read-only enumeration and `Materialize`), with unit tests;
2. SortedSet integration: threshold conversion, the 14 write points, the `Dictionary` property, splitting `DoSerialize` (object header + members);
3. `HeapObjectBase`: new states, `superseded`, view creation by CopyUpdate and by flush, batched write-out during flush;
4. `SnapshotCheckpointSMTask`: registration, closing and state recovery at completion and abort;
5. Correctness tests (§10), then performance evaluation on the server.

## 11a. Implementation status (2026-11-10)

Steps 1–4 are implemented (switch `GARNET_SORTEDSET_MEMBER_CHECKPOINT=1`, off by default). Differences from the design above:

- **States**: in practice, three states replace `VIEW_OPEN`/`VIEW_DRAINED` + the `superseded` flag. "Whether superseded" is merged into the state and decided by a single CAS,
  which avoids a race between the flush reading the flag at its end and a CopyUpdate setting the flag:
  - `VIEW_OPEN`: a view created by a CopyUpdate that no flush is reading yet (the object has been superseded);
  - `VIEW_FLUSHING`: the flush created a view on a live object and is reading it; a CopyUpdate at this point CASes to the next state and **continues directly without waiting**;
  - `VIEW_FLUSHING_SUPERSEDED`: the flush is reading the view of an object that has been superseded.
- **The same record may be flushed twice in one checkpoint** (main log and snapshot file). Therefore a flush that reads a view first reads the data into bytes.
  If the object has been superseded, the bytes are kept as `SERIALIZED` for reuse by later flushes and released together at the end of the checkpoint; if the object has not been superseded, it returns to `REST`.
- **Registration**: `CheckpointSnapshotViews`; starts at PREPARE and ends before entering PERSISTENCE_CALLBACK (and in `OnAbort`).
  When checkpoints of multiple databases overlap in time, they share one list, which is closed by the last one to finish (this only uses more memory and does not affect correctness).
  FoldOver checkpoints do not register, so they create no views and take the original path.
- **Member TTL does not need the materialization fallback**: objects with TTL structures do not create views. For an object without TTL structures that has been superseded,
  adding a TTL to the clone allocates the clone's own structures and does not affect the v wrapper. So §7 is not implemented in the first version.
- The non-checkpoint path (CopyUpdate where `IsInNewVersion` is false) keeps the original behavior and still waits for an in-progress serialization, because it releases the source object.
- Not yet implemented: the size threshold and structure conversion (§6), memory accounting (§8), verification of the cluster migration path (§9).

Validation (local Mac):

- `correctness_check.py` adds scenario C: during checkpoints one client writes continuously (ZADD, score changes, ZINCRBY, ZREM, ZPOPMIN),
  `kill -9` after 3 consecutive checkpoints, recover without AOF; check that every set equals exactly some prefix of its own operations, and that all prefixes come from the same global prefix.
  PASS with the switch off and on; scenarios A and B PASS in both modes.
- Trace of scenario C (switch on): whole-object serializations on request threads: 0; view creations: 58, average 2.5 µs, max 97 µs;
  CopyUpdate did not wait when the flush came first: 2 times; flush reads of views: 60, average 12.3 ms, 3.7 MB per set.
- Existing tests: 351 SortedSet tests (both modes), 246 Tsavorite recovery tests, 8 Tsavorite object-related tests, all pass.
  100 Garnet checkpoint-related tests: in each mode, 1 timer-related test failed when the whole group was run (not the same test in both modes);
  both pass when rerun individually (with the switch on, `ScheduledCheckpointRecoversStringAndObjectUpdates` passed 10 times in a row). We judge these to be sporadic failures under load.

## 12. Open decisions

1. The initial value of threshold T, and whether it can be changed by configuration;
2. Whether the read path takes the gate (§2.4), depending on the verification result;
3. The memory limit policy (§8);
4. Whether the first version supports member TTL directly (also recording the old expiration time in the node), or uses the materialization fallback first;
5. Whether the cluster migration and replication paths (§9) must be covered in the first version, or cluster mode is first unsupported when the switch is on.
