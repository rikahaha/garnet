#!/usr/bin/env python3
"""Experiments modelled on the Garnet paper's evaluation (VLDB 2026, Section 8), for baseline / snapshot views / delta.

  zaddrem   Paper Fig. 7a: Resp.bench --op ZADDREM over 1024 sorted sets, offline (batched, -b 1024) throughput while varying
            client threads, with and without a BGSAVE every 2 s. Each batch adds members and removes the same members (same
            seed), so the sets stay nearly empty: a small-object control that the changes cost nothing there.
  rounds    Our large-set workload with 6 checkpoints 7 s apart (BGSAVE at 5, 12, ..., 40 s of 45 s), uniform and Zipf(0.9):
            whether later checkpoints keep the low latency and small writes. Per checkpoint: duration, throughput, p99.9, max
            latency (throughput_analyze.py), and from the delta trace: distinct members changed, full or delta, bytes.
  scaling   Our large-set workload (20 sets x 1M members, ZSCORE/ZINCRBY 50/50, BGSAVE at 5 s and 12 s of 20 s) with more
            clients (16 / 64 / 128) and uniform vs Zipf(0.9) members, as the paper varies clients and uses Zipf(0.9).
  savetime  Paper Sec. 8.6: checkpoint time with no concurrent load: load 20 x 1M, SAVE, change 1% of the members of every
            set, SAVE again; checkpoint durations from the server trace, bytes written.

Environment: GARNET_BIN / BENCH_BIN / RB_BIN (Resp.bench) self-contained executables (default: local builds via dotnet),
GARNET_NUMA / CLIENT_NUMA command prefixes, MEM (log memory limit, default 32g), REPS (default 2).
  listcmp   Delta writes from the change list vs by scanning every member (and baseline, viewpooled): uniform load, 16 / 64 / 128
            clients, 6 checkpoints; phase timing (delta trace), server RSS and GC traces.
  churn     Checkpoint cost vs share of members changed between checkpoints (write share 1/5/20/50/100%), 16 clients.
Usage: paper_eval.py <out_dir> [zaddrem] [savetime] [rounds] [scaling] [listcmp] [churn]
"""
import csv, json, os, re, shlex, shutil, signal, socket, subprocess, sys, threading, time

HERE = os.path.dirname(os.path.abspath(__file__))
DOTNET = "/usr/local/share/dotnet/dotnet"
ROOT = os.path.join(HERE, "../../..")
LOCAL = {
    "GARNET_BIN": os.path.join(ROOT, "main/GarnetServer/bin/Release/net10.0/GarnetServer.dll"),
    "BENCH_BIN": os.path.join(HERE, "../throughput/bin/Release/net10.0/ThroughputBench.dll"),
    "RB_BIN": os.path.join(ROOT, "benchmark/Resp.benchmark/bin/Release/net10.0/Resp.benchmark.dll"),
}
PORT = 6402
MEM = os.environ.get("MEM", "32g")
REPS = int(os.environ.get("REPS", 2))
CONFIGS = {
    "baseline": {"GARNET_SORTEDSET_MEMBER_CHECKPOINT": "0", "TSAVORITE_SERIALIZE_POOLED": "0", "GARNET_SORTEDSET_DELTA": "0"},
    "viewpooled": {"GARNET_SORTEDSET_MEMBER_CHECKPOINT": "1", "TSAVORITE_SERIALIZE_POOLED": "1", "GARNET_SORTEDSET_DELTA": "0"},
    "delta": {"GARNET_SORTEDSET_MEMBER_CHECKPOINT": "1", "TSAVORITE_SERIALIZE_POOLED": "1", "GARNET_SORTEDSET_DELTA": "1",
              "GARNET_SORTEDSET_DELTA_LIST": "1"},
}
# Only for listcmp: deltas found by scanning every member (the implementation before the change list).
DELTA_SCAN = {**CONFIGS["delta"], "GARNET_SORTEDSET_DELTA_LIST": "0"}


def exe(name):
    path = os.environ.get(name)
    return [path] if path else [DOTNET, LOCAL[name]]


def numa(name):
    return shlex.split(os.environ.get(name, ""))


def resp(*args):
    return b"".join([b"*%d\r\n" % len(args)] + [b"$%d\r\n%s\r\n" % (len(str(a).encode()), str(a).encode()) for a in args])


class Conn:
    def __init__(self):
        self.s = socket.create_connection(("127.0.0.1", PORT))
        self.f = self.s.makefile("rb")

    def read(self):
        line = self.f.readline()
        if line[:1] == b"$":
            n = int(line[1:])
            return None if n < 0 else self.f.read(n + 2)[:-2]
        if line[:1] == b"-":
            raise RuntimeError(line.decode().strip())
        return line[1:].strip()

    def cmd(self, *a):
        self.s.sendall(resp(*a))
        return self.read()


class Server:
    def __init__(self, work, config, trace=True):
        shutil.rmtree(work, ignore_errors=True)
        os.makedirs(work)
        self.work = work
        self.trace = os.path.join(work, "trace.csv")
        self.delta = os.path.join(work, "delta.csv")
        env = {**os.environ, **CONFIGS[config], "DOTNET_ROOT": "/usr/local/share/dotnet"}
        if trace:
            env.update(TSAVORITE_COU_TRACE=self.trace, GARNET_DELTA_TRACE=self.delta)
        self.log = open(os.path.join(work, "server.log"), "w")
        self.p = subprocess.Popen([*numa("GARNET_NUMA"), *exe("GARNET_BIN"), "--port", str(PORT), "--checkpointdir", os.path.join(work, "ckpt"),
                                   "--device-type", "RandomAccess", "--logger-level", "Information", "-m", MEM, "-i", "64m"],
                                  stdout=self.log, stderr=subprocess.STDOUT, env=env)
        for _ in range(600):
            try:
                Conn().cmd("PING")
                return
            except OSError:
                time.sleep(0.1)
        raise RuntimeError("server did not start")

    def stop(self, keep_to=None):
        self.p.send_signal(signal.SIGKILL)
        self.p.wait()
        self.log.close()
        if keep_to:
            for name in ("trace.csv", "delta.csv", "server.log"):
                src = os.path.join(self.work, name)
                if os.path.exists(src):
                    shutil.copy(src, f"{keep_to}_{name}")
        shutil.rmtree(self.work, ignore_errors=True)

    def checkpoints(self):
        """(prepare unix ms, flushed unix ms) for each checkpoint in the trace (no trace file: no checkpoint was traced)."""
        if not os.path.exists(self.trace):
            return []
        marks = [(int(r["unix_ms"]), r["kind"]) for r in csv.DictReader(open(self.trace)) if r["kind"] in ("ckpt_prepare", "ckpt_flushed")]
        out, start = [], None
        for t, k in marks:
            if k == "ckpt_prepare":
                start = t
            elif start is not None:
                out.append((start, t))
                start = None
        return out


def save_and_wait(c):
    last = int(c.cmd("LASTSAVE"))
    while int(time.time()) <= last:
        time.sleep(0.05)
    c.cmd("BGSAVE")
    while int(c.cmd("LASTSAVE")) == last:
        time.sleep(0.02)


def zaddrem(out):
    threads = os.environ.get("RB_THREADS", "1,4,16,64")
    rows = []
    for rep in range(1, REPS + 1):
        for config in ("baseline", "delta"):
            for saving in (False, True):
                name = f"{out}/zaddrem_{config}_{'save' if saving else 'nosave'}_r{rep}"
                srv = Server(os.path.join(out, "work"), config)
                stop = threading.Event()

                def saver():
                    c = Conn()
                    while not stop.wait(2.0):
                        c.cmd("BGSAVE")
                th = threading.Thread(target=saver)
                if saving:
                    th.start()
                try:
                    res = subprocess.run([*numa("CLIENT_NUMA"), *exe("RB_BIN"), "--port", str(PORT), "--op", "ZADDREM", "--dbsize", "1024",
                                          "-t", threads, "-b", "1024", "--runtime", "10"], capture_output=True, text=True, check=True)
                finally:
                    stop.set()
                    if th.is_alive():
                        th.join()
                    try:
                        n_ckpt = len(srv.checkpoints())
                    finally:
                        srv.stop(keep_to=name)
                open(f"{name}.txt", "w").write(res.stdout)
                for t, ops in re.findall(r"Num threads: (\d+)\n.*?\[Throughput\]: ([\d,.]+) ops/sec", res.stdout, re.S):
                    rows.append((config, saving, rep, int(t), float(ops.replace(",", "")) / 1e6, n_ckpt))
                    print(f"zaddrem {config:8s} save={saving!s:5s} r{rep} threads={t:>3}: {rows[-1][4]:.2f} Mops/s ({n_ckpt} checkpoints)", flush=True)
    with open(f"{out}/zaddrem.csv", "w") as f:
        f.write("config,saving,rep,threads,mops,checkpoints\n")
        f.writelines(",".join(map(str, r)) + "\n" for r in rows)


def scaling(out):
    run = os.path.join(HERE, "../throughput/throughput_run.py")
    analyze = os.path.join(HERE, "../throughput/throughput_analyze.py")
    clients_list = os.environ.get("SCALING_CLIENTS", "16 64 128").split()
    for rep in range(1, REPS + 1):
        for dist in ("uniform", "zipf"):
            for clients in clients_list:
                for config in CONFIGS:
                    name = f"{out}/scaling_{config}_{dist}_c{clients}_r{rep}"
                    env = {**os.environ, **CONFIGS[config], "MEM": MEM}
                    args = ["members=1000000", "sets=20", f"clients={clients}", "pipeline=1", "readpct=50", "run=20", "saveat=5,12"]
                    if dist == "zipf":
                        args.append("zipf=0.9")
                    subprocess.run([sys.executable, "-I", run, name, *args], env=env, check=True, stderr=subprocess.DEVNULL)
                    subprocess.run([sys.executable, "-I", analyze, name], check=True)
                    sizes = {int(l.split()[1]) for l in open(f"{name}_sizes.txt")}
                    if sizes != {1000000}:
                        print(f"  WARNING {name}: set sizes at the end {sorted(sizes)}", flush=True)


def rounds(out):
    run = os.path.join(HERE, "../throughput/throughput_run.py")
    analyze = os.path.join(HERE, "../throughput/throughput_analyze.py")
    saves = [5 + 7 * i for i in range(6)]
    summary = []
    for rep in range(1, REPS + 1):
        for dist in ("uniform", "zipf"):
            for config in CONFIGS:
                name = f"{out}/rounds_{config}_{dist}_r{rep}"
                env = {**os.environ, **CONFIGS[config], "MEM": MEM}
                args = ["members=1000000", "sets=20", "clients=16", "pipeline=1", "readpct=50", f"run={saves[-1] + 5}",
                        "saveat=" + ",".join(map(str, saves))]
                if dist == "zipf":
                    args.append("zipf=0.9")
                subprocess.run([sys.executable, "-I", run, name, *args], env=env, check=True, stderr=subprocess.DEVNULL)
                subprocess.run([sys.executable, "-I", analyze, name], check=True)
                sizes = {int(l.split()[1]) for l in open(f"{name}_sizes.txt")}
                if sizes != {1000000}:
                    print(f"  WARNING {name}: set sizes at the end {sorted(sizes)}", flush=True)
                # Per checkpoint, from the delta trace (member mode only): rows written in each checkpoint window.
                if config == "baseline" or not os.path.exists(f"{name}_delta.csv"):
                    continue
                marks = [(int(r["unix_ms"]), r["kind"]) for r in csv.DictReader(open(f"{name}_trace.csv")) if r["kind"] in ("ckpt_prepare", "ckpt_flushed")]
                windows, start = [], None
                for t, k in marks:
                    if k == "ckpt_prepare":
                        start = t
                    elif start is not None:
                        windows.append((start, t))
                        start = None
                rows = [r for r in csv.DictReader(open(f"{name}_delta.csv")) if r["written"] != "inline_mainlog"]
                for i, (a, b) in enumerate(windows):
                    w = [r for r in rows if a <= int(r["unix_ms"]) <= b + 50]
                    changed = sum(int(r["changed"]) for r in w)
                    kinds = sorted({r["written"] for r in w})
                    written = sum(int(r["file_bytes"]) if r["written"].startswith("side_") else int(r["full_bytes"]) for r in w)
                    summary.append((config, dist, rep, i + 1, b - a, len(w), changed, "+".join(kinds), written))
                    print(f"  ckpt{i + 1}: {b - a} ms, {len(w)} sets, changed members {changed} ({changed / 2e5:.1f}%), "
                          f"{'+'.join(kinds)}, written {written / 1e6:.1f} MB", flush=True)
    with open(f"{out}/rounds.csv", "w") as f:
        f.write("config,dist,rep,ckpt,duration_ms,sets,changed_members,written_kind,written_bytes\n")
        f.writelines(",".join(map(str, r)) + "\n" for r in summary)


def listcmp(out):
    """Change list vs scan: uniform load, 16 / 64 / 128 clients, 6 checkpoints 7 s apart; phase timing, RSS and GC traces kept."""
    run = os.path.join(HERE, "../throughput/throughput_run.py")
    analyze = os.path.join(HERE, "../throughput/throughput_analyze.py")
    saves = [5 + 7 * i for i in range(6)]
    configs = {**CONFIGS, "delta_scan": DELTA_SCAN}
    for rep in range(1, REPS + 1):
        for clients in os.environ.get("LISTCMP_CLIENTS", "16 64 128").split():
            for config in os.environ.get("LISTCMP_CONFIGS", "baseline viewpooled delta_scan delta").split():
                name = f"{out}/listcmp_{config}_c{clients}_r{rep}"
                env = {**os.environ, **configs[config], "MEM": MEM}
                args = ["members=1000000", "sets=20", f"clients={clients}", "pipeline=1", "readpct=50", f"run={saves[-1] + 5}",
                        "saveat=" + ",".join(map(str, saves))]
                subprocess.run([sys.executable, "-I", run, name, *args], env=env, check=True, stderr=subprocess.DEVNULL)
                subprocess.run([sys.executable, "-I", analyze, name], check=True)
                sizes = {int(l.split()[1]) for l in open(f"{name}_sizes.txt")}
                if sizes != {1000000}:
                    print(f"  WARNING {name}: set sizes at the end {sorted(sizes)}", flush=True)


def interval(out):
    """Whole-run throughput vs checkpoint interval: 128 clients (INTERVAL_CLIENTS), uniform, write share 100 - INTERVAL_READPCT.
    Two warm-up checkpoints at 2 s and 6 s (after loading, delta first writes every set inline, then full chain files), then
    one every INTERVAL_LIST seconds (default 5 10 30; 0 = none after the warm-up) from 12 s to the end of the 100 s run.
    Throughput is measured over 12 s .. 100 s. One run per point (REPS repetitions)."""
    run = os.path.join(HERE, "../throughput/throughput_run.py")
    run_s, measure_from = 100, 12
    clients = os.environ.get("INTERVAL_CLIENTS", "128")
    rows = []
    for rep in range(1, REPS + 1):
        for readpct in os.environ.get("INTERVAL_READPCT", "95 50").split():
            for every in os.environ.get("INTERVAL_LIST", "0 5 10 30").split():
                for config in os.environ.get("INTERVAL_CONFIGS", "baseline delta").split():
                    every_s = int(every)
                    saves = [2, 6] + (list(range(measure_from, run_s - 1, every_s)) if every_s else [])
                    name = f"{out}/interval_{config}_c{clients}_read{readpct}_every{every}_r{rep}"
                    env = {**os.environ, **CONFIGS[config], "MEM": MEM}
                    args = ["members=1000000", "sets=20", f"clients={clients}", "pipeline=1", f"readpct={readpct}", f"run={run_s}",
                            "saveat=" + ",".join(map(str, saves))]
                    subprocess.run([sys.executable, "-I", run, name, *args], env=env, check=True, stderr=subprocess.DEVNULL)
                    d = json.load(open(f"{name}.json"))
                    tl, step = d["timeline"], d["timelineMs"]
                    a, b = int(measure_from * 1000 / step), int(run_s * 1000 / step)
                    kops = sum(tl[a:b]) / ((b - a) * step / 1000) / 1e3
                    marks = [(int(r["unix_ms"]), r["kind"]) for r in csv.DictReader(open(f"{name}_trace.csv"))
                             if r["kind"] in ("ckpt_prepare", "ckpt_flushed")] if os.path.exists(f"{name}_trace.csv") else []
                    lo = d["startUnixMs"] + measure_from * 1000
                    busy, start, n = 0, None, 0
                    for t, k in marks:
                        if k == "ckpt_prepare":
                            start = t
                        elif start is not None:
                            if start >= lo:
                                busy, n = busy + (t - start), n + 1
                            start = None
                    sizes = {int(l.split()[1]) for l in open(f"{name}_sizes.txt")}
                    if sizes != {1000000}:
                        print(f"  WARNING {name}: set sizes at the end {sorted(sizes)}", flush=True)
                    rows.append((config, clients, readpct, every, rep, kops, n, busy / 1000))
                    print(f"interval {config:8s} c{clients} write {100 - int(readpct)}% every {every:>2}s r{rep}: {kops:7.0f} kops/s "
                          f"({n} checkpoints, {busy / 1000:.1f} s of {run_s - measure_from} s in checkpoint)", flush=True)
    with open(f"{out}/interval.csv", "w") as f:
        f.write("config,clients,readpct,every_s,rep,kops,checkpoints,ckpt_s\n")
        f.writelines(",".join(map(str, r)) + "\n" for r in rows)


def churn(out):
    """Checkpoint cost vs the share of members changed between checkpoints: CHURN_CLIENTS clients (default 16), uniform,
    6 checkpoints 7 s apart; the write share (100 - readpct) sets how many members change. One run per point.
    CHURN_CONFIGS selects configurations (default baseline viewpooled delta); delta_prev = delta on GARNET_BIN_PREV."""
    run = os.path.join(HERE, "../throughput/throughput_run.py")
    analyze = os.path.join(HERE, "../throughput/throughput_analyze.py")
    saves = [5 + 7 * i for i in range(6)]
    for clients in os.environ.get("CHURN_CLIENTS", "16").split():
      for readpct in os.environ.get("CHURN_READPCT", "99 95 80 50 0").split():
        for config in os.environ.get("CHURN_CONFIGS", "baseline viewpooled delta").split():
            # 16 clients keep the original names (churn_<config>_read<pct>); other client counts add _c<n>.
            name = f"{out}/churn_{config}_read{readpct}" if clients == "16" else f"{out}/churn_{config}_c{clients}_read{readpct}"
            if config == "delta_prev":
                # The delta configuration on an earlier server build (GARNET_BIN_PREV), for before/after comparisons.
                env = {**os.environ, **CONFIGS["delta"], "MEM": MEM, "GARNET_BIN": os.environ["GARNET_BIN_PREV"]}
            else:
                env = {**os.environ, **CONFIGS[config], "MEM": MEM}
            args = ["members=1000000", "sets=20", f"clients={clients}", "pipeline=1", f"readpct={readpct}", f"run={saves[-1] + 5}",
                    "saveat=" + ",".join(map(str, saves))]
            subprocess.run([sys.executable, "-I", run, name, *args], env=env, check=True, stderr=subprocess.DEVNULL)
            subprocess.run([sys.executable, "-I", analyze, name], check=True)
            sizes = {int(l.split()[1]) for l in open(f"{name}_sizes.txt")}
            if sizes != {1000000}:
                print(f"  WARNING {name}: set sizes at the end {sorted(sizes)}", flush=True)


def recovery(out):
    """Recovery time with parallel chain loading: 20 sets x 1M members, 3 checkpoints under load (the last one's chains end in
    deltas), kill -9, time until the restarted server answers. Baseline once, delta with RECOVERY_THREADS_LIST loader threads
    (default 0 4 8 16), REPS repetitions; GC trace of each recovering server kept."""
    sys.path.insert(0, HERE)
    import recovery_time as rt
    rt.MEMBERS, rt.SETS = 1000000, 20
    rows = []
    for rep in range(1, REPS + 1):
        for threads in ["base"] + os.environ.get("RECOVERY_THREADS_LIST", "0 4 8 16").split():
            config = "baseline" if threads == "base" else "delta"
            gc = f"{out}/recovery_{config}_t{threads}_r{rep}_gc.csv"
            os.environ["GARNET_GC_TRACE"] = gc
            os.environ["GARNET_SORTEDSET_RECOVERY_THREADS"] = "0" if threads == "base" else threads
            secs, side, files = rt.run(config, 2)
            pause = 0.0
            if os.path.exists(gc):
                g = list(csv.DictReader(open(gc)))
                pause = float(g[-1]["pause_ms"]) if g else 0.0
            rows.append((config, threads, rep, secs, pause, side))
            print(f"recovery {config:8s} threads={threads:>4} r{rep}: {secs:.2f} s (GC pause {pause:.0f} ms, side store {side / 1e6:.0f} MB, "
                  f"files per set {sorted(files)})", flush=True)
    os.environ.pop("GARNET_GC_TRACE", None)
    with open(f"{out}/recovery.csv", "w") as f:
        f.write("config,threads,rep,recover_s,gc_pause_ms,side_bytes\n")
        f.writelines(",".join(map(str, r)) + "\n" for r in rows)


def savetime(out):
    rows = []
    for rep in range(1, REPS + 1):
        for config in CONFIGS:
            name = f"{out}/savetime_{config}_r{rep}"
            srv = Server(os.path.join(out, "work"), config)
            try:
                subprocess.run([*numa("CLIENT_NUMA"), *exe("BENCH_BIN"), f"port={PORT}", "sets=20", "members=1000000", "clients=1", "run=0",
                                "saveat="], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                c = Conn()
                save_and_wait(c)
                # Change 1% of the members of every set (distinct members, ZINCRBY), then save again.
                import random
                rng = random.Random(rep)
                for s in range(20):
                    members = rng.sample(range(1000000), 10000)
                    for b in range(0, len(members), 1000):
                        chunk = members[b:b + 1000]
                        c.s.sendall(b"".join(resp("ZINCRBY", f"z{s}", 1, f"m{m}") for m in chunk))
                        for _ in chunk:
                            c.read()
                save_and_wait(c)
                time.sleep(0.5)
                ck = srv.checkpoints()
                side = [r for r in csv.DictReader(open(srv.delta))] if os.path.exists(srv.delta) else []
                side_bytes = [sum(int(r["file_bytes"]) for r in side if r["written"] == k) for k in ("side_full", "side_delta")]
                sizes = {int(c.cmd("ZCARD", f"z{s}")) for s in range(20)}
            finally:
                srv.stop(keep_to=name)
            if len(ck) != 2 or sizes != {1000000}:
                raise RuntimeError(f"{name}: checkpoints {ck}, set sizes {sizes}")
            d = [b - a for a, b in ck]
            rows.append((config, rep, d[0], d[1], side_bytes[0], side_bytes[1]))
            print(f"savetime {config:10s} r{rep}: first {d[0]} ms, second (1% changed) {d[1]} ms; side store full {side_bytes[0] / 1e6:.0f} MB, "
                  f"delta {side_bytes[1] / 1e6:.1f} MB", flush=True)
    with open(f"{out}/savetime.csv", "w") as f:
        f.write("config,rep,first_ms,second_ms,side_full_bytes,side_delta_bytes\n")
        f.writelines(",".join(map(str, r)) + "\n" for r in rows)


if __name__ == "__main__":
    # A server left on the port by an earlier failed run would silently take this run's traffic.
    try:
        socket.create_connection(("127.0.0.1", PORT), timeout=1).close()
        sys.exit(f"port {PORT} is already in use")
    except OSError:
        pass
    out = os.path.abspath(sys.argv[1])
    os.makedirs(out, exist_ok=True)
    for what in sys.argv[2:] or ["zaddrem", "savetime", "rounds", "scaling"]:
        {"zaddrem": zaddrem, "scaling": scaling, "savetime": savetime, "rounds": rounds, "listcmp": listcmp, "churn": churn,
         "recovery": recovery, "interval": interval}[what](out)
    shutil.rmtree(os.path.join(out, "work"), ignore_errors=True)
