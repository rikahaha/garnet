#!/usr/bin/env python3
"""Scenario C of correctness_check.py at paper scale: 20 sets x 1,000,000 members, -m 32g.

One client writes through three checkpoints (no AOF); 2,000 more writes follow the last one, then the server is killed with
SIGKILL and restarted with --recover. CPR recovers a prefix of the single session's operations, so every recovered set must
equal its state after its own first k_s operations, and the k_s must all come from one global prefix k. We additionally
require k to lie in the write interval of the last checkpoint (from BGSAVE to completion). Each set is compared by member
count and a commutative 64-bit hash over (member, score), so a wrong score is caught even when the count is right.

Usage: recovery_1m.py OUTDIR [configs=baseline,viewpooled] [seeds=7,8,9] [members=1000000] [sets=20] [mem=32g]
  baseline = Original (both switches 0); viewpooled = View + Pooling (GARNET_SORTEDSET_MEMBER_CHECKPOINT=1,
  TSAVORITE_SERIALIZE_POOLED=1). GARNET_BIN / GARNET_NUMA as in correctness_check.py; CLIENT is this process.
Writes OUTDIR/<config>_s<seed>/{trial.json,client.log,work/server.log} and OUTDIR/summary.csv.
The op mix, the model and the prefix search are copied unchanged from correctness_check.scenario_c.
"""
import csv, hashlib, heapq, json, os, random, shlex, shutil, signal, socket, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
LOCAL = ["/usr/local/share/dotnet/dotnet", os.path.join(HERE, "../../main/GarnetServer/bin/Release/net10.0/GarnetServer.dll")]
SERVER_CMD = shlex.split(os.environ.get("GARNET_NUMA", "")) + ([os.environ["GARNET_BIN"]] if os.environ.get("GARNET_BIN") else LOCAL)
PORT = int(os.environ.get("PORT", "6397"))
CONFIGS = {"baseline": ("0", "0"), "viewpooled": ("1", "1")}
M64 = 1 << 64


def enc(*args):
    out = [b"*%d\r\n" % len(args)]
    for a in args:
        a = a if isinstance(a, bytes) else str(a).encode()
        out.append(b"$%d\r\n%s\r\n" % (len(a), a))
    return b"".join(out)


class Conn:
    def __init__(self):
        self.s = socket.create_connection(("127.0.0.1", PORT))
        self.f = self.s.makefile("rb", buffering=1 << 20)
    def send(self, data): self.s.sendall(data)
    def read(self):
        line = self.f.readline()
        t, rest = line[:1], line[1:-2]
        if t in b"+-:":
            if t == b"-": raise RuntimeError(rest.decode())
            return rest
        if t == b"$":
            n = int(rest)
            return None if n < 0 else self.f.read(n + 2)[:-2]
        if t == b"*":
            return [self.read() for _ in range(max(int(rest), 0))]
        raise RuntimeError(f"bad reply {line!r}")
    def cmd(self, *a): self.send(enc(*a)); return self.read()


def member_hash(member, score):
    return int.from_bytes(hashlib.sha1(member + b"\0" + repr(float(score)).encode()).digest()[:8], "little")


def set_hash(c, s):
    items = c.cmd("ZRANGE", f"z{s}", 0, -1, "WITHSCORES")
    return len(items) // 2, sum(member_hash(items[i], items[i + 1]) for i in range(0, len(items), 2)) % M64


def trial(outdir, cfg, seed, sets, members, mem, log):
    work = os.path.join(outdir, "work")
    shutil.rmtree(work, ignore_errors=True); os.makedirs(work)
    member_sw, pooled_sw = CONFIGS[cfg]
    env = {**os.environ, "DOTNET_ROOT": "/usr/local/share/dotnet",
           "GARNET_SORTEDSET_MEMBER_CHECKPOINT": member_sw, "TSAVORITE_SERIALIZE_POOLED": pooled_sw}

    def start(extra):
        f = open(f"{work}/server.log", "a")
        p = subprocess.Popen([*SERVER_CMD, "--port", str(PORT), "--checkpointdir", f"{work}/ckpt", "--device-type", "RandomAccess",
                              "--logger-level", "Information", "-m", mem, "-i", "64m", *extra], stdout=f, stderr=subprocess.STDOUT, env=env)
        t0 = time.time()
        while time.time() - t0 < 900:
            if p.poll() is not None: raise RuntimeError(f"server exited with {p.returncode}")
            try: c = Conn(); c.cmd("PING"); return p, c, time.time() - t0
            except OSError: time.sleep(0.2)
        raise RuntimeError("server did not answer PING within 900 s")

    def kill(p): p.send_signal(signal.SIGKILL); p.wait()

    res = {"config": cfg, "seed": seed, "sets": sets, "members": members, "mem": mem,
           "member_switch": member_sw, "pooled_switch": pooled_sw, "server_cmd": SERVER_CMD}
    p, c, _ = start([])
    try:
        t = time.time()
        for s in range(sets):
            for b in range(0, members, 1000):
                args = []
                for i in range(b, min(b + 1000, members)): args += [i, f"m{i}"]
                c.send(enc("ZADD", f"z{s}", *args))
            for b in range(0, members, 1000): c.read()
        res["initial_counts"] = [int(c.cmd("ZCARD", f"z{s}")) for s in range(sets)]
        log(f"loaded in {time.time() - t:.0f} s; initial ZCARD min {min(res['initial_counts'])} max {max(res['initial_counts'])}")
        if any(n != members for n in res["initial_counts"]):
            raise RuntimeError("a set does not hold the expected number of members before the writes")

        t = time.time()
        model = [{f"m{i}".encode(): float(i) for i in range(members)} for _ in range(sets)]
        heaps = [[(float(i), f"m{i}".encode()) for i in range(members)] for _ in range(sets)]   # already a valid min-heap
        hashes = [sum(member_hash(m, v) for m, v in model[s].items()) % M64 for s in range(sets)]
        history = [[(-1, hashes[s], len(model[s]))] for s in range(sets)]
        log(f"model built in {time.time() - t:.0f} s")
        rng = random.Random(seed)
        op_sets = []
        n = 0

        def put(s, m, v):
            old = model[s].get(m)
            if old is not None: hashes[s] = (hashes[s] - member_hash(m, old)) % M64
            model[s][m] = v; hashes[s] = (hashes[s] + member_hash(m, v)) % M64
            heapq.heappush(heaps[s], (v, m))

        def drop(s, m):
            old = model[s].pop(m, None)
            if old is not None: hashes[s] = (hashes[s] - member_hash(m, old)) % M64

        def op():
            nonlocal n
            s = rng.randrange(sets); r = rng.random(); m = f"m{rng.randrange(members)}".encode()
            if r < 0.35:
                new = f"n{n}".encode(); c.cmd("ZADD", f"z{s}", 10_000_000 + n, new); put(s, new, float(10_000_000 + n))
            elif r < 0.55:
                c.cmd("ZADD", f"z{s}", -n, m); put(s, m, float(-n))
            elif r < 0.70:
                got = float(c.cmd("ZINCRBY", f"z{s}", 1, m)); put(s, m, model[s].get(m, 0.0) + 1)
                assert got == model[s][m], (got, model[s][m])
            elif r < 0.995:
                c.cmd("ZREM", f"z{s}", m); drop(s, m)
            else:
                got = c.cmd("ZPOPMIN", f"z{s}")
                while heaps[s] and model[s].get(heaps[s][0][1]) != heaps[s][0][0]: heapq.heappop(heaps[s])
                want = heapq.heappop(heaps[s])[1] if heaps[s] else None
                assert (got[0] if got else None) == want, (got, want)
                if want is not None: drop(s, want)
            history[s].append((n, hashes[s], len(model[s])))
            op_sets.append(s)
            n += 1

        ctl = Conn()
        saves, durations = [], []
        for _ in range(3):
            t = time.time() + 1.2                        # LASTSAVE has second resolution
            while time.time() < t: op()
            last = ctl.cmd("LASTSAVE")
            ctl.cmd("BGSAVE")
            start_n, t0 = n, time.time()
            while ctl.cmd("LASTSAVE") == last:
                for _ in range(100): op()
            saves.append((start_n, n)); durations.append(round(time.time() - t0, 3))
            log(f"checkpoint {len(saves)}: ops {start_n}..{n}, {durations[-1]} s")
        for _ in range(2000): op()                       # not checkpointed
        res.update(total_ops=n, checkpoint_intervals=saves, checkpoint_seconds=durations)
        kill(p); p = None
        res["ckpt_dir_bytes"] = sum(os.path.getsize(os.path.join(dp, f)) for dp, _, fs in os.walk(f"{work}/ckpt") for f in fs)

        p, c, rec_s = start(["--recover"])
        res["recover_to_ping_s"] = round(rec_s, 1)
        recovered = [set_hash(c, s) for s in range(sets)]
        kill(p); p = None
        res["recovered_counts"] = [r[0] for r in recovered]
        res["recovered_hashes"] = [f"{r[1]:016x}" for r in recovered]
        log(f"recovered in {rec_s:.0f} s; counts min {min(res['recovered_counts'])} max {max(res['recovered_counts'])}")

        cand = []
        for s in range(sets):
            js = {j for j, (_, h, cnt) in enumerate(history[s]) if (cnt, h) == recovered[s]}
            if not js: log(f"  z{s}: recovered state (count {recovered[s][0]}) matches no prefix of its {len(history[s]) - 1} operations")
            cand.append(js)
        res["per_set_matching_prefixes"] = [len(js) for js in cand]
        ks = []
        if all(cand):
            counts = [0] * sets
            for k in range(n + 1):
                if all(counts[s] in cand[s] for s in range(sets)): ks.append(k)
                if k < n: counts[op_sets[k]] += 1
        lo, hi = saves[-1]
        res["global_prefixes"] = ks[:20]
        res["prefix_in_last_checkpoint"] = bool(ks) and all(lo <= k <= hi for k in ks)
        res["verdict"] = "PASS" if res["prefix_in_last_checkpoint"] else "FAIL"
        log(f"global prefixes {ks[:3]}{'...' if len(ks) > 3 else ''}; last checkpoint interval {saves[-1]}; {res['verdict']}")
    except Exception as e:
        res["verdict"] = "ERROR"; res["error"] = repr(e)
        log(f"ERROR {e!r}")
        if p is not None: kill(p)
    return res


def main():
    out = sys.argv[1]
    kv = dict(a.split("=", 1) for a in sys.argv[2:])
    configs = kv.get("configs", "baseline,viewpooled").split(",")
    seeds = [int(x) for x in kv.get("seeds", "7,8,9").split(",")]
    sets, members, mem = int(kv.get("sets", 20)), int(kv.get("members", 1_000_000)), kv.get("mem", "32g")
    os.makedirs(out, exist_ok=True)
    rows = []
    for seed in seeds:                                   # seed is the outer loop, so drift is spread over both configs
        for cfg in configs:
            d = os.path.join(out, f"{cfg}_s{seed}")
            os.makedirs(d, exist_ok=True)
            with open(os.path.join(d, "client.log"), "w") as lf:
                def log(msg, lf=lf):
                    line = f"[{time.strftime('%H:%M:%S')}] {cfg} seed={seed} {msg}"
                    print(line, flush=True); lf.write(line + "\n"); lf.flush()
                r = trial(d, cfg, seed, sets, members, mem, log)
            shutil.rmtree(os.path.join(d, "work", "ckpt"), ignore_errors=True)   # keep server.log, drop the checkpoint files
            json.dump(r, open(os.path.join(d, "trial.json"), "w"), indent=1)
            rows.append(r)
            with open(os.path.join(out, "summary.csv"), "w", newline="") as f:
                w = csv.writer(f)
                w.writerow(["config", "seed", "verdict", "total_ops", "ckpt1", "ckpt2", "ckpt3", "matched_k", "recover_to_ping_s", "ckpt_dir_bytes", "error"])
                for x in rows:
                    iv = [f"{a}-{b}" for a, b in x.get("checkpoint_intervals", [])] + [""] * 3
                    w.writerow([x["config"], x["seed"], x["verdict"], x.get("total_ops", ""), *iv[:3],
                                " ".join(map(str, x.get("global_prefixes", []))), x.get("recover_to_ping_s", ""), x.get("ckpt_dir_bytes", ""), x.get("error", "")])
    sys.exit(0 if all(x["verdict"] == "PASS" for x in rows) else 1)


if __name__ == "__main__":
    main()
