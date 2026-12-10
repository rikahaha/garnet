English version of [COST_STUDY.md](COST_STUDY.md). The Chinese original is authoritative if they differ.

# Cost verification: live memory and dictionary + sorted tree

2026-10-30, local machine Darwin arm64, .NET SDK 10.0.403, Release.
This round only modified member_protocol. It did not hook into Garnet, connect to a server, commit, or push.

## Method and reproduction

Added `CostStudy.cs` and `run_cost_study.py`. Two sizes (10K, 100K), two member lengths
(16, 128 bytes), 3 independent processes per group. 108 formal measurement records in total.
Each process runs only one configuration. Input members are distinct and fixed. No third-party packages were introduced.

```sh
/usr/local/share/dotnet/dotnet build research/checkpoint_cou/member_protocol/MemberProtocol.csproj --no-restore -c Release -m:1 -p:UseSharedCompilation=false -nodeReuse:false
python3 research/checkpoint_cou/member_protocol/run_cost_study.py /usr/local/share/dotnet/dotnet cost_study_serial.jsonl
```

The driver refuses to overwrite an existing file; a rerun needs a different output file name. Formal data: `results/cost_study_serial.jsonl`.
`cost_study.jsonl` is an early diagnostic round. Part of its time overlapped with regression tests, and it is not used for the latency conclusions in this document.
`cost_regression.txt` records the two original test groups and the 2000-round concurrent test after the modification; all PASS.
Before the formal round started, we waited for the regression process and the diagnostic measurements to exit. No other load was started deliberately, but operating system noise was not isolated.

## 1. Live memory

The input arrays are created first and kept alive by a static field, so they are not counted in the container increment; we measure the extra live space of the container.
The object under test is kept alive by an explicit static root. After warm-up, two full blocking compacting GCs are run, and the before/after difference of
`GC.GetGCMemoryInfo().HeapSizeBytes - FragmentedBytes` is read.
The thread's initialization allocation and the process PeakWorkingSet64 are also recorded. The latter includes the CLR, JIT, and input arrays,
so a process RSS difference cannot be attributed directly to nodes. This method fixes the earlier inconsistency in GC.GetTotalMemory differences,
but it is still a controlled heap differential, not per-object attribution from a heap dump or a strict hard memory budget.

Below are medians of 3 runs for 100K members, MiB = 2^20 bytes:

| Structure | 16-byte members | 128-byte members |
| --- | --- | --- |
| Dictionary only, sharing existing member arrays | 4.18 MiB | 4.18 MiB |
| Owner, sharing existing member arrays | 11.04 MiB | 11.04 MiB |
| Owner, copying member arrays | 14.86 MiB | 25.54 MiB |
| Dictionary + sorted tree, sharing member arrays | 9.52 MiB | 9.52 MiB |
| Owner + sorted tree, sharing member arrays | 16.38 MiB | 16.38 MiB |

The shared Owner uses about **72.00 bytes/member** more than the dictionary; with the sorted tree it is also about 72.00 bytes/member more.
The 10K group gives the same increment, but dictionary capacity rounding makes the per-member container cost different.
Building a separate array of node references measures about 80 bytes/member, of which about 8 bytes are the node reference in that test array,
which matches the node increment of about 72 bytes. The node's old-score field is already allocated in normal operation, so the first protection does not allocate an old-value object.

Copying arrays adds about **40 bytes/member** for a 16-byte payload and
**152 bytes/member** for a 128-byte payload, including the array header and alignment. For both lengths this is about 24 bytes more than the bare payload.
This shows that reusing existing immutable member arrays is worth pursuing, but we cannot assume before Garnet integration that all paths satisfy that contract.
This round adds `borrowKeys` to Owner, off by default, only so that these controlled benchmarks can share arrays that are created in advance and never modified.
The default is still to copy, which does not change the prototype's input-ownership safety contract.

Owner with 100K members, 128 bytes, shared arrays: starting a snapshot adds about 48 bytes. After deleting half of the unscanned members,
the old nodes are still retained. After Close, about 3.6 MB of nodes are released. The copied-array version additionally releases about 7.6 MB of member arrays after Close.
The shared input arrays are still kept alive by the test root, so they are not reclaimed along with the nodes. The dictionary capacity does not shrink.
The GC differences also contain some runtime noise; differences of tens of bytes or a few KB are not interpreted as precise structure sizes.

## 2. Dictionary + sorted tree latency

Both groups use the same byte[] content comparer, the same score/member-bytes ordering, shared immutable input arrays, and an outer monitor.
Each Set removes the old sorted entry, updates the dictionary/Owner, and then inserts the new sorted entry; the results of the remove and insert are checked.
Each process first warms up with 20K operations, then records per-operation Stopwatch latency for 100K updates.
Members are traversed with a fixed coprime stride that covers all members. No network, encoding, or output.

The Owner group uses its own dictionary in place of the baseline's score dictionary, and does not maintain a separate member dictionary.
However, the current adapter acquires the Owner gate twice inside the outer tree lock (to query the old score, and to Set), and keeps the Owner timing.
So this is still the cost of a standalone prototype adapter, and cannot be taken as the precise increment of the final Garnet integration.

The "scan" group has a background thread that repeatedly calls Begin, reads in batches of 128 nodes/16 KiB, and calls Close, while the foreground updates.
It yields between batches. This deliberately creates continuous scan contention and does not represent a real checkpoint frequency.
The baseline group has no full serialization or background scan, so this comparison cannot be used to claim a checkpoint performance improvement.

The table shows the median of the per-run statistics over 3 runs, in μs (not percentiles of the pooled samples):

| Members / bytes | Configuration | p50 | p99 | p99.9 |
| --- | --- | --- | --- | --- |
| 10K / 16 | Dictionary + tree | 1.083 | 1.583 | 4.958 |
| 10K / 16 | Owner + tree | 1.125 | 1.667 | 5.041 |
| 10K / 16 | Owner + tree + scan | 1.375 | 5.541 | 13.625 |
| 10K / 128 | Dictionary + tree | 1.166 | 1.792 | 8.666 |
| 10K / 128 | Owner + tree | 1.167 | 1.750 | 5.083 |
| 10K / 128 | Owner + tree + scan | 1.458 | 5.500 | 12.084 |
| 100K / 16 | Dictionary + tree | 1.916 | 3.250 | 9.916 |
| 100K / 16 | Owner + tree | 1.959 | 3.375 | 10.000 |
| 100K / 16 | Owner + tree + scan | 2.541 | 6.958 | 123.542 |
| 100K / 128 | Dictionary + tree | 2.042 | 3.666 | 7.042 |
| 100K / 128 | Owner + tree | 2.042 | 3.625 | 9.167 |
| 100K / 128 | Owner + tree + scan | 2.750 | 9.750 | 38.459 |

The raw JSON also records, per run, maxNs, the number of completed scans, and opsPerSecondIncludingDrain.
That throughput value includes the time spent waiting for the last scan to drain after the foreground stops; the per-operation latency does not include draining.
Extreme values are strongly affected by GC/JIT/scheduling, and some reach the millisecond level. Three short runs are not enough to conclude that the differences are stable.

Conclusions supported by this data: when the sorted tree is present, the gap in median normal-update latency is smaller than in the bare-dictionary experiment.
Continuous background scanning still increases tail latency, especially p99.9 in the 100K groups. This cannot be used to claim that lock waiting is eliminated,
nor can one or two lower percentiles be interpreted as a speedup from optimization.

## Basis for decisions and missing evidence

Sharing member bytes avoids length-dependent copies, but there is still a stable node increment of about 72 bytes/member.
At the million-member scale this is about 68.7 MiB. This is an extrapolation from the measured increment; one million members were not measured in this round.
Whether this is acceptable must be judged together with the target dataset and the benefit of old-value protection.
Before integration, we should first pin down the paths where dictionary values use nodes directly and where existing arrays can be shared safely, and design an interface that
updates the tree and Owner within the same lock scope, to avoid the current adapter acquiring the gate twice.
This round has not yet measured performance with multiple foreground threads, insert/delete performance, different coverage ratios, encoded output, or real CPR.
The operation counts of the concurrent stress test do not substitute for these performance results.
