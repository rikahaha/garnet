# 论文用图：吞吐量

由 `make_throughput_figs.py` 生成（`python3 make_throughput_figs.py`），数据来自 `../delta/results_cygnus_churn_v2/`
（cygnus，GarnetServer `ckpt-delta` `b103b8d`，修正后版本；改动列表 + 10% 门槛）。PDF 的字体以 TrueType 嵌入，可直接用于 LaTeX。
配色：原版为灰色参照（斜线 / 虚线作为第二编码，黑白打印也能区分），两种方法用蓝、橙（已通过色盲区分度检查）。

## throughput_timeline.pdf

建议图注：Throughput over time with six snapshot checkpoints (shaded). 20 sorted sets of 1M members, 16 clients, 50% ZINCRBY /
50% ZSCORE on uniformly random members; throughput per 100 ms. Unmodified Garnet stalls at every checkpoint while whole sets are
serialized; with member views throughput stays at the normal level. The remaining drops to zero (member views at 32 s; views + deltas
at 6.7 s and 39.6 s; unmodified Garnet at 40 s) coincide with .NET GC pauses of the same length.

说明：
- 每个配置单次运行（`churn_<config>_read50`，`b103b8d`）。阴影是 trace 中 `ckpt_prepare` 到 `ckpt_flushed` 的区间。
- 与 GC 记录逐一核对（`*_gc.csv`）：视图 31.7 s 停 270 ms / GC 278 ms；增量 6.7–7.2 s 停 540 ms / GC 551 ms、39.6 s 停 180 ms / GC 190 ms；
  原版 40.1–41.0 s 停 960 ms / GC 912 ms。原版在 5、12、19 s 的停顿没有对应的 GC，是整体序列化造成的。
- 增量的第 1 次 checkpoint 写进快照，第 2 次建链（阴影较宽，约 2.5 s），第 3–6 次是差量（几十到几百毫秒，阴影很窄）。
- checkpoint 内外的尖峰下跌都与 GC 实际暂停吻合（见 `../delta/results_cygnus_listcmp/RESULTS.md`、`../delta/results_cygnus_gc/RESULTS.md`）。

## throughput_during_ckpt.pdf

建议图注：Throughput during checkpoints as a share of normal throughput, by write share and number of clients. Bars: mean of six
checkpoints; whiskers: minimum to maximum. Each checkpoint is measured from its start over its duration or 1 s, whichever is longer.

说明：
- "平时"= 第 0.5 秒到第一次 BGSAVE 之间的吞吐量；每次 checkpoint 从开始起取 max(时长, 1 s) 的窗口。设 1 s 下限，是因为改动很少时
  增量的 checkpoint 只有 20–100 ms，这么短的窗口测出的比例全是噪声（曾出现 100–169%）。因此图中数值与 RESULTS.md 表里按 checkpoint
  实际时长算的比例不完全相同（原版的值偏高，因为窗口包含了 checkpoint 结束后的恢复部分）。
- 每个点单次运行（6 次 checkpoint）。
- 64 / 128 个连接、写比例较高时，增量和视图偶尔低于 80%，对应 GC 暂停。

## gc2_*（2026-12-06，`make_gc2_figs.py`，数据 `../delta/results_cygnus_gc2`）

四种方式：原版、成员视图、增量（GC 改动前，`730b346`）、增量（当前）；每种设置只跑一次。

- `gc2_throughput_timeline`：128 个连接、写 50% 时，每 100 ms 的吞吐量；灰色区域是 checkpoint 进行中。
- `gc2_throughput_during_ckpt`：checkpoint 期间的吞吐量占平时的比例。按 16 / 128 个连接、写 5% / 50% 分组；
  柱高是 6 次 checkpoint 的平均值，竖线是最小到最大。统计窗口是每次 checkpoint 的实际时长，不足 1 秒按 1 秒算。
  `gc_tables.py` 的表格固定用 BGSAVE 之后 2 秒作窗口，所以两者对原版的数字不同。
- 当前版和 GC 改动前的差别在单次测量的波动范围内。几个版本都会出现吞吐量掉到 0 的 100 ms 窗口，对应 .NET GC 停顿，
  原因见 `../CHANGES_SUMMARY.md` 4.7 节。

## interval_throughput（2026-12-06，`make_interval_fig.py`，数据 `../delta/results_cygnus_interval`）

整体吞吐量随 checkpoint 间隔的变化。128 个连接，20 个集合 × 100 万成员，每次跑 100 秒。2 秒和 6 秒各做一次预热 checkpoint，
之后每隔 5 / 10 / 30 秒做一次（"none" 表示预热后不再做），统计 12～100 秒的平均吞吐量。每个点只跑一次。
写 5% 时，增量在所有间隔下都和不做 checkpoint 一样，原版在每 5 秒时掉 15%。写 50% 时，增量不做 checkpoint 的吞吐量本身就比原版低约 4%，
只有每 5 秒做一次时才超过原版。

## paper1_*（2026-12-10，`make_paper1_figs.py`，数据 `../throughput/results_cygnus`）

第一篇论文（视图 + 池化）用。三种配置：原版、只开视图、视图 + 池化。20 个集合 × 10 万或 100 万成员，16 个连接，读写各半，
每次跑 20 秒，在 5 秒和 12 秒各做一次 checkpoint，每种配置跑 3 次（共 6 次 checkpoint）。服务器没有跑满。

- `paper1_timeline`：100 万成员时每 100 ms 的吞吐量（每种配置取第 1 次运行）；灰色区域是 checkpoint。
  原版在 18.7 秒、视图在 16.7 秒的下降不在 checkpoint 期间，是 .NET GC 停顿。
- `paper1_during_ckpt`：checkpoint 期间的吞吐量占平时的比例。柱高是 6 次的平均，竖线是最小到最大。
- `paper1_latency`：checkpoint 期间的 p99.9 和最大延迟（对数坐标）；每个点是一次 checkpoint，横线是中位数。
  100 万成员时原版的 p99.9 只有约 0.4 ms：16 个连接每个只被挡一次，被挡的请求数太少，到不了 0.1%。这种停顿要看最大延迟。
  最大延迟里也混有和 checkpoint 无关的 GC 停顿（三种配置都有，最长约 0.1～0.4 秒）。

## paper1_fourway（2026-12-17，`make_paper1_fourway_fig.py`，数据 `../throughput/results_cygnus_extra_32g`）

四组对照：原版、只开池化、只开视图、视图 + 池化。20 个集合 × 100 万成员，16 个连接，读写各半，20 秒，5 秒和 12 秒各一次 checkpoint，
`-m 32g`（没有淘汰），每组 5 轮（10 次 checkpoint）。版本 `ckpt-cou-measure` `dde7add`（ckpt-cou 的算法 + GC 采样）。

- (a) checkpoint 期间吞吐占平时的比例：柱高是 10 次的平均，圆点是每次 checkpoint。
- (b) checkpoint 时长：同上。
- (c) 第一次 BGSAVE 之后的峰值 RSS：柱高是 5 轮的平均，圆点是每轮；白色带黑边的横线是 checkpoint 前的 RSS。
- (d) 一轮两次 checkpoint 期间的分配量：柱高是 5 轮的平均，圆点是每轮。

只开池化时仍有前台整集合序列化，吞吐只到 59%；视图是吞吐提升的主要来源，池化主要减少分配（约 1/8）和峰值内存。
只开池化用深灰实心表示（"原版 + 池化"），和原版的白底斜线靠明暗区分，没有再加新的色相。

## paper1_fourway_throughput（2026-12-18，`make_paper1_fourway_throughput_fig.py`，数据同 paper1_fourway）

- (a) 每 100 ms 的吞吐，5 轮的平均；灰色是每轮的 checkpoint 区间叠在一起，颜色越深表示越多轮在那个时刻做 checkpoint。
- (b) 20 秒的全程吞吐：圆点是每轮，黑色竖线是平均，括号里是相对原版的变化。横轴不从 0 开始（点图，不是柱状图）。

全程吞吐：原版 413.7、只开池化 421.2（+1.8%）、只开视图 429.5（+3.8%）、视图 + 池化 437.5（+5.7%）K ops/s。
这是 20 秒做 2 次 checkpoint 这个频率下的结果；checkpoint 越少，差距越小。视图 + 池化各轮之间也最稳定。

## paper1_readheavy（2026-12-24，`make_paper1_readheavy_fig.py`，数据：`throughput/results_cygnus_readheavy`）

读多写少负载：2000 万成员，写（ZINCRBY）占 1% 或 5%，其余是 ZSCORE；每轮 45 秒，从第 5 秒起每 7 秒一次 BGSAVE（共 6 次），`-m 32g`，每格 5 轮。
剔除了 3 轮 checkpoint 因磁盘 I/O 卡住 50–457 秒的运行（见该目录的 RESULTS.md）。

- (a) 写 1%、64 个客户端，每 100 ms 的吞吐（5 轮平均），灰色是 checkpoint 区间。原版每次 checkpoint 掉到接近 0，视图 + 池化基本不受影响。
- (b) 每次 checkpoint 期间的吞吐，占该轮平常吞吐的百分比。圆点是每次 checkpoint（每轮 6 次），黑线是平均，上方数字是"原版 → 视图 + 池化"。
- (c) 全程吞吐相对同一格原版平均的变化：圆点是每轮，黑线是平均。写 1% 时 +13.6–15.7%，写 5% 时 +6.3–13.4%。

## paper1_readheavy_ablation（2026-12-24，同上，128 个客户端）

- (a) checkpoint 期间的吞吐：原版 42/57%，只开池化 60/75%，只开视图 94/90%，视图 + 池化 96/96%（写 1% / 5%）。
- (b) checkpoint 时长：只开视图最长（2.3–2.4 秒），加上池化后缩短到 1.6 秒，和原版（1.4–1.5 秒）接近。

## paper1_readheavy_throughput（2026-12-24，`make_paper1_readheavy_throughput_fig.py`，数据同上，128 个客户端）

- (a) 写 1% 时四种配置每 100 ms 的吞吐（各配置所有轮的平均），灰色是 checkpoint 区间。
- (b) 45 秒的全程吞吐（M ops/s）：圆点是每轮，黑色竖线是平均，右边是平均和相对原版的变化。× 表示这一轮和其他用户占用超过 10 个核的时段重叠（仍计入平均，和 RESULTS.md 一致）。
  横轴不从 0 开始（点图，不是柱状图）。

全程吞吐（写 1%）：原版 1.56、只开池化 1.62（+3.8%）、只开视图 1.66（+6.3%）、视图 + 池化 1.78（+13.6%）M ops/s。
写 5% 时只开池化（−2.2%）和只开视图（+1.0%）的平均被 × 那一轮拉低；去掉 × 的轮次后分别约为 +2.7% 和 +4.7%，视图 + 池化约 +6.9%。

## paper1_readheavy_scaling（2026-12-24，`make_paper1_readheavy_scaling_fig.py`，数据：`throughput/results_cygnus_readheavy/main`）

横轴是客户端数（log2 刻度），原版 vs 视图 + 池化。左列写 1%，右列写 5%。客户端 1、4、8、32 的数据来自 `throughput/results_cygnus_readheavy_scaling`（2026-12-24 补跑，设置相同），16、64、128 来自 `results_cygnus_readheavy`。
- 上：45 秒（6 次 checkpoint）的全程吞吐，误差线是各轮的最小–最大值。
- 中：视图 + 池化相对原版的全程吞吐提升（两者平均之比）。写 1% 时各客户端数都在 12.5–15.7%；写 5% 时 6.3–14.3%，客户端少时更高。
- 下：checkpoint 期间的吞吐占平常的百分比（所有 checkpoint 的平均），误差线是各次 checkpoint 的最小–最大值。
