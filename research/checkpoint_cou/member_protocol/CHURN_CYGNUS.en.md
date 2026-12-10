English version of [CHURN_CYGNUS.md](CHURN_CYGNUS.md). The Chinese original is authoritative if they differ.

# Continuous insert/delete load: GC comparison on cygnus (current version, batch buffer not reused)

2026-10-30 15:58–16:02 JST, cygnus (Xeon Gold 5418N, Ubuntu 22.04). The program is a self-contained linux-x64 build published locally from `696704a`.
Raw data: `results/churn_cygnus.jsonl` (72 records); run log: `results/churn_cygnus_run.log`.
`~/member-protocol/` on the server was deleted after the runs.

## Environment (read from the result records, not assumed)

| Item | Value |
| --- | --- |
| CPU | `numactl --physcpubind=1,3,5,7,9,11,13,15 --membind=1`; the process sees 8 processors, affinity [1,3,…,15] |
| workstation | ServerGC=False, HeapCount=1, ConcurrentGC=True |
| server | ServerGC=True, HeapCount=8, ConcurrentGC=True, NoAffinitize=True |
| Tiered compilation | On (set explicitly) |
| Load | Fixed seed; alternately delete one random live member and insert one new member, so the live count stays constant; 200K warm-up operations, a forced full GC, then 1M measured operations |

Before starting, the target CPUs were idle (0–1%), but the 5-minute load average had reached 37 (short jobs by others). Other users' load was not monitored during the runs, so the results may have been disturbed.

## Conclusion 1: Owner allocates about 72 more bytes per insert, as expected

Allocation per operation (a delete and an insert each count as one): baseline 48 / 104 bytes (16 / 128-byte members), owner 84 / 140 bytes, 36 bytes more per operation,
that is, one extra node object of about 72 bytes per insert.

## Conclusion 2: under workstation GC, Owner increases total GC stall time by about 30–85% and the longest stall by 0–56%

Median of 3 runs:

| Size / length | GC count (gen0/1/2) baseline → owner | Total stall ms baseline → owner | Longest stall ms baseline → owner |
| --- | --- | --- | --- |
| 10K / 16 | 2/0/0 → 3/1/0 | 39.8 → 68.9 (+73%) | 19.9 → 31.2 (+56%) |
| 10K / 128 | 5/3/1 → 6/3/1 | 68.8 → 89.4 (+30%) | 22.1 → 22.5 (about the same) |
| 100K / 16 | 3/2/1 → 4/3/1 | 132.6 → 236.5 (+78%) | 73.7 → 87.9 (+19%) |
| 100K / 128 | 5/4/1 → 6/5/1 | 159.9 → 296.0 (+85%) | 60.3 → 86.1 (+43%) |

- Under this load, **baseline itself already has GC stalls of 20–74 ms**, and the maximum latency of each group is almost always equal to the longest GC stall.
  In other words, with workstation GC and continuous allocation, tail latency is determined first of all by GC; Owner makes it worse.
- There were only 3 runs, and the variance of stall durations was not evaluated; the percentages indicate only the order of magnitude.

## Conclusion 3: server GC (8 heaps) did not run a single GC within 1M operations, so the GC cost cannot be evaluated

- In all server GC runs the GC count during measurement was 0, with a peak working set of 120–267 MB. This part **does not answer** "whether Owner makes server GC heavier".
  Garnet actually uses server GC, so this item is still a gap and needs longer runs or more allocation.
- Normal update latency when no GC is involved (medians): owner relative to baseline, p50 is 0.1–0.2 μs higher and p99 is 0.3–1.3 μs higher (100K/16: 1.30 → 2.56 μs).

## Conclusion 4: under continuous insert/delete, a single scan can cause a millisecond-level stall; cause unknown

| GC | Size / length | Scan time | Max latency (3 runs) | Operations ≥1 ms (overlapping a GC stall) |
| --- | --- | --- | --- | --- |
| server | 100K / 16 | 8.4–9.3 ms | 1.4, 1.9, 1.6 ms | 1 per run (0 overlapping) |
| server | 100K / 128 | 9.8–10.1 ms | 3.8, 3.6, 3.9 ms | 1 per run (0 overlapping) |
| server | 10K | 1.9–2.3 ms | 137–162 μs | 0 |
| workstation | 100K / 128 | 94–96 ms | 84–86 ms (GC) | 6, 8, 10 (4, 3, 5 overlapping) |

- With server GC and 100K members, every run has 1 operation of 1.4–3.9 ms that **does not overlap any GC stall**, and it is shorter than the scan itself (8–10 ms).
  Candidate causes: the scan thread re-acquires the gate very quickly between batches so the foreground thread cannot get the lock (the lock is unfair); or operating system scheduling.
  This round did not record whether the slow operation fell inside the scan interval, nor the gate wait time of each operation, so this **cannot be confirmed**.
- With workstation GC and 100K/128, the scan is stretched to about 95 ms (about 10 ms under server GC), and about half of the slow operations during it do not overlap a GC stall.
- This differs from the earlier short laptop result that "a single scan only causes tens of microseconds of interference": that run had no continuous allocation and was not on this machine.

## Next steps

1. **Record more**: the index of slow operations, whether they fall inside the scan interval, and the gate wait time of each operation, to determine whether Conclusion 4 comes from lock unfairness;
2. **Additional server GC measurement**: run longer (or allocate more) until enough GCs happen during measurement, to fill the gap in Conclusion 3;
3. After the two items above, measure the version that reuses the batch buffer (measured separately, as agreed);
4. Conclusion 2 shows that one node object per member has a real GC cost under workstation GC, so the priority of the segmented-arrays version rises, but the decision waits for the server GC results.
