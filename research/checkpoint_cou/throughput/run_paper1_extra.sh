#!/bin/bash
# cygnus: extra experiments for paper 1 (snapshot views + pooling), with the ckpt-cou-measure build
# (ckpt-cou algorithm code plus GC/allocation sampling only). Run from the uploaded directory; writes done.txt at the end.
#
# A) Four-way comparison: baseline / pooled (pooling only) / view / viewpooled. 20 x 1M members, 16 clients, pipeline 1,
#    50% ZINCRBY, BGSAVE at 5 and 12 s of a 20 s run, REPS_A repetitions. Same load and -m 8g as the matched runs.
#    Adds server RSS every 50 ms, GC counts / pause / allocated MB every 10 ms, and GC events.
# B) Steady-state cost without checkpoints: baseline vs member mode (view), 20 x 1M members, pipeline 1,
#    SAT_CLIENTS clients x SAT_READPCT read percentages, 20 s, REPS_B repetitions. Pooling only matters during checkpoints.
set -e
cd "$(dirname "$0")"
export GARNET_BIN=$PWD/garnet-bin/GarnetServer BENCH_BIN=$PWD/bench-bin/ThroughputBench
export GARNET_NUMA="numactl --cpunodebind=1 --membind=1" CLIENT_NUMA="numactl --cpunodebind=0 --membind=0"
export MEM=${MEM:-8g}
OUT=${OUT:-results_extra}
mkdir -p "$OUT"

if [ "${SKIP_A:-0}" != 1 ]; then
  RESULTS=$OUT/fourway SKIP_SWEEP=1 SIZES=1000000 CONFIGS="${CONFIGS_A:-baseline pooled view viewpooled}" REPS=${REPS_A:-5} \
    ./run_throughput.sh
fi

if [ "${SKIP_B:-0}" != 1 ]; then
  mkdir -p "$OUT/saturation"
  for rep in $(seq 1 "${REPS_B:-3}"); do
    for c in ${SAT_CLIENTS:-16 64 128 256}; do
      for rp in ${SAT_READPCT:-50 100}; do
        for config in baseline view; do
          member=0; [ $config = view ] && member=1
          out="$OUT/saturation/${config}_c${c}_rp${rp}_r${rep}"
          echo "### saturation config=$config clients=$c readpct=$rp rep=$rep"
          GARNET_SORTEDSET_MEMBER_CHECKPOINT=$member TSAVORITE_SERIALIZE_POOLED=0 \
            python3 -I throughput_run.py "$out" members=1000000 sets=20 clients=$c pipeline=1 readpct=$rp run=20 saveat=
          python3 -c "import json; d=json.load(open('$out.json')); print(f\"  {d['totalOps']/d['runS']/1000:.1f} kops/s\")"
        done
      done
    done
  done
fi
touch done.txt
