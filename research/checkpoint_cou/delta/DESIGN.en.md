English version of [DESIGN.md](DESIGN.md). The Chinese original is authoritative if they differ.

# Member-level delta checkpoints: design (Option B)

Branch `ckpt-delta`. Step 1 (delta size estimation) is in `results_local/RESULTS.md`. This document is the design of step 2 (actually writing deltas, and recovery). Implementation status is at the end.

## Goal

A large SortedSet is no longer written out in full in every snapshot checkpoint. The snapshot file holds only a **stub** (set id + sequence number). Garnet writes the member data to a
**side store**: for each set, a chain of "full version + deltas". Recovery reads the chain back. Snapshot views (which do not block requests) stay unchanged; deltas are layered on top of them.

## Constraints found by investigation (facts from the code)

1. The same record can be written twice during a checkpoint: into the snapshot file, and possibly into the main log (when the read-only region advances). A superseded old record keeps the bytes
   read the first time, for use by the second write (the kept branch of `FlushFromView`).
2. **Objects in the main log are deserialized at recovery**, including superseded, unreachable old records (`DeserializeObjectsOnPage` walks all valid records).
   So **a stub must never appear in the main log**. Otherwise recovery fails after the delta files have been cleaned up.
3. The flush code can tell the write target apart: in `ObjectAllocatorImpl.WriteAsync`, `asyncResult.flushRequestState == FlushRequestState.Snapshot`.
4. At recovery, pages of the snapshot region copy object bytes verbatim into the main log (`isSnapshotRecoveryCopy`) only when they are **evicted during recovery because of the memory budget**.
   This does not happen when no heap memory limit is set (no `logSizeTracker`).
5. Garnet fixes `removeOutdated: true` and `logTokenCount = 1`: only the latest log checkpoint is kept; recovery deletes all other log checkpoints.

## Design

### 1. Write-target flag (Tsavorite, small change)

- `WriteAsync` sets a thread-local flag `HeapObjectBase.InSnapshotFlush` around the call to `WriteRecordObjects` in a Snapshot flush.
- From this flag, `WriteSnapshotView(writer)` knows whether this write goes to the snapshot file. A stub may be written only when writing the snapshot file; writes to the main log always use the full format (as today).
- Kept bytes carry a "snapshot only" flag. When a superseded object later meets such bytes in a main-log flush, it **writes an empty object** (null). This matches the existing behavior where a superseded object writes null after the checkpoint
  ends; the superseded record is unreachable, and recovery from this checkpoint uses the copy in the snapshot file.

### 2. Side store (Garnet, new file `SortedSetSideStore`)

- Directory: `<checkpointdir>/sortedset-members/<uid>/<seq>.full|.delta`. `uid` is a random 64-bit id generated when the member store is created (a set re-created after DEL is a new object
  with a new uid). `seq` is this set's write sequence number.
- File contents: magic number, uid, seq, type, baseSeq (deltas only), member rows (key length, key, score), deleted keys, trailing checksum.
- **The write completes synchronously on the flush thread and is fsynced before the stub is written into the snapshot.** The checkpoint does not commit before the snapshot flush completes, so "stub committed ⇒ the files it
  references are on disk" holds automatically.
- Chain rule: write a full version if any of the following holds: there is no base; the chain already has 4 deltas; the estimated delta exceeds 25% of the full size; the set is below a threshold (e.g. 10,000 members;
  small sets are still written inline into the snapshot as before and produce no file).
- The delta size is decided **before** reading the view (after the view has been read, it is too late to switch to a full version): the member store records, per epoch, "the number of members changed for the first time in this round" (step 1 already has
  epochs; only a counter needs to be added). This number is exact when the base is the previous round.

### 3. When the base advances

- After a delta file is fsynced, this set's base advances to this seq. The validity of the base depends only on **whether the side-store file is on disk**, not on whether the checkpoint
  succeeds: even if this checkpoint is aborted, the file remains, and the next delta can reference it without problem (the cleanup rule ensures it is not deleted; see below).
- After recovery, the newly created member store has no base, and the first checkpoint writes a full version (this can later be optimized to continue the chain used at recovery).

### 4. Recovery

- When `SortedSetObject(BinaryReader)` reads a stub marker (negative member count), it reads the chain from the side store by uid and seq: start from the full version and apply the deltas in order
  (overwrite the score by key, remove deleted keys), checking each file's uid, seq, baseSeq and checksum.
- Missing file or failed check: throw an exception and fail recovery, rather than silently recovering wrong data.
- During recovery, record the "referenced chains"; after recovery completes, clean up the other files.

### 5. Cleanup

- On each checkpoint's snapshot flush, record which chains the stubs written in this checkpoint reference (uid → chain start seq).
- After the checkpoint **completes** (metadata on disk, Garnet's checkpoint wait returns): delete all files and directories not on this list.
  Since only the latest checkpoint is kept, this is enough. Files written by an in-progress checkpoint have larger sequence numbers; cleanup keeps files newer than the list.
- A set not on the list has either been deleted, or its record is in the main log region (where the main log holds the full data); either way it no longer needs the side store.

### 6. Not supported yet (fall back to the current full write)

- Sets with member TTLs (they have no view in the first place).
- Cluster mode (replica sync copies checkpoint files and cannot get the side store): no stubs are written when cluster mode is on.
- Multiple databases: only DB 0 is supported at first.
- Snapshot pages evicted at recovery because of the memory budget (constraint 4): the stub would be copied into the main log. For now this is stated as a precondition (no heap memory limit). If a stub is read at runtime outside recovery,
  it throws the same exception as "missing file", so it never fails silently.

## Switches

In addition to `GARNET_SORTEDSET_MEMBER_CHECKPOINT=1` (views), add `GARNET_SORTEDSET_DELTA=1` to turn on stubs and the side store. With both off, it is the original Garnet.

## Test list

| # | Scenario | Check |
| --- | --- | --- |
| 1 | Unit: chain write and read — full + several deltas (score changes, additions, deletions, delete then re-add); read-back matches in-memory state | Equal member by member |
| 2 | Unit: chain length limit, rewrite as full version above 25%, small sets produce no file | File types and counts |
| 3 | Unit: missing file, truncation, checksum error, uid/baseSeq mismatch | Throws exception |
| 4 | End-to-end (extension of scenario C): 6+ consecutive checkpoints build a chain and cross the limit, with continuous writes, kill -9, recovery without AOF | Each set equals some prefix state; global prefix consistency |
| 5 | End-to-end: DEL and re-create a set between two checkpoints | Recovers the re-created content; old uid files are cleaned up |
| 6 | End-to-end: kill -9 after a checkpoint has written its delta (the next checkpoint not yet complete) | Correct recovery from the last completed checkpoint; extra files cleaned up after recovery |
| 7 | End-to-end: after recovery, write again, checkpoint again, recover again (first write after recovery is a full version) | Correct content |
| 8 | End-to-end: checkpoint + AOF replay with AOF on | Exactly identical to before the crash |
| 9 | Cleanup: after many checkpoints, the side-store directory holds only the chains referenced by the latest checkpoint | File list |
| 10 | Regression: all SortedSet tests pass in member mode and delta mode; with all switches off, all relevant Garnet tests pass | Test results |

## Experiments (after implementation passes the tests)

- Local: under change ratios of 0.1%–50% and a Zipf workload, bytes written per checkpoint, checkpoint duration, recovery time (as a function of chain length), side-store usage.
- cygnus (plan given first, as usual): add the delta configuration to the throughput experiments; compare checkpoint duration and throughput during checkpoints.

## Implementation status (2026-11-27)

Implemented. Switch `GARNET_SORTEDSET_DELTA=1` (requires `GARNET_SORTEDSET_MEMBER_CHECKPOINT=1` to be on as well), threshold `GARNET_SORTEDSET_DELTA_MIN` (default 10000).

| Location | Content |
| --- | --- |
| `Tsavorite/.../ObjectAllocatorImpl.cs` | Sets `HeapObjectBase.InSnapshotFlush` while serializing objects in a Snapshot flush |
| `Tsavorite/.../HeapObjectBase.cs` | `WriteSnapshotView` returns "valid for the snapshot only"; such kept bytes write null in other flushes |
| `server/Objects/SortedSet/SortedSetSideStore.cs` (new) | Chain file format, write and fsync, read back along the chain with checks, cleanup |
| `server/Objects/SortedSet/SortedSetMemberStore.cs` | Store uid, chain state (BaseSeq / ChainStart / ChainDeltas), per-round count of changed members, deleted keys (bounded; on overflow the base is dropped) |
| `server/Objects/SortedSet/SortedSetObject.cs` | Snapshot write: large sets write a chain file + stub, others inline; the constructor reads back from the side store when it reads a stub |
| `server/StoreWrapper.cs`, `Databases/DatabaseManagerBase.cs` | Configure the directory; clean up after checkpoint completion and after recovery; stop writing stubs when another database takes a checkpoint |

Differences from the design:

- Multiple databases: Garnet allows multiple databases by default, so the rule is not "do not write stubs if there are multiple databases" but "stop writing stubs once a database other than 0 takes a checkpoint".
- When a small set is written into the snapshot (inline), the chain state is reset, and the next chain file must be a full version.

Tests:

- Unit (`test/standalone/Garnet.test.collections/SortedSetSideStoreTests.cs`, 7 tests): chain write and read, delete then re-add, missing file / corruption / truncation / file of another uid all throw, uncommitted files are deleted, cleanup rules.
- End-to-end (`delta_correctness.py`): chain (7 checkpoints, writes never stop, kill -9, prefix consistency; the chain is cut by a full file after 4 deltas; after cleanup each set has only its current chain),
  restart (re-create after DEL, first write after recovery is full, then deltas, then recover again), crash (kill -9 during a checkpoint, 8 times in total; the recovered result is always the previous checkpoint or the in-progress one),
  aof (checkpoint + AOF replay). All pass.
- Regression: in member + delta mode with threshold 1 (all SortedSets go through the side store), all 358 SortedSet tests in `Garnet.test.collections` pass.
- Regression: all 853 tests in `Garnet.test.collections` pass in both modes, delta on (threshold 1) and all off. `Garnet.test` (excluding `MultiTcpSocketTest`) gives, in both modes,
  1533 passed and the same 4 failures (`PinnedBasePortThatIsOccupiedFails`, `ListenerIsDetectedOnEveryBoundAddressKind` ×3, related to local port-occupancy detection, unrelated to the switches).
  `MultiTcpSocketTest` fails to connect to an IPv6 link-local address on this machine and does not shut down the server after failing, so later tests cannot bind the port; it is therefore excluded separately.

## Fixes (2026-11-29, external review)

- Chain file numbers are now monotonically increasing per member store (`AllocateSeq`) and are not reused after the base version is dropped; files are created with `FileMode.CreateNew`. Regression tests
  `DroppedBaseDoesNotOverwriteTheLastCompletedChain` (last completed chain → inline reset → new chain half written and uncommitted → recover the previous one, checked member by member) and
  `ExistingChainFileIsNeverOverwritten`; both fail under the old behavior.
- Opening a view no longer copies the deleted keys (O(1)); when writing a chain file, `ReadDeletedKeys` reads them by position and round; while a view is open, `DropBase` defers clearing the list.
- Known limitation: the side store is in-process static state; multiple instances in the same process interfere with each other.
- When writing a chain file, the base version number, chain start and delta count are read under the same lock together with "base version still valid" (`TryGetBase`). This prevents a foreground
  `DropBase` from changing them between the check and the read, which would write a delta with base version number 0. Unit test `BaseDroppedAfterViewOpensIsSeenAsNotIntact`.
