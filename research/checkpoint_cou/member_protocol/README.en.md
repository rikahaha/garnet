English version of [README.md](README.md). The Chinese original is authoritative if they differ.

# Validation of a standalone member-level snapshot protocol

New cost verification results are in [COST_STUDY.md](COST_STUDY.md): live-heap measurements in isolated processes,
a comparison of shared vs. copied member arrays, and the latency of a dictionary + sorted tree under contention from a background scan.

This is a console research program. It does not reference Garnet/Tsavorite, does not hook into CPR, and does not change the recovery format.
It only validates stable traversal and the handoff of old scores. There is no SortedSet sorted tree, TTL, command processing, or persistence.
It is based on `ckpt-cou` / `350fa9910d541f7d9f7cbb364be4f10c1eff4dbb`; main is unchanged.

## Protocol

`Owner.cs` looks up live members with a dictionary keyed by byte[] content, and maintains stable slots with a doubly linked list of nodes.
Nodes have monotonically increasing sequence numbers. Nodes do not move when the dictionary grows. Member bytes are copied on insertion, and are never modified or pooled afterwards.
Starting a snapshot only records the sequence-number upper bound, the member count, and the head node. No list or dictionary is copied.

One gate protects modifications, old-score capture, and advancing the batch cursor. The old score is saved only on the first modification of an unscanned node within the boundary.
Later modifications reuse the first saved old value. Nodes that the scan has already passed are not captured. Each batch continues from the previous cursor.
When an unscanned node within the boundary is deleted, the member is removed from the live dictionary, but the node stays in the list. A re-insert gets a new sequence number, beyond the boundary.
The old node still outputs the old score; the new node is not output. The scan copies immutable member references and scores into the batch and then releases the gate.
The caller can encode outside the gate. Consuming a batch is the handoff point for ownership of the snapshot's old values.

Deleted nodes that have already been scanned are unlinked immediately in O(1). Deleted nodes outside the snapshot, or new nodes beyond the boundary, are also unlinked immediately.
Tombstones do not accumulate without bound, and sequence numbers are not reused. Sequence-number overflow is rejected by a checked operation before insertion.
Finish/abort use the same Close. It drains the old view in batches and releases old scores and retained nodes; only then is a new snapshot allowed.
The total work of Close can be O(N), but each gate acquisition visits at most one batch of nodes, and updates are allowed in between.
Failure/cancellation here means the caller explicitly calls Close to discard the result. It does not mean CPR failure cleanup is solved.

Only one snapshot and one scanning/closing caller are allowed. Modifying callers can be multi-threaded. Read/Close must not be called by multiple consumers in parallel.
The read-only contract of the returned ReadOnlyMemory forbids modifying the underlying array through interop.

## Boundedness

By default there are at most 2,000,000 live+retained nodes, 128 MiB of linked member bytes, and 4096 bytes per member.
An insertion that would exceed the quota is rejected before any modification. Score updates do not add dynamic allocations for old-value records.
Each node reserves one old-score field instead of allocating a record per modification. The cost is therefore paid in normal-operation memory.
By default a batch has at most 128 nodes and 16 KiB of member bytes; the parameter limits are 1024 nodes and 1 MiB.
A returned batch reference can extend the lifetime of the bytes of unlinked nodes. The driver keeps only one scan batch, and external callers must do the same.
The dictionary keeps its capacity at the historical maximum live count. The slot quota limits its growth, but this is not a hard byte limit on CLR process memory.
List/dictionary objects, allocator fragmentation, and batches retained by the caller are not included in keyBytes.

## Reproducible runs

There are no NuGet package dependencies. The NuGet.Config in this directory clears the remote sources, and Directory.Build.props isolates the repository's common build properties.
From the repository root:

```sh
/usr/local/share/dotnet/dotnet run --project research/checkpoint_cou/member_protocol/MemberProtocol.csproj -c Release -p:UseSharedCompilation=false -m:1
```

Validation needs no socket, server, or vstest. A normal dotnet restore only generates the assets file for the local framework.

To run only the new concurrent stress test (skipping the microbenchmarks):

```sh
/usr/local/share/dotnet/dotnet run --project research/checkpoint_cou/member_protocol/MemberProtocol.csproj -c Release -- --stress-only
```

## Correctness results

All 3 independent process runs passed:

- 4 rounds of full snapshots, checking all members and scores against the boundary, with no duplicates. The batch-read task and the modification task are interleaved by controlling completion order.
- Updates before/after the scan, repeated updates of the same member, delete/insert/re-insert after delete, and inserting 10,000 members to trigger dictionary growth.
- Discarding the result and calling Close after a partial scan, then taking another snapshot. After each close, Slots == Count.
- Later modification of the input array, a batch surviving across Close, an empty boundary, rejection of a concurrent second snapshot, and rejection by slot and byte quotas.
- 100 fixed seeds, each with 3 generations, each generation with 200 modify/scan steps, checked against a complete reference model.

The boundary in these tests is the moment Owner.Begin holds the gate. This is the explicit definition for the standalone protocol.
It cannot be extrapolated to a global cut point at the instant of a Garnet BGSAVE request. Nor does this prove correctness under arbitrary machine scheduling interleavings, or CPR recovery correctness.

### New truly concurrent test (2026-10-30)

The Task.Run ordered interleavings above are still sequential tests. The new `ConcurrentStress.cs` uses 4
LongRunning writer tasks that continuously do random Set/Remove, while one calling thread does batched Read/Close at the same time.
The writer threads are started before Begin and keep running during Begin, batch reads, and Close. Writes are paused with a barrier only after each round closes,
so that the reclamation invariants can be checked. Read is never called only after waiting for each individual write to complete.

Begin's optional `captureForTest` hook copies all member bytes and scores of the live dictionary inside the same gate,
forming that round's reference answer. With the default null it does not scan or copy the dictionary. This O(N) test hook blocks writes;
it is not part of the protocol optimization and must not be used for Begin performance measurements. The hook is called before active is published,
and an exception thrown from it leaves no active view behind. The test reference answer is created only in the hook and is not affected by writer-thread updates afterwards.

Each round checks that every output member exists in the reference answer, has the same score, and has no duplicates. Complete rounds also check the exact member count.
Every 10 rounds a consumer failure is simulated: partial output is discarded and Close is called, draining the old view while the writer threads keep running.
The reclamation check walks the list while holding the lock with writer threads quiescent. It checks sequence-number order, forward/backward links, live/index correspondence,
no leftover HasOld, and consistency of slots/count/keyBytes. Later rounds continue with Begin.
This is a test of owner consumer abort. It does not simulate the CPR state machine or device failure.

Results of 3 independent process runs are below. Raw logs are in `results/concurrent_r1.txt` to `concurrent_r3.txt`.
The first one also includes the output of the two original test groups and the microbenchmarks; the latter two only run the concurrent test.

| Run | Rounds | Complete / aborted | Rounds with write progress during the scan or close interval | Write operations | Time |
| --- | --- | --- | --- | --- | --- |
| 1 | 2000 | 1800 / 200 | 1999 | 30,004,543 | 3862 ms |
| 2 | 2000 | 1800 / 200 | 1999 | 31,877,801 | 4187 ms |
| 3 | 2000 | 1800 / 200 | 2000 | 30,610,833 | 3981 ms |

All PASS, and the two original test groups also PASS. Each round additionally waits for every writer thread to complete at least one operation while the view is active.
The progress count in the table covers the Read/Close interval; it does not mean there was contention inside every single Read.
The random seed of each thread is fixed, but scheduling and boundary state are nondeterministic, so each round uses the reference answer taken under the lock as ground truth.
A 90-second cancellation token bounds test waits. An exception in a writer thread cancels the other participants and makes the process fail.
The stress test complements the synchronization argument. It does not prove correctness under all schedules, and the run time and operation counts are not throughput results.

## Preliminary cost (local machine, 3 process runs)

Raw output is in `results/local_r1.txt` to `local_r3.txt`, including test status and CSV.
These are historical microbenchmarks from before the new concurrent test and the Begin test hook. This round did not update their performance conclusions.
100K members, 200K Sets per group, update first and then scan, to model the protection cost for unscanned members.
The table shows medians. This is a short, uncontended microbenchmark with no encoding, network, disk, sorted tree, or CPR.

| Metric | Result |
| --- | --- |
| Initialization allocation: extra allocation per member relative to a content-only dictionary | 72.00 bytes |
| Simple monitor-protected dictionary update with the same content comparer and a private member copy | 44.81 ns/op |
| Owner Set without snapshot | 80.49 ns/op |
| Owner Set during snapshot, 1% / 80% member coverage | 91.06 / 91.97 ns/op |
| First old-score assignment section, 1% / 80% coverage | 10.22 / 9.92 ns/capture |
| Set gate hold, 1% / 80% coverage | 60.98 / 61.92 ns/op |
| Set gate acquisition, 1% / 80% coverage | 13.83 / 13.97 ns/op |
| Batch read, 1% / 80% coverage | 6.47 / 6.00 ns/member |

The gate/capture timings themselves carry Stopwatch overhead. The dictionary baseline does not have this extra timing, so the whole difference cannot be attributed to the protocol.
Gate acquisition is uncontended call overhead and cannot be read as performance under contended waiting. The gate duration of Remove/Read was not measured.
The 1K group is used for warm-up and is not used for performance conclusions. Comparisons across data sizes are not yet enough to establish asymptotic complexity or throughput growth.

The raw output also includes the heap difference before and after a forced GC. For 100K members it shows about 144 extra bytes per member,
but small-scale samples fluctuate widely, and the heap difference does not agree with the thread allocation counter. This value is kept only as a diagnostic.
It cannot be used as a precise retained-size or peak process memory conclusion. The initialization allocation is also not the same as live memory.
So for now we can confirm that there is a clear normal-operation overhead, but cannot yet conclude that the cost is acceptable.

Next, the actual live cost of nodes, dictionary capacity, member copies, and batches should be verified with isolated processes / heap analysis,
and measurements should be added for multiple member lengths, object sizes, read/write contention, and delete/re-insert while a scan is paused.
Only after that should we decide whether to handle Garnet's CPR boundary, a reject-before-CAS interface, and the failure lifecycle. This round does not hook into the server.
