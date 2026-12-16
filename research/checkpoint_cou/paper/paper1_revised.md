# Reducing Checkpoint Interference for Large Sorted Sets in Garnet

Design, algorithm, and evaluation

## 概要

本研究では、Garnet のスナップショット・チェックポイント中に、大規模な SortedSet への更新要求が受ける影響を軽減します。元の実装では、旧バージョンを保護する必要がある CopyUpdate の経路で、1 メンバーのスコア更新でも、要求処理スレッドが集合全体のシリアライズを先に行う場合があります。ここで要求が待つのは旧状態のシリアライズであり、チェックポイント全体のディスク書き込みではありません。

提案手法はメンバー単位のスナップショットビューと、シリアライズ用バッファのプーリングを組み合わせます。ビューを開いた時点の最大メンバー ID、件数、読み取りカーソルを記録し、読み取り前のメンバーが初めて変更・削除された場合にだけ旧スコアを保存します。例えば、チェックポイント時点で b が 2 点で、その後 12 点になっても、チェックポイントには 2 点が入ります。削除後に同じ名前で再挿入されたメンバーには新しい ID が付くため、旧ビューには入りません。

集合全体のシリアライズはバックグラウンドで行い、出力には再利用可能な 64 KiB のバッファを用います。再利用するのはバッファのメモリであり、前回のチェックポイントに含まれるデータではありません。出力は従来と同じ全量イメージで、差分チェックポイントとは異なります。評価では、チェックポイント中のスループットとレイテンシを元の実装と比較し、ビューのみの構成とビュー＋プーリングの構成を比べることで、プーリングの追加効果を確認します。チェックポイント中のスループットは、元の実装では平常時の 32〜40% に下がるのに対し、ビュー＋プーリングでは 96% を保ちます。その代わり、チェックポイント自体の所要時間は長くなります。

## 1. Motivation and scope

Garnet's CPR-inspired checkpoint protocol determines which version of the database is included in a snapshot. We retain that protocol. Our optimization concerns a separate question: how to preserve and encode a large SortedSet that the snapshot has selected while foreground requests continue to mutate the live object. See Garnet paper, §5.1.

In the original update-first path, a CopyUpdate creates a shallow clone that shares the underlying member structures with the old object. To prevent subsequent mutations from changing the checkpointed state, the request thread serializes the old object before updating the shared structures. If the flush has already begun encoding the object, the request may instead wait for that serialization to finish. In either case, the wait discussed here is for protecting the old object, not for completion of the checkpoint's disk I/O. See Baseline CopyUpdate.

Our design replaces foreground full-object serialization with member-level old-value capture on the eligible view path. The flush worker still serializes every member in the old object. Pooling reduces allocation in that background encoding path without reusing any previously encoded member content.

## 2. Algorithms

Algorithms 1 and 2 compare the same checkpoint-sensitive CopyUpdate and flush paths. Algorithm 3 separates the member-store rules from the object serialization state machine. The pseudocode omits low-level compare-and-swap loops and reference-count operations unless they affect the illustrated path. In the implementation, the reader takes the member-store gate once per batch of 128 members and lets a waiting writer go first, so a foreground update waits for at most one batch copy.

### Algorithms 1 and 2. Checkpoint-sensitive object paths

Blue text marks the View + Pooling additions and changes. The foreground holds the record lock on the original capture path. In the view path, the foreground and background still synchronize at the member-store gate.

（表は現在の Google Doc のまま。変更なし）

Source code: Original object serialization, View-based CopyUpdate, and pooled encoding.

The optimized foreground path does not wait for the worker to encode the full set, although readers and writers still synchronize at the member-store gate. This path excludes objects with member-expiration metadata. See View-based CopyUpdate and Pooled serialization buffers.

### Algorithm 3. Member store — preserve unread boundary members

（擬似コードは現在の Google Doc のまま。変更なし）

Storage slots can be reused, but every insertion receives a new logical ID. The live score-ordered tree is unchanged. The full snapshot format for eligible objects is also unchanged. See Member-store implementation and Snapshot view encoder.

## 3. Running example

（本文・図 1・図 2 は現在の Google Doc のまま。変更なし）

## 4. Correctness and design trade-offs

The invariant is that every boundary member not yet copied by the worker remains reachable by the view with its boundary score. An unchanged member still holds that score. On a first mutation, the writer saves it before updating or removing the member under the same gate used by the reader. Once copied, the batch is independent of later score updates. Finally, the ID limit excludes every insertion after the cut, including a reinsertion under an existing name. These rules preserve the checkpoint's member set and scores without requiring foreground encoding of the whole object.

The output size and background full traversal remain proportional to the set size. The trade-off is additional member metadata, temporary retention of deleted slots, synchronization between writers and the batch reader, and a longer checkpoint: the worker reads the view in batches and yields to foreground writers, so encoding the set takes longer than the original single pass (§5.1). The expected benefit is lower interference with online updates, not lower checkpoint write volume or a shorter checkpoint. The example demonstrates the intended behavior, not an observed server trace.

A separate idea is to copy the previously encoded bytes of unchanged members into a new full image. That could avoid re-encoding those members but would still write a full image. View + Pooling does not implement this idea. A delta checkpoint instead writes changes and depends on a base image during recovery. It is outside the scope of this design.

## 5. Evaluation

We report the completed Cygnus runs. Cygnus has two Intel Xeon Gold 5418N sockets (24 cores and 48 hardware threads each), 247 GB of memory, and a PERC H355 SSD. The server runs on NUMA node 1 and the load generator on node 0. Garnet is a self-contained .NET 10 build of commit 9cf889d with an 8 GB log memory limit.

The matched comparison used 20 sorted sets with either 10⁵ or 10⁶ members each and 16 clients. Each client sends one command and waits for the reply (pipeline depth 1). Each command picks a set and an existing member uniformly at random and issues ZSCORE or ZINCRBY with equal probability, so 50% of the requests are writes. Each run lasts 20 s, with BGSAVE at 5 s and 12 s. Each configuration was run three times, yielding six checkpoint windows per configuration and set size. We compare original Garnet, views only, and views + pooling. The last two measure the added effect of pooling with views enabled. Out-of-checkpoint throughput is 431–446 K ops/s in all three configurations. See the matched-run summary.

### 5.1 Throughput during checkpoints

（図 3 は現在のまま）

Figure 3. Checkpoint-window throughput as a percentage of the same run's out-of-checkpoint throughput. Each bar is the mean of six ratios. Whiskers show their observed minimum and maximum, not confidence intervals.

Read the dotted 100% line as the same run's out-of-checkpoint rate. At 10⁵ members per set, the rounded means are 32% for original Garnet, 76% for views, and 96% for views + pooling. At 10⁶ members, they are 40%, 94%, and 96%. Views retain more throughput than the original in this workload. The added gain from pooling is larger at the smaller set size in these runs. The comparison does not isolate pooling without views.

The views make the checkpoint itself longer. At 10⁶ members per set, a checkpoint takes 664–861 ms in original Garnet, 1684–1860 ms with views, and 899–1975 ms with views + pooling. At 10⁵ members, the ranges are 115–367 ms, 170–622 ms, and 323–659 ms. The foreground runs closer to its normal rate during this longer window.

### 5.2 Tail and maximum request latency

（図 4 は現在のまま）

Figure 4. Checkpoint-window p99.9 latency (left) and maximum request latency (right), in milliseconds on logarithmic axes. Each point is one checkpoint window. The horizontal segment marks the median across the six windows. The p99.9 estimates use binned client histograms.

Read the two panels separately. The left panel shows how the high quantile changes across windows. The right panel shows each window's single slowest request. The view configurations have a lower median window-level p99.9 at both tested sizes, with the clearest separation at 10⁵ members. The window maxima remain variable, and some exceed 100 ms even with views or pooling. Lower typical tail latency across checkpoint windows does not imply that the longest stalls disappear.

At 10⁶ members, the p99.9 of original Garnet stays at 0.3–3 ms although its throughput drops to 40%. Each of the 16 clients is blocked roughly once per checkpoint, and these blocked requests are far fewer than 0.1% of the requests in the window. The stall appears in the maximum latency (140–384 ms) and in the throughput, not in the quantile.

### 5.3 Scope and limitations

The separate churn sweep compares original Garnet and views + pooling on 20 sets of 10⁶ members. The reported subset covers 16, 64, and 128 clients, 5%, 20%, and 50% writes, and six checkpoints in a 45 s run, with one run per point. Across these nine points, original Garnet retains 8–59% of its out-of-checkpoint throughput in individual checkpoint windows, and views + pooling 83–107%. The sweep does not add a views-only or pooling-only treatment to the matched comparison. See the churn-run summary.

The write operation in all runs is ZINCRBY on existing members. Insertions, deletions, and reinsertions, which the running example uses, are exercised by the correctness tests (§5.4) but not by the performance runs.

Out-of-checkpoint throughput was similar in the matched runs, but the load was not saturated: without checkpoints, throughput grows almost linearly from 117 K ops/s at 4 clients to 828 K ops/s at 32. Those runs do not establish the steady-state cost of the gate or member metadata under saturation. Stalls exceeding 100 ms also appeared outside checkpoint windows. The matched runs did not record GC events. Separate instrumented runs show that long stalls can coincide with .NET GC pauses, so timing alone does not attribute those stalls to the checkpoint. See the GC trace analysis.

### 5.4 Correctness validation

The member store and the view code are shared with our delta-checkpoint prototype, where we validated them. Unit tests randomly update, delete, and reinsert members before the view boundary, after it, and while the reader is running, and compare the recovered set member by member with the state at the boundary. A deliberately planted bug (ignoring saved old scores) makes these tests fail. End-to-end tests kill the server with SIGKILL during and between checkpoints (eight times during a checkpoint) and check that recovery yields a consistent state: the previous checkpoint or the one in progress. All existing SortedSet tests pass with the feature enabled.
