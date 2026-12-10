English version of [MEMBER_CHECKPOINT_DESIGN.md](MEMBER_CHECKPOINT_DESIGN.md). The Chinese original is authoritative if they differ.

# SortedSet member old-value checkpoint: code review and obstacle analysis

Date: 2026-10-30. Status: **design review stage; the runtime optimization is not implemented or enabled**.

A standalone auxiliary protocol validation was added later; see [`member_protocol/README.md`](member_protocol/README.md).
This document keeps the findings of the investigation done before integrating into Garnet; "not implemented" below refers to the Garnet runtime path.
The standalone prototype uses the scheme "delete then reinsert obtains a new sequence number", and does not require keeping the old node identity.

Baseline: `350fa9910d541f7d9f7cbb364be4f10c1eff4dbb`. At the start, `git status --short` was empty.
No fetch, branch switch, main upgrade, server connection, or push was done. No AGENTS.md was found in the repository or its ancestor directories.
This document is not a performance report of a finished prototype; existing experiment CSVs are not used as evidence for the new method.

## 1. Verified real paths

All relative paths are relative to the repository root.

| Location | Current behavior | Constraint on an alternative path |
| --- | --- | --- |
| `libs/server/Objects/SortedSet/SortedSetObject.cs`, constructor, Clone | Copies the wrapper object; shares `sortedSet`, `sortedSetDict`, the expiration dictionary and queue | The old wrapper object can no longer iterate the live collection directly |
| Same file, DoSerialize | Outputs base-class metadata, an Int32 member count, and per entry length/bytes/Double; with TTL, adds a flag and an Int64 | The format allows unordered members, but the count must be exact and the metadata must come from the old wrapper object |
| Same file, Dictionary property | Without TTL, returns the mutable internal dictionary directly | Adding hooks only to ZADD/ZREM cannot prove that all writes are protected |
| `SortedSetObjectImpl.cs` | ZADD, ZREM, ZINCRBY, as well as POP, range deletes, etc. modify the dictionary and tree directly | Every write must be covered by the same protocol or rejected before modification |
| `SortedSetObject.cs`, DeleteExpiredItems, etc. | Member expiration also deletes dictionary entries directly | "No member TTL" must be an enforced restriction |
| `Objects/SortedSetGeo/SortedSetGeoObjectImpl.cs` | GEOADD modifies the same dictionary directly | GEO cannot be left out as an unrelated type |
| `Storage/Session/ObjectStore/SortedSetOps.cs` | Aggregation/difference etc. read the public Dictionary; some paths reuse it | The lifetime and later mutation of each alias must be audited one by one |
| `libs/storage/Tsavorite/cs/src/core/Index/Tsavorite/Implementation/InternalRMW.cs`, CreateNewRecordRMW | After the CAS of the new record succeeds, calls CacheSerializedObjectData, then PostCopyUpdater | Deciding to skip the capture in PCU is already too late; throwing an exception after the CAS is also not a validated way to reject |
| `libs/server/Storage/Functions/ObjectStore/RMWMethods.cs`, PCU | Operates on the clone already created by Tsavorite; does not Clone again | Version binding and the boundary view must be safely published before this point |
| `libs/storage/Tsavorite/cs/src/core/Allocator/HeapObjectBase.cs` | REST→SERIALIZING→SERIALIZED capture; PRESERIALIZED can be taken over by CopyUpdate | REST cannot be used to mean "modification allowed but the old wrapper can still be scanned" |
| Same file, ClearSerializedObjectData | Releases the cache of superseded objects but keeps the terminal state; only a PRESERIALIZED object that is still live returns to REST | After old values are deleted, a superseded wrapper must not read the shared live dictionary again |

### Synchronization and versions

Foreground CopyUpdate/PCU run within the store's write lock; the code explicitly notes that the tag-chain XLock is held.
Background object serialization relies on a SERIALIZING CAS on the wrapper object and a handshake with the foreground capture, not on jointly holding
`lock(sortedSetDict)`. The serialization states of wrappers of different versions are independent, but the collections are shared.
Epochs guarantee the access lifetime of the log/mappings; they do not turn a Dictionary enumeration into a consistent snapshot.

During IN_PROGRESS, `InternalRMW` forces creation of a new-version record for an old-version in-memory record.
So the protection boundary is the actual v→v+1 record/session protocol, not the moment the BGSAVE request arrives.
While old v sessions are still draining, all visible members cannot be treated early as the final v state.

`SnapshotCheckpointSMTask.StartPreSerializer` starts pre-serialization in
WAIT_INDEX_CHECKPOINT/WAIT_FLUSH after leaving IN_PROGRESS; it cannot replace the capture at the first CopyUpdate, which happens earlier.
On the success path, StopAndReset happens before PERSISTENCE_CALLBACK; then the server's
`DatabaseManagerBase.InitiateCheckpointAsync` clears the cached bytes.
On an exception, `StateMachineDriver.RunStateMachine` first calls FastForwardStateMachineToRest,
then calls each task.OnAbort; the Snapshot task calls StopPreSerializer.
Therefore the new protocol needs its own close/reader lifecycle handshake and cannot assume the foreground is still frozen at OnAbort.
Cancellation of the wait in `CompleteAsync(token)` must also be distinguished from cancellation of the actual state machine RunAsync;
"the waiter has been cancelled" cannot be used as grounds for releasing the snapshot state immediately.

### Independent baselines

Keep the semantics of the existing environment variables: `TSAVORITE_PRESERIALIZE_THREADS`,
`TSAVORITE_PRESERIALIZE_MIN_BYTES`, `TSAVORITE_FLUSH_CAPTURE`,
`TSAVORITE_SERIALIZE_POOLED`. Shared results and pooled serialization are not the same optimization.
Baseline reproductions must set all variables explicitly, to avoid contamination inherited from the launch environment.
The proposed new switch is `GARNET_SORTEDSET_MEMBER_CHECKPOINT=1`, but **this switch was not implemented in this round**.

## 2. Simplified schemes that cannot be implemented directly, with counterexamples

1. Only write an old-score dictionary for updates: a is present at the boundary, a is deleted before the scan, and the current dictionary no longer contains a.
   Unless deleted members are discovered separately, an entry is missed. Writing the header from the live Count also gives a wrong count.
2. Batched ordinary Dictionary enumeration: inserts/resizes invalidate the enumerator; rescanning from the start can degrade to
   number of batches times number of members. Weakly consistent enumeration of a concurrent dictionary also cannot prove the boundary set.
3. Deleting and reinserting an already scanned member: if the reinsert creates a new scannable identity, then without a fixed boundary upper bound and identity rules,
   the same member may be output twice; excluding by live existence may instead miss old members.
4. Build a full node index only at the first modification: this needs O(N) initialization of the protected region, which violates the boundary of this experiment.
5. After capturing a few members, an unsupported command goes directly to DoSerialize: at this point the live dictionary already contains new-version modifications,
   so serialization yields a mixed version. The original whole-object protection cannot be used directly as a mid-way fallback.
6. On failure, clear the old-score table and return to REST: the old wrapper still shares the collection with the new wrapper, so a later flush
   may serialize new values as old values, or the enumeration may fail under concurrent writes.

## 3. Candidate stable traversal protocol (not yet proven/implemented)

A feasible direction must maintain a stable auxiliary structure from object creation; it cannot be built at the first modification during a checkpoint.
We propose a shared owner that manages: member → stable node index, a segmented slot table, monotonic node sequence numbers, live count,
a short-held gate, the active generation, and a scan reference count. The original dictionary and tree still serve command queries.

- Build a node per member when an object is created/recovered; every normal insert, delete, and update maintains the index as well.
  This is new steady-state CPU, memory, and recovery cost and must be included in experiments. It cannot be ignored as free.
- When this old version is first superseded by a new version, within the same synchronization scope as the modification, bind the checkpoint token,
  CPR version, boundary count, node sequence-number upper bound, and old object metadata. The view is created in O(1), without copying the member list.
  If the background starts first, it creates an equivalent boundary view under the same gate and hands over atomically with the CopyUpdate.
- A node's existing member score can serve as the unmodified old state; the first modification of an unscanned node records the old score once.
  Nodes added after the boundary have birth sequence numbers above the upper bound, which explicitly marks them as absent at the boundary; they are not output.
  Deletion does not immediately reclaim nodes within the boundary; a reinsert after deletion must keep the member identity of that generation,
  keep the first old score, and must not overwrite it with the new score.
- The background reads a batch by a fixed slot-number range inside the gate. For each boundary node it selects the old value or the unchanged live value,
  puts a valid reference/ownership of the member bytes and the score into a bounded batch buffer, advances a monotonic cursor, and marks the entries consumed;
  encoding and output happen outside the gate. Member arrays must be private and immutable, or copied when written into the owner; they must not reference the input buffer.
- For a member read first by the scan, the consumed batch buffer carries the lifetime of the old value; for a member captured first by a modification, the scan consumes
  the old value. The two must hand over under the same gate; the gate must not be released before marking scanned.
- Growth only extends the segment directory and does not move published nodes; deletion leaves a slot protected by the generation.
  Each boundary slot is read only once; there must be no rescanning from the start of the dictionary. How to incrementally reclaim slots/reuse sequence numbers after the checkpoint ends
  still needs to be designed: appending tombstones without bound is not an acceptable final scheme.
- Output the old base-class metadata and the boundary count, and write exactly boundary-count members, keeping the current recovery format.
  If a count mismatch is found, the checkpoint should fail; partial results must not be committed.

### Structural gaps that must be filled

This is not an optimization that only replaces SortedSet.DoSerialize; it spans at least three layers:

1. **Storage interface**: IHeapObject.CacheSerializedObjectData currently has no ObjectInput, and cannot
   safely decide command support before the CAS. An explicit capability/version-view handshake is needed, covering the first CopyUpdate,
   later in-place updates, deletion, expiration, overwrite, re-creation, transactions, background eviction, and log scans.
2. **Shared owner**: all writes through collection aliases must go through the owner protocol; mutable aliases of the public Dictionary
   must be narrowed or verified; the old-wrapper view and the live wrapper must be separated. Adding a single lock does not constitute this proof.
3. **Close protocol and limits**: success, failure, and cancellation must stop new views, wait for or safely hold existing readers,
   and only then release the old state; this must also be safe when the global REST is published early. The behavior after reaching the memory budget must be
   decided before the modification; there must be no exception after the CAS and no discarding of protected old state.

We propose that the first version, before any member optimization takes effect, choose the original whole-object baseline for unsupported objects. Once a member view is active,
an unsupported modification can only be explicitly rejected before the modification and the CAS, or executed after the snapshot has been safely completed from the boundary view.
The latter may be O(N) in the foreground; it must be marked as a fallback and counted, and not mixed into the data of the single-member fast path.
The above pre-rejection interface is not yet implemented, so this round does not publish experiment code that can be enabled.
This does not mean stable traversal is infeasible in theory, but that the current code has no safe alternative path that can be reused directly.

## 4. Memory and test admission requirements

Steady-state memory: per-member node, index entry, empty segment slots, member byte copy; more than just old-score bytes.
Checkpoint memory: the first old-value record per generation, nodes retained after deletion, batch buffers, and the actual output buffers.
We propose reserving separate global/per-object budgets that explicitly include allocator slack and array capacity; before reaching the limit, reject
further affected modifications or safely finish/abort the checkpoint. The pool's maximum retained amount is not a hard limit on active allocations.
Cleanup must verify both that the accounting returns to zero and that bytes still referenced by the background are not returned early.

Deterministic tests must use the real RMW/CPR path and recovery reads, not only test the helper:

| Synchronization point/operation | The reference model should verify |
| --- | --- |
| Update before/after a batch read | The old score is recovered, exactly one copy |
| Delete, insert, reinsert after delete | The boundary identity is recovered; new members are excluded |
| Repeated updates of the same member | The first old value is kept, once |
| Insert triggers growth | The cursor keeps advancing; no duplicates/omissions |
| At least 3 rounds of checkpoints | Generations are not mixed up; old wrappers are not revived |
| Flush/encoding failure, run cancellation, wait cancellation | The state machine lifecycle is distinguished; another checkpoint can be taken afterwards |
| TTL, GEO, multi-member, range deletes, key delete/overwrite/re-create, cross-key transactions | Baseline before activation, or pre-rejection after activation; key state and recovery are both correct |
| Budget exhausted | No partial modification, no partial commit, reader references still valid |

Expected values are generated from the actual session version/record version; test synchronization points must record the token, version, and operation sequence number.

## 5. Local validation and performance status

There are no correctness results for the new method and no performance numbers for the three prototype groups. Garnet was not started and no server was connected.
The dotnet on the default PATH is only SDK 8.0.133, but `/usr/local/share/dotnet/dotnet` has 10.0.403,
which satisfies this repository's global.json; global.json was not modified.
We tried running the existing Tsavorite protection regression tests with `--no-restore`; the ordinary multi-process build hit
a sandbox NamedPipeServerStream permission error. For the single-node retry result, see the validation record in the same directory.

The existing `object_cou_latency.py` deletes `research/checkpoint_cou/work` and connects to a local Garnet;
it was not run in this round, and no historical CSV was overwritten. It currently uses a random new-member workload and cannot directly meet the requirements of deterministic
low/high modification coverage, no checkpoint, and complete memory accounting.

Performance admission order: first use traces to show that the foreground `cou_serialize` count/bytes for supported commands are zero,
and list fallback counts separately; then compare object sizes 1K/100K/1M, modification coverage 1%/80%, and no checkpoint.
The three groups are the unmodified Garnet configuration at this SHA, shared results only, and the member scheme; fix the same data, random seed,
modified members, and arrival schedule. Record whole-run p99/p99.9/max, throughput, checkpoint duration, capture time,
gate wait/hold time, bytes of auxiliary structures/old state/output buffers, and peak process RSS.
The totalUs or waitUs of the existing cou trace must not be taken as lock time of the new owner gate.

## 6. Later server preparation commands (recorded only, not executed)

The following are run after checking out the code locally on the server; there are no SSH/remote execution commands. Old scripts are not run, to avoid deleting historical output.

```sh
git rev-parse HEAD
git status --short
dotnet --info
dotnet test libs/storage/Tsavorite/cs/test/test.recovery/Tsavorite.test.recovery.csproj --filter 'FullyQualifiedName~CheckpointSharedObjectMutationTests|FullyQualifiedName~ObjectLogScanTests'
dotnet test test/standalone/Garnet.test/Garnet.test.csproj --filter 'FullyQualifiedName~CheckpointFailureTests'
dotnet build main/GarnetServer/GarnetServer.csproj -c Release
```

The member scheme is not yet implemented, so there is currently no trustworthy run command for the third group. Only after real recovery tests, budget failure tests, and
evidence of zero foreground whole-object captures pass will a three-group measurement driver with a separate output directory be added; the existing binary must not be
started with an unimplemented environment variable and labeled as the member scheme.
