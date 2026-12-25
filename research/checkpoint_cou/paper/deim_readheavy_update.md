# DEIM 草稿更新：读多写少负载与客户端数扫描

对应草稿 `DEIM2027_Garnet_Long_Paper.pdf`（8 页版本）。下面按章节给出替换或新增的英文段落，可以直接贴进原稿。
数据：`throughput/results_cygnus_readheavy`（16/64/128 个客户端、消融、平常开销）和 `throughput/results_cygnus_readheavy_scaling`（1/4/8/32 个客户端）。
图：`figures/paper1_readheavy_scaling.pdf`（建议作为新的 Figure 3）、`figures/paper1_readheavy.pdf`（时间线，可选）、`figures/paper1_readheavy_ablation.pdf`（可选）。

改动要点：
- 新实验是主要的吞吐结果之一：写 1% 时 checkpoint 期间原版只剩 6–42%（各客户端数的平均），视图 + 池化 96–101%；全程吞吐 +12.5–15.7%。
- 旧的 §6.5（b103b8d 修订版、每格 1 轮的扫描）建议整体替换成新的 §6.5。旧扫描里写 20–100% 的结果可以保留一句。
- 注意旧 §6.5 写的"1% 写、16 个客户端时原版只剩 1–5%"来自旧修订版的单轮运行；新数据（5 轮）是平均 20%，范围 2–44%。替换后这句要删掉，避免矛盾。
- 新实验的构建 = 9cf889d 的实现 + GC 采样（`ckpt-cou-measure`，dde7add，libs 只多了 GcTrace.cs 和一行启动调用），可以继续引用 9cf889d。
- 页数：新 §6.5 比旧的长约 1/3 页，加一个表。如果超页，可以删掉可选的时间线图，或者压缩 §6.2。

---

## 作者（标题下方，替换 "Rika Jiang"）

> Lijia Jiang, Hideyuki Kawashima
> Keio University, Fujisawa, Japan

（两人都写 Keio University。川岛老师的所属如果要写得更细，比如学部名，请按老师习惯的写法改。DEIM 投稿系统里通常也要登记共著者和邮箱，记得在系统里一起改。）

## Abstract（替换最后一句）

旧：
> A second workload varied the client count from 16 to 128 and the write fraction from 1% to 100%.

新：
> In a read-heavy workload with 1% writes and a checkpoint every 7 s, Garnet retained 6–42% of its reference throughput during checkpoints across 1 to 128 clients, while View + Pooling retained 96–101% and raised whole-run throughput by 12.5–15.7%.

## §5.1 Table 3（把 "Sweep" 一行替换成下面两行）

| Workload | Load | Configurations | Repetitions |
|---|---|---|---|
| Read-heavy | 1–128 clients, 1% or 5% writes | Original, combined | 5 trials per cell, 6 windows each |
| Read-heavy ablation | 128 clients, 1% or 5% writes | Pooling only, View | 5 trials per cell, 6 windows each |

（旧的 Sweep 行如果保留 20–100% 写的那一句，可以留着并注明 "1 trial per cell"。）

## §5.1（在 "The two windows in a trial share a server process and a reference rate." 之后新增一段）

> The read-heavy workload uses the same implementation with GC sampling added, the same machine and NUMA placement, 20 sets of one million members and a 32 GB log memory limit, so that no set is evicted. Each closed-loop client issues ZINCRBY with probability 1% or 5% and ZSCORE otherwise. A trial lasts 45 s and requests six checkpoints, 7 s apart, starting at 5 s. We vary the client count over 1, 4, 8, 16, 32, 64 and 128 and run five trials per configuration and condition. An ablation at 128 clients adds Pooling on the original capture path (pooling only) and View without pooling. Three trials, one Original and two pooling-only runs at 128 clients and 1% writes, contained a checkpoint that stalled for 50–457 s with no GC activity and an idle CPU while the system load average stayed high, which indicates a storage stall on the shared machine. We exclude these three trials. All of them used the original capture path, in which the flush serializes the object directly to the device writer.

## §6.5（整体替换）标题：Read-heavy workloads and client count

> Figure 3 reports the read-heavy workload. With 1% writes, Original retained on average 6–42% of its reference throughput during checkpoints, depending on the client count, and individual windows fell to 1%. View + Pooling retained 96–101% on average at every client count (Table 6). With 5% writes the means were 2–57% for Original and 96–103% for View + Pooling. Original lost the most with few clients: with one client it retained 8% (1% writes) and 2% (5% writes). A plausible explanation is that each client soon reaches a set that is being captured and blocks, and no other client can use the idle time; we did not trace this directly.
>
> Whole-run throughput rose by 12.5–15.7% at 1% writes across all seven client counts, and by 6.3–14.3% at 5% writes. At 128 clients and 1% writes, throughput over the 45 s trial was 1.56 million operations/s for Original and 1.78 million for View + Pooling. The per-trial shortfall measure from Section 6.1 accounts for the gain: with 1% writes, the six Original checkpoints displaced 4.9–5.9 s of reference-rate service per 45 s trial, compared with −0.08–0.40 s for View + Pooling (negative when window throughput exceeded the reference). The gain therefore depends on how often checkpoints run. With two checkpoints in 20 s and 50% writes (Section 6.1) the corresponding difference was 6.1%.
>
> Mean checkpoint duration was 0.95–1.62 s for Original and 1.10–1.63 s for View + Pooling. Averaged over windows, the maximum request latency per window fell from 142–571 ms to 6–85 ms.

Table 6（新增）. Read-heavy workload, five trials per cell. Window retention is the mean over 30 checkpoint windows; whole-run throughput is the mean over five 45 s trials (Original at 128 clients and 1% writes: four trials).

| Writes | Clients | Retention, Original | Retention, View + Pooling | Whole run, Original (10³ ops/s) | Whole run, View + Pooling (10³ ops/s) | Gain |
|---|---|---|---|---|---|---|
| 1% | 1 | 8% | 99% | 27 | 31 | +13.2% |
| 1% | 4 | 6% | 99% | 105 | 120 | +13.8% |
| 1% | 8 | 12% | 100% | 207 | 232 | +12.5% |
| 1% | 16 | 20% | 101% | 388 | 447 | +15.3% |
| 1% | 32 | 21% | 99% | 792 | 892 | +12.7% |
| 1% | 64 | 37% | 99% | 1,244 | 1,439 | +15.7% |
| 1% | 128 | 42% | 96% | 1,564 | 1,776 | +13.6% |
| 5% | 1 | 2% | 98% | 27 | 31 | +14.3% |
| 5% | 4 | 15% | 99% | 107 | 119 | +11.5% |
| 5% | 8 | 36% | 100% | 213 | 232 | +8.5% |
| 5% | 16 | 53% | 103% | 414 | 447 | +8.1% |
| 5% | 32 | 51% | 99% | 825 | 888 | +7.6% |
| 5% | 64 | 46% | 97% | 1,249 | 1,417 | +13.4% |
| 5% | 128 | 57% | 96% | 1,567 | 1,666 | +6.3% |

> **Ablation.** At 128 clients, pooling on the original capture path raised window retention from 42% to 60% (1% writes) and from 57% to 75% (5% writes). View alone retained 94% and 90%, but lengthened checkpoints to 2.27 s and 2.41 s. Adding pooling to the view kept retention at 96% and shortened checkpoints to 1.59 s and 1.63 s, close to Original (1.54 s and 1.44 s). The view therefore accounts for most of the retention, and pooling recovers most of the duration that the view's batched traversal adds. Whole-run throughput at 1% writes rose by 3.8% with pooling only, 6.3% with View and 13.6% with both.
>
> **Cost without checkpoints.** Without checkpoints, member mode reached 99.7% and 98.1% of Original's throughput at 128 and 256 clients with 1% writes, and 101.3% and 100.2% with 5% writes (three 20 s trials each). The member-store gate and metadata therefore cost little under read-heavy load. Under 50% writes the corresponding cost was 3–6%.
>
> **Interference on the shared machine.** Another user's jobs overlapped six of the 104 trials of the first read-heavy campaign with more than ten busy cores. Excluding these trials changes none of the comparisons above, so we keep them. No trial of the 1–32-client campaign overlapped such load.

Figure 3（替换图和图注）. `figures/paper1_readheavy_scaling.pdf`

> **Figure 3.** Read-heavy workload against the client count (log scale), 1% writes (left) and 5% writes (right). Top: whole-run throughput over 45 s with six checkpoints; whiskers show the minimum and maximum over five trials. Middle: whole-run gain of View + Pooling over Original. Bottom: throughput during checkpoints as a percentage of the run's reference; points are means over 30 windows and whiskers their minimum and maximum. The dotted line marks the reference rate.

可选的一句（保留旧扫描中写多的结果时）：

> An earlier single-trial sweep at revision b103b8d with 20–100% writes showed the same ordering: at 128 clients and 50% writes, Original retained 25–41% and View + Pooling 91–105% of the run's reference.

## §7.2（修改）

把
> Three repetitions support descriptive comparisons at the chosen settings.

改成
> Three repetitions in the matched experiment and five in the read-heavy workload support descriptive comparisons at the chosen settings.

把 "saturated throughput as separate quantities" 那句的 "saturated throughput" 删掉（平常开销已经测了），或改为：
> They leave durable output size and restore latency of the pooled path as separate quantities for a controlled comparison.

## §8 Conclusion（替换第二句）

> In the one-million-member experiment, View + Pooling kept 96.4% of the foreground reference rate during checkpoints, compared with 39.7% for Original. In a read-heavy workload with a checkpoint every 7 s, it kept 96–101% at 1 to 128 clients and raised whole-run throughput by 12.5–15.7%, at a cost below 2% when no checkpoint runs.
