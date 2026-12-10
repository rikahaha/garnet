# Member-level snapshot views: algorithm and running example

Draft text for paper 1 (snapshot views + pooled serialization, branch `ckpt-cou`). Code references are to that branch:
`libs/server/Objects/SortedSet/SortedSetMemberStore.cs` (member store and view),
`libs/server/Objects/SortedSet/SortedSetObject.cs` (view open / write / close),
`libs/storage/Tsavorite/cs/src/core/Allocator/HeapObjectBase.cs` (`CacheSerializedObjectData`, `Serialize`, `FlushFromView`),
`CheckpointSnapshotViews.cs`, `SerializationPhase.cs`, `SerializedObjectData.cs`.

---

## 1. Background: how Garnet preserves version v of an object

A CPR checkpoint moves the store from version v to v+1 and then writes every record of version v to the snapshot. Garnet
stores a sorted set as a single log record whose value is a heap object. The first update of that record in version v+1 is
a CopyUpdate: a new record with a shallow clone of the object is created for v+1, and the clone shares the member
dictionary and the score tree with the v object. If the v+1 clone then changed the shared structures, the snapshot would
see v+1 data. Garnet therefore saves version v before the update proceeds: in `CacheSerializedObjectData` the request thread
serializes the whole object into a byte array while it holds the record lock.

**Algorithm 1 (Garnet).** Run inside the request (RMW) that first modifies object O during checkpoint v → v+1.

```
CopyUpdate(O):                                    // request thread, record lock held
  O' ← ShallowClone(O)                            // shares the member dictionary and score tree
  if checkpoint in progress and O belongs to v:
      wait until no flush is serializing O
      if O.phase = REST:
          O.phase ← SERIALIZING
          O.bytes ← Serialize(O)                  // O(n): every member, into a MemoryStream, then ToArray()
          O.phase ← SERIALIZED
  apply the update to O'

Flush(O):                                         // snapshot writer
  if O.phase = REST:  O.phase ← SERIALIZING; write Serialize(O); O.phase ← REST
  elif O.phase = SERIALIZED:  write O.bytes
  else: wait                                      // e.g. a CopyUpdate is serializing O
```

For a set with n members, the request waits Θ(n). With n = 10^6 members this takes tens to hundreds of milliseconds. Every
later request on the same key also waits, because it queues behind the record lock. Because `Serialize` builds a
MemoryStream and then copies it with `ToArray()`, each capture also allocates two large arrays (about 19 MB per set at
n = 10^6). Those arrays land in the large-object heap and trigger gen-2 garbage collections. The flush has the same
dependency in the other direction: while a flush is serializing O, a CopyUpdate of O spins until it finishes.

## 2. Idea

Move the version boundary from the record to the members. A CopyUpdate no longer copies O. It opens a **snapshot view**
in O(1). The view fixes a boundary: the members that exist at that moment, which are exactly v's members. From then on, the
first write to each boundary member saves that member's old score in place, and a deleted boundary member stays readable
until the snapshot writer has passed it. The snapshot writer reads the view in the background, in small batches that let
writers through. The bytes it writes are the same as `Serialize(O)` at the boundary, so the snapshot format and recovery
are unchanged.

## 3. Data structure

The member store replaces the member dictionary of the sorted set. All member writes go through it.

- **Slots.** Each member occupies a slot in segmented parallel arrays (4096 slots per segment, every array below the
  85,000-byte large-object threshold). Per slot: `key`, `id`, `score`, `oldScore`, `prev`, `next`, `flags ∈ {LIVE, HAS_OLD}`.
- **Index.** `live : key → slot` holds the live members only.
- **Ids and chain.** `id` is assigned from a counter `lastId` that only grows. All slots form one doubly linked chain in
  `id` order; a new member is appended at the tail.
- **View.** A view holds `limit` (the value of `lastId` when it was opened), `count` (the number of live members then) and
  `cursor` (the next slot to read). At most one view is open per store.
- **Gate.** Writers and the snapshot reader exclude each other with a lock (`gate`). Readers of `live` (ZSCORE, ZRANGE, …)
  do not take it: the snapshot reader never changes `live` or the score of a live member. Foreground writers of one key are
  already serialized by the record lock.

A slot is **pending** if a view is open, `slot.id ≤ view.limit`, and `slot.id ≥ cursor.id`. In words: it belongs to the
boundary and the reader has not passed it yet.

**Algorithm 2 (member store).**

```
OpenView():                                       // O(1)
  with gate:  view ← (limit = lastId, count = |live|, cursor = head);  return view

Capture(s):                                       // called by every writer before it changes slot s
  if Pending(s) and not s.HAS_OLD:  s.oldScore ← s.score;  s.HAS_OLD ← true

Set(key, score):                                  // ZADD, ZINCRBY, …
  with gate (as writer):
    if key ∈ live:  s ← live[key];  Capture(s);  s.score ← score
    else:           s ← new slot;  s.id ← ++lastId;  s.LIVE ← true;  append s at tail;  live[key] ← s

Remove(key):                                      // ZREM, ZPOP…, …
  with gate (as writer):
    s ← live[key];  Capture(s);  delete live[key];  s.LIVE ← false
    if not Pending(s):  unlink s and free it      // otherwise kept on the chain for the reader

ReadBatch(view, B = 128):                         // snapshot writer
  with gate (as reader; yields once to a waiting writer before entering):
    out ← []
    while cursor ≠ ⊥ and cursor.id ≤ view.limit and |out| < B:
      s ← cursor;  out.append(s.key, s.HAS_OLD ? s.oldScore : s.score)
      cursor ← s.next;  s.HAS_OLD ← false
      if not s.LIVE:  unlink s and free it
    if cursor ≠ ⊥ and cursor.id > view.limit:  cursor ← ⊥
    return out

CloseView(view):  read the remaining batches (discarding them);  with gate: active ← ⊥
```

**Invariant.** For every boundary member m (id ≤ limit), the value `ReadBatch` emits is m's score at `OpenView`.

- *Not written since the view was opened:* `score` is unchanged.
- *Written before the reader passed it:* the first write captured the old score, later writes skip `Capture`
  because `HAS_OLD` is already set, and the reader emits `oldScore`.
- *Deleted before the reader passed it:* the slot stays on the chain with `oldScore`.
- *Written after the reader passed it:* the value was already emitted.

Members added after the open get `id > limit` and are never emitted. A member deleted and added again also gets a new slot
with a new id, so the reader still sees the old slot with the old score. Freed slots are reused only with new ids above
`limit`, so the reader never mistakes a reused slot for a boundary member.

**Writer cost under an open view:** O(1) extra per write (one `Pending` test and at most one score copy). No allocation:
`oldScore` is preallocated with the segment.

## 4. Integration with the CPR state machine

The view replaces the copy in both places where Garnet preserves version v. Each heap object has a serialization phase;
three new phases cover views.

| Phase | Meaning |
| --- | --- |
| `VIEW_OPEN` | A CopyUpdate superseded O and opened a view; no flush has read it yet. |
| `VIEW_FLUSHING` | A flush opened a view of a **live** O (not yet superseded) and is reading it. |
| `VIEW_FLUSHING_SUPERSEDED` | A flush is reading the view, and O has been superseded meanwhile. |

**Algorithm 3 (views in Garnet).**

```
CopyUpdate(O):                                    // replaces Algorithm 1
  O' ← ShallowClone(O)                            // the clone shares the member store
  if checkpoint in progress and O belongs to v:
      if O.phase = REST and OpenView(O) succeeds:
          register O with the checkpoint;  O.phase ← VIEW_OPEN          // O(1), no copy
      elif O.phase = VIEW_FLUSHING:
          O.phase ← VIEW_FLUSHING_SUPERSEDED                            // do not wait for the flush
      elif O.phase ∈ {VIEW_OPEN, VIEW_FLUSHING_SUPERSEDED, SERIALIZED}:
          (nothing to do)
      else: fall back to Algorithm 1               // e.g. the set has member TTLs
  apply the update to O'                          // writes go through the member store → Capture

Flush(O):
  if O.phase = REST and checkpoint in progress and OpenView(O) succeeds:
      O.phase ← VIEW_FLUSHING;  FlushFromView(O)
  elif O.phase = VIEW_OPEN:
      O.phase ← VIEW_FLUSHING_SUPERSEDED;  FlushFromView(O)
  elif O.phase = SERIALIZED:  write O.bytes
  …                                               // other phases as in Algorithm 1

FlushFromView(O):
  bytes ← header(O) ‖ count ‖ ReadBatch(…) ‖ … until done   // into pooled 64 KB chunks
  CloseView
  if O.phase = VIEW_FLUSHING:  O.phase ← REST                // O still live: nothing to keep
  else:                         O.bytes ← bytes; O.phase ← SERIALIZED  // superseded: keep for a second flush of the same checkpoint
  write bytes

EndCheckpoint():                                  // after the snapshot flush has completed, or on abort
  for each registered O:  close an unread view (VIEW_OPEN → SERIALIZED, writes null);  release kept bytes
```

**Pooled serialization.** `FlushFromView` and the fallback path write into a chain of 64 KB chunks that are returned to a
pool afterwards, instead of a MemoryStream followed by `ToArray()`. No buffer of the size of the set is allocated, so a
checkpoint no longer puts arrays of tens of MB into the large-object heap.

## 5. Running example

One sorted set `S` with four members. A checkpoint v → v+1 starts at t0. The snapshot writer reads in batches of
**B = 2** (128 in the implementation). Notation: `m:score`, ids in brackets.

Figure: `figures/running_example.pdf` (made by `figures/make_running_example.py`) draws the member chain at t1, t2–t4, t5, t6–t7 and t8.
`figures/running_example_compare.pdf` (`make_running_example_compare.py`) puts the same requests on two timelines side by
side, Garnet and snapshot views: one row per request (waiting / executing) plus the snapshot writer. The time axis is schematic.

Initial state (version v): `a:1 [1]`, `b:2 [2]`, `c:3 [3]`, `d:4 [4]`, `lastId = 4`. The snapshot must contain exactly
`{a:1, b:2, c:3, d:4}`.

| t | Event | Garnet (Algorithm 1) | Snapshot views (Algorithms 2, 3) |
| --- | --- | --- | --- |
| t0 | Checkpoint starts (v → v+1) | — | — |
| t1 | `ZINCRBY S 10 b` (first write to S in v+1) | CopyUpdate serializes all of S (4 members here; 10^6 → ~100 ms) under the record lock. The request waits for it, and so does every request on S that arrives meanwhile. Then `b:12`. | CopyUpdate opens a view: `limit = 4`, `count = 4`, `cursor = a` (O(1), ~2.5 µs). S → `VIEW_OPEN`. `b` is pending → `b.old = 2`, then `b:12`. |
| t2 | `ZADD S 5 e` | `e:5` | New slot `e [5]`, appended. 5 > `limit`: not part of the view. |
| t3 | `ZREM S c` | `c` removed | `c` is pending → `c.old = 3`; removed from `live`; the slot stays on the chain (not LIVE). |
| t4 | `ZADD S 7 c` | `c:7` | `c` is not in `live` → new slot `c [6]`. The old slot `c [3]` (old 3) is untouched. |
| t5 | Writer reads a batch | Writes the bytes saved at t1 (no further work). | Reads `a [1]` → `a:1`; `b [2]` has an old score → `b:2`, flag cleared. `cursor = c [3]`. |
| t6 | `ZINCRBY S 1 a` | `a:2` | `a [1]` is behind the cursor (1 < 3): not pending, no capture. `a:2`. |
| t7 | `ZINCRBY S 1 d` | `d:5` | `d [4]` is pending (3 ≤ 4 ≤ 4) → `d.old = 4`, then `d:5`. |
| t8 | Writer reads a batch | — | `c [3]` (not LIVE, old 3) → `c:3`, slot freed. `d [4]` → `d:4`. Next is `e [5]`, id > `limit` → done. 4 members, as `count` says. View closed, S → `SERIALIZED` (bytes kept for a second flush of the same checkpoint). |

**Result.** Both write the snapshot `{a:1, b:2, c:3, d:4}`, and both end with the live set `{a:2, b:12, c:7, d:5, e:5}`.
What differs is where the work happens:

| | Garnet | Snapshot views |
| --- | --- | --- |
| Work in the request at t1 | Θ(n) serialization under the record lock | O(1) view open |
| Requests on S during the copy | Wait | Proceed (t2–t7) |
| Extra cost per write while the view is open | — | O(1): at most one score copy (t1, t3, t7); none for members the reader has passed (t6) or new members (t2, t4) |
| Who does the Θ(n) work | The request thread | The snapshot writer, in batches of B; writers get the gate between batches |
| Extra memory | A byte array of the whole set (+ a second one from `ToArray`) | One old score per changed boundary member (preallocated); deleted boundary members until the reader passes them |
| Snapshot format / recovery | — | Unchanged |

The same example covers the other order. If the snapshot writer reaches S first (S still live), it opens the view itself
(`VIEW_FLUSHING`). A CopyUpdate that arrives while it reads only marks S `VIEW_FLUSHING_SUPERSEDED` and proceeds. In Garnet it
would spin until the flush finished.

## 6. Numbers to cite with the example (cygnus, 20 sets × 10^6 members)

- View open: ~2.5 µs, vs. tens to hundreds of ms to serialize one 10^6-member set (`CHANGES_SUMMARY.md` §1, §3.2).
- Throughput during checkpoints, as a share of normal (`figures/gc2_throughput_during_ckpt`):
  - Garnet: 31–52%;
  - views + pooling: 79–102%;
  - 128 clients, 5% writes: 33% vs. 94%.
- Whole-run throughput, 5% writes, 128 clients, checkpoint every 5 s (`figures/interval_throughput`; the views + deltas
  configuration, which shares this mechanism): Garnet 1.50 M ops/s vs. 1.77 M ops/s, the same as with no checkpoint.

## 7. Scope and limits (state in the paper)

- One view per store at a time; one checkpoint at a time per set.
- Sets with member TTLs fall back to Algorithm 1: the expiration structures are shared with clones and not covered by the view.
- The view covers the member → score map, which is all the snapshot format needs; the score tree is shared and is not read.
- Remaining stalls of more than 100 ms during and outside checkpoints come from .NET GC pauses: the heap holds tens of
  millions of member objects. Garnet has them too (`CHANGES_SUMMARY.md` §4.7).
