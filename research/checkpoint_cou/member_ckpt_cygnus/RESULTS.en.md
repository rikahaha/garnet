English version of [RESULTS.md](RESULTS.md). The Chinese original is authoritative if they differ.

# First cygnus measurement after integrating snapshot views into Garnet

2026-11-10, cygnus. The program is a linux-x64 self-contained build published from local `9cf889d`; script `run_member_ckpt.sh`.
Server `numactl --cpunodebind=1 --membind=1`, client `numactl --cpunodebind=0 --membind=0` (same as the earlier baseline measurements).
Before starting, average CPU busy on the two NUMA nodes was 3% / 1%. After the runs, `~/member-ckpt/` on the server was deleted.

Setup: 20 SortedSets, each with 100,000 or 1,000,000 members; one client issues ZADD continuously; one BGSAVE (snapshot checkpoint) each at second 2 and second 5.
`baseline` = switch off (existing code), `view` = `GARNET_SORTEDSET_MEMBER_CHECKPOINT=1`. 3 runs per group.
`TSAVORITE_SERIALIZE_POOLED` was not enabled, so when the flush reads a view it produces bytes with `MemoryStream` + `ToArray`.

Raw data: `summary_*.txt`, `trace_*.csv` (the per-request latency files `lat_*.csv` are large; they are kept only locally and not committed).

## What happened on the request threads (trace)

| | baseline | view |
| --- | --- | --- |
| Whole-object serialization on request threads `cou_serialize` | 24–40 per run; max 36–63 ms (100K), 112–610 ms (1M) | **0** |
| View creation on request threads `cou_view` | — | 39 per run, max 0.2–0.4 ms |
| CopyUpdate did not wait while the flush was reading the view `cou_reuse` | — | 1 per run |

## Maximum request latency during checkpoints (ms)

The measurement window is the **whole checkpoint** (from BGSAVE to `ckpt_flushed`). Note that the numbers in `summary_*.txt` only cover the first second after BGSAVE;
with 1,000,000 members a checkpoint lasts 1.7–2.0 s, and spikes after the first second are not included there, so the table below is authoritative.

Each cell has 6 numbers: r1 1st and 2nd checkpoint, r2 1st and 2nd, r3 1st and 2nd.

| Members | baseline | view |
| --- | --- | --- |
| 100K | 51.3, 63.0, 48.0, 26.0, 36.1, 25.3 | 6.2, 21.1, 17.7, 2.7, 3.2, 23.1 |
| 1M | 114.9, 84.9, 114.1, 610.1, 120.1, 84.3 | 3.1, 16.9, 15.1, **189.2**, 3.9, **160.9** |

- With 1,000,000 members, baseline completed only 7–23 requests in the first second after the checkpoint started (blocked by whole-object serialization); view completed 15,000–23,000.
- **The remaining large spikes in view coincide with GC stalls of similar length**: during the 189 ms spike of 1M r2, there was a 188 ms GC stall within the same flush read of the view (259 ms);
  the 161 ms of r3 corresponds to a 160 ms GC; the 21–23 ms of 100K r1 and r3 correspond to 21–23 ms GCs. The 610 ms of baseline also contains 552 ms of GC.
  This is a correspondence in time, not a proof of causation. The inferred cause is that, when the flush reads a view, `MemoryStream`/`ToArray` allocates a large array per set (about 37 MB for 1,000,000 members).
- Some of the remaining 3–17 ms spikes occur at times with no overlapping flush (for example, after the checkpoint); their source has not been attributed.

## Memory

Server RSS (before checkpoint → peak, MB): 100K baseline 347–348 → 445–483, view 431–434 → 534–592;
1M baseline 2519–2570 → 3649–3954, view 3338–3369 → 5071–5254.
In steady state, view uses about 85 MB more (100K × 20) and about 800 MB more (1M × 20), i.e. about 40 B per member, consistent with the prototype's +42 B;
the peak is higher because the bytes that were read out are retained until the checkpoint ends.

## Conclusions and next steps

1. Whole-object serialization on request threads has been fully eliminated; view creation takes at most 0.4 ms. With 1,000,000 members, the maximum latency during checkpoints in most runs dropped from 85–610 ms to 3–17 ms.
2. 2/6 checkpoints (1M) still show stalls of 160–190 ms, which coincide with GC during the flush.
3. Next steps: the same setup with `TSAVORITE_SERIALIZE_POOLED=1` (flush bytes use 64 KB pooled chunks and do not enter the large object heap), to see whether these GC stalls disappear;
   and a scheme that streams the output directly without retaining a full copy of the bytes (this needs to handle the same record being flushed twice).
