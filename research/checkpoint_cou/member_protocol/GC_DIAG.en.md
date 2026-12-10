English version of [GC_DIAG.md](GC_DIAG.md). The Chinese original is authoritative if they differ.

# GC and slow-operation diagnosis, interference from a single scan (version 2)

2026-10-30, local machine Darwin arm64, .NET 10.0.403, Release, workstation GC (`server: false`, concurrent GC on).
Only member_protocol was modified: `GcDiag.cs`, `run_gc_diag.py`, the `--gc-diag` entry in `Program.cs`, and `CostStudy.Keys` changed to internal.
Not hooked into Garnet, no server connection, not committed.

The method of version 1 (`results/gc_diag.jsonl`) had four problems. They are fixed in this version, and the conclusions of version 1 are void:

1. The only GC evidence was "change in GC count before vs. after the operation", which cannot show that a GC stall fell inside that operation;
2. The scan window only included operations "started after the scan started", which misses operations started before the scan and then waiting for the gate;
3. The control window was fixed at 5,000 operations while the scan window had only a few hundred, so the maxima were not comparable;
4. Tiered compilation and GC-related environment variables were not set explicitly; and it wrongly assumed that "without settle, the structure is still in generation 0".

## Method

Reuses `CostStudy.TreeStore` (dictionary + sorted tree; the Owner version replaces the score dictionary with Owner), the same member generation, and the same fixed coprime stride.
After 20K warm-up operations, 100K updates are measured. Three variants:

- `baseline`: dictionary + sorted tree
- `owner`: Owner + sorted tree, no scan
- `scan1`: Owner + sorted tree; at operation 25,000 a background thread starts **one** full scan (128 nodes/batch, Yield between batches)

Two kinds of GC evidence are recorded for each operation:

- **Count change**: read `GC.CollectionCount` for each generation before and after the operation. The read interval is slightly wider than the timed interval, so this only means "a GC completed near the operation".
- **Stall overlap**: an in-process `EventListener` subscribes to runtime GC events and takes `GCSuspendEEBegin`→`GCRestartEEEnd` as the stall interval,
  then computes the overlap duration with the operation's timed interval. This is the evidence used for attribution in this version.

Windows: `scan1` takes the operations whose **timed interval overlaps the scan interval** (operation start ≤ scan end, and operation end ≥ scan start).
`baseline`/`owner` take, starting at operation 25,000, **the same number of operations as the scan1 window of the same configuration** (the driver runs scan1 first and then passes in the count).

Conditions (the driver deletes inherited `DOTNET_*`/`COMPlus_*` and then sets them explicitly; all with `DOTNET_gcServer=0`):

| Condition | GCDIAG_SETTLE | DOTNET_TieredCompilation |
| --- | --- | --- |
| settle (two blocking full GCs after building the table and warm-up) | 1 | 1 |
| nosettle | 0 | 1 |
| settle-notiered | 1 | 0 |

Each condition: 2 sizes (10K/100K) × 2 member lengths (16/128 B) × 3 variants × 3 independent processes, 108 records in total: `results/gc_diag_v2.jsonl`.
Reproduce: `python3 research/checkpoint_cou/member_protocol/run_gc_diag.py /usr/local/share/dotnet/dotnet <new file name>`

GC counts are also recorded for the table-building, warm-up, and measurement phases. Summed over 36 runs, **the table-building phase already had about 62 gen0, about 40 gen1, and about 26 gen2 collections**,
so under nosettle most of the structure is very likely no longer in generation 0. The version-1 assumption that "the structure is still in generation 0" does not hold.

## Conclusion 1: most millisecond-level slow operations directly overlap GC stalls; GC is not the only source

Summed over 36 runs, operations ≥1 ms:

| Condition | Operations ≥1 ms | Overlapping a GC stall | Of which stall ≥ half of the operation latency | GC stall events during measurement |
| --- | --- | --- | --- | --- |
| nosettle | 36 | 32 | 32 | 32 |
| settle | 1 | 0 | 0 | 0 |
| settle-notiered | 8 | 0 | 0 | 0 |

- Under nosettle, 32 of the 36 slow operations overlap a GC stall, and the stall accounts for more than half of the latency. There were 32 stall events in total during measurement,
  and **every stall corresponds to one slow operation**. This is direct evidence that "these slow operations are caused by GC stalls".
- Under nosettle, baseline also has maximum latencies of 1.3–3.0 ms (also from GC), and the owner maximum is not systematically higher than baseline
  (for example 100K/16: owner 266–288 μs, baseline 2,651–3,044 μs). The maximum latency depends mainly on when GC happens,
  so this **cannot** be used to judge whether Owner increases GC stalls. This experiment also **cannot** be used to infer the cause of each spike in COST_STUDY.
- 13 slow operations ≥1 ms do not overlap any GC stall; the cause is unknown. They are concentrated at adjacent positions within a few runs.
  For example, in run 1 of settle-notiered 10K/16 owner, there are 5 operations of 1.3–1.8 ms between operations 30,522 and 31,553;
  in run 2 of nosettle 10K/128 owner, there are 3 between operations 79,560 and 82,661. Appearing in clusters looks more like external interference over a period of time
  (operating system scheduling, other processes, etc.), but this experiment did not record such information, so this cannot be confirmed.
- After settle, no GC happened during measurement. Therefore this experiment **did not** measure "whether the extra objects of Owner make each GC slower when allocation is continuous and GCs keep happening".

## Conclusion 2: in these short runs with a full GC first, the interference of a single scan is in the tens of microseconds; the scan's own allocations may trigger GC

The "settle" results below come from short runs of 100K operations each, with no GC during measurement. They do not represent long-running behavior.
Equal window sizes make the comparison of maxima fairer, but differences caused by scheduling, GC timing, and similar factors still cannot be ruled out.

Window statistics (median of 3 runs; max is each of the 3 runs' values), in μs; within a configuration, all variants have the same window size:

| Condition | Size / length | Scan time | Window n | owner no-scan p99 / max | scan1 p99 | scan1 p99.9 | scan1 max |
| --- | --- | --- | --- | --- | --- | --- | --- |
| settle | 10K / 16 | 0.67 ms | 359 | 1.4 / 1–8 | 7.9 | 70.2 | 66, 70, 76 |
| settle | 10K / 128 | 0.68 ms | 344 | 1.4 / 3–7 | 9.2 | 70.2 | 70, 75, 59 |
| settle | 100K / 16 | 2.39 ms | 614 | 2.5 / 3–12 | 11.2 | 79.1 | 71, 84, 79 |
| settle | 100K / 128 | 3.98 ms | 593 | 3.7 / 3–38 | 23.3 | 82.7 | 83, 70, 87 |
| settle-notiered | 100K / 16 | 2.59 ms | 2,221 | 1.1 / 1–8 | 4.8 | 8.4 | 60, 57, 53 |
| settle-notiered | 100K / 128 | 3.21 ms | 1,905 | 1.2 / 5–38 | 7.6 | 16.5 | 53, 60, 61 |
| nosettle | 100K / 128 | 9.02 ms | 602 | 3.1 / 6–8 | 26.4 | 5,179 | 108, 5,212, 5,179 |

- In these settle short runs, the foreground p99 during the scan rose to several times the no-scan value, with maxima of 45–87 μs. No millisecond-level stall was observed.
- In 2 of the 3 runs of nosettle 100K/128 there was a stall of about 5.2 ms during the scan, overlapping a GC stall.
  The scan allocates a new `List<Row>` for each batch, and these allocations may trigger GC during the scan. Reusing the batch buffer could reduce this; not yet verified.
- The windows contain only a few hundred to two thousand operations, so p99.9 is close to the window maximum and only the order of magnitude is meaningful.

**Limitations**: this is the standalone prototype's adapter. The scan only reads members, with no encoding, output, or disk writes; the `Thread.Yield` between batches also affects the results.
This cannot be used to infer the interference after integration into Garnet, nor can it be compared quantitatively with the stall of whole-object serialization in Garnet.

## Conclusion 3: latency drops clearly with tiered compilation off; cause not confirmed

For settle-notiered relative to settle, p99 of all variants drops to about a quarter to a half (for example 10K/16 baseline: 1.6 → 0.4 μs).
One possible cause is that the warm-up is short and some methods have not yet finished optimized compilation during measurement. But this experiment did not record compilation events, so this cannot be confirmed,
and we cannot guarantee that all variants are affected to the same degree. Therefore:

- The absolute ns/μs numbers under the tiered condition in COST_STUDY and in this document should not be cited directly;
- Differences between variants under the tiered condition should also be interpreted with caution.

Under settle-notiered, overall p99 of owner vs. baseline: 0.4–0.5 vs 0.4 μs for both 10K groups; 1.2 vs 0.8 μs for 100K/16; 1.3 vs 1.1 μs for 100K/128.

## Open questions

1. With continuous allocation (members constantly inserted/deleted) and GCs happening continuously, whether the extra objects of Owner increase the number of GCs or the stall duration;
2. The source of the 13 clustered slow operations that do not overlap GC;
3. How much scan allocations trigger GC, and whether reusing the batch buffer eliminates this;
4. Whether tiered compilation affects all variants equally (needs JIT event recording or time-based warm-up).
