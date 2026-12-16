#!/usr/bin/env python3
"""Run one throughput benchmark: start Garnet, run ThroughputBench against it, stop Garnet, keep the results.

usage: throughput_run.py <out_prefix> [bench args, e.g. members=1000000 clients=16 pipeline=1 readpct=50 run=20 saveat=5,12]

Environment:
  GARNET_BIN    self-contained GarnetServer executable (default: local build via dotnet)
  GARNET_NUMA   command prefix for the server, e.g. "numactl --cpunodebind=1 --membind=1"
  BENCH_BIN     ThroughputBench executable (default: local build via dotnet)
  CLIENT_NUMA   command prefix for the benchmark client
  GARNET_SORTEDSET_MEMBER_CHECKPOINT, TSAVORITE_SERIALIZE_POOLED, GARNET_SORTEDSET_DELTA  passed through to the server
  MEM           log memory limit (-m), default 8g. Without --storage-tier Garnet evicts whole keys past it, so use a large value.
Writes <out_prefix>.json (benchmark output), <out_prefix>_trace.csv (server checkpoint trace), <out_prefix>_server.log,
<out_prefix>_delta.csv (sorted set side store writes), <out_prefix>_ckptbytes.txt (bytes of the last checkpoint's files) and
<out_prefix>_sizes.txt (ZCARD of every set at the end, to detect eviction), <out_prefix>_rss.txt (server RSS in KB at the end)
<out_prefix>_gc.csv (GC counts, total pause and allocated MB every 10 ms), <out_prefix>_gcevents.csv (each GC and runtime
suspension) and <out_prefix>_rsstl.csv (server RSS every 50 ms while the benchmark runs).
"""
import os, shlex, shutil, signal, socket, subprocess, sys, threading, time

HERE = os.path.dirname(os.path.abspath(__file__))
DOTNET = "/usr/local/share/dotnet/dotnet"
LOCAL_GARNET = os.path.join(HERE, "../../../main/GarnetServer/bin/Release/net10.0/GarnetServer.dll")
LOCAL_BENCH = os.path.join(HERE, "bin/Release/net10.0/ThroughputBench.dll")
PORT = 6398
WORK = os.path.join(HERE, "work")

def cmd(numa_env, bin_env, local):
    """Command prefix from numa_env, then the executable from bin_env or the local build run with dotnet."""
    return shlex.split(os.environ.get(numa_env, "")) + ([os.environ[bin_env]] if os.environ.get(bin_env) else [DOTNET, local])

def rss_kb(pid):
    """Resident set size of pid in KB: /proc on Linux (no process spawn), ps elsewhere."""
    try:
        with open(f"/proc/{pid}/status") as f:
            return next(int(line.split()[1]) for line in f if line.startswith("VmRSS:"))
    except FileNotFoundError:
        return int(subprocess.run(["ps", "-o", "rss=", "-p", str(pid)], capture_output=True, text=True).stdout.strip() or 0)

def sample_rss(pid, path, stop):
    """Write the server's RSS every 50 ms to path as unix_ms,rss_kb until stop is set."""
    with open(path, "w") as f:
        f.write("unix_ms,rss_kb\n")
        while not stop.is_set():
            try:
                f.write(f"{int(time.time() * 1000)},{rss_kb(pid)}\n")
            except (ValueError, StopIteration, ProcessLookupError):
                pass
            stop.wait(0.05)

def main():
    out = sys.argv[1]
    bench_args = [f"port={PORT}", *sys.argv[2:]]
    shutil.rmtree(WORK, ignore_errors=True); os.makedirs(WORK)
    trace = f"{WORK}/trace.csv"
    delta = f"{WORK}/delta.csv"
    gc = f"{WORK}/gc.csv"
    gcev = f"{WORK}/gcevents.csv"
    log = open(f"{WORK}/server.log", "w")
    server = subprocess.Popen([*cmd("GARNET_NUMA", "GARNET_BIN", LOCAL_GARNET), "--port", str(PORT), "--checkpointdir", f"{WORK}/ckpt",
                               "--device-type", "RandomAccess", "--logger-level", "Information", "-m", os.environ.get("MEM", "8g"), "-i", "64m"],
                              stdout=log, stderr=subprocess.STDOUT,
                              env={**os.environ, "DOTNET_ROOT": "/usr/local/share/dotnet", "TSAVORITE_COU_TRACE": trace, "GARNET_DELTA_TRACE": delta, "GARNET_GC_TRACE": gc, "GARNET_GC_EVENTS": gcev})
    try:
        for _ in range(600):
            try: socket.create_connection(("127.0.0.1", PORT)).close(); break
            except OSError: time.sleep(0.1)
        stop = threading.Event()
        sampler = threading.Thread(target=sample_rss, args=(server.pid, f"{WORK}/rsstl.csv", stop), daemon=True)
        sampler.start()
        try:
            with open(f"{out}.json", "w") as f:
                subprocess.run([*cmd("CLIENT_NUMA", "BENCH_BIN", LOCAL_BENCH), *bench_args], stdout=f, check=True)
        finally:
            stop.set(); sampler.join()
        # Server memory at the end (resident set, KB), to compare the bookkeeping cost of the configurations.
        rss = subprocess.run(["ps", "-o", "rss=", "-p", str(server.pid)], capture_output=True, text=True).stdout.strip()
        open(f"{out}_rss.txt", "w").write(f"{rss}\n")
        sets = int(next((x.split("=", 1)[1] for x in bench_args if x.startswith("sets=")), "20"))
        with socket.create_connection(("127.0.0.1", PORT)) as c, open(f"{out}_sizes.txt", "w") as f:
            r = c.makefile("rb")
            for i in range(sets):
                key = f"z{i}".encode()
                c.sendall(b"*2\r\n$5\r\nZCARD\r\n$%d\r\n%s\r\n" % (len(key), key))
                f.write(f"z{i} {int(r.readline()[1:])}\n")
    finally:
        time.sleep(1.2)   # the GC trace flushes once a second; let it write the end of the run before the kill
        server.send_signal(signal.SIGKILL); server.wait()
        log.close()
        if os.path.exists(trace): shutil.copy(trace, f"{out}_trace.csv")
        if os.path.exists(delta): shutil.copy(delta, f"{out}_delta.csv")
        if os.path.exists(gc): shutil.copy(gc, f"{out}_gc.csv")
        if os.path.exists(gcev): shutil.copy(gcev, f"{out}_gcevents.csv")
        if os.path.exists(f"{WORK}/rsstl.csv"): shutil.copy(f"{WORK}/rsstl.csv", f"{out}_rsstl.csv")
        with open(f"{out}_ckptbytes.txt", "w") as f:
            # Files of the checkpoint that is kept (snapshot, metadata, index) and the side store; not the main log.
            for name in ("cpr-checkpoints", "index-checkpoints", "sortedset-members"):
                total = 0
                for root, _, files in os.walk(f"{WORK}/ckpt"):
                    if f"/{name}" in root:
                        total += sum(os.path.getsize(os.path.join(root, x)) for x in files)
                f.write(f"{name} {total}\n")
        shutil.copy(f"{WORK}/server.log", f"{out}_server.log")
        shutil.rmtree(WORK, ignore_errors=True)   # checkpoints are large

if __name__ == "__main__":
    main()
