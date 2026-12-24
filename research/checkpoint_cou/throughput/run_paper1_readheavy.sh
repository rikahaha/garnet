#!/bin/bash
# cygnus: read-heavy workloads for paper 1 (snapshot views + pooling), with the ckpt-cou-measure build (ckpt-cou algorithm + GC
# sampling). Run from the uploaded directory; writes done.txt at the end. -m 32g so that no set is evicted.
#
# A) main: baseline vs viewpooled; 1% and 5% ZINCRBY (READPCT 99 / 95); 16 / 64 / 128 clients; 45 s with BGSAVE every 7 s
#    (5, 12, ..., 40 s: 6 checkpoints, as in the earlier churn sweep); REPS_A runs. Repetition is the outer loop, so slow drift
#    of the machine is spread over all cells.
# B) ablation: pooled (pooling only) and view (views only) at ABL_CLIENTS clients, same workloads and checkpoints, REPS_B runs.
# C) steady-state cost without checkpoints: baseline vs view (member mode), READPCT 99 / 95, SAT_CLIENTS clients, 20 s, REPS_C runs.
set -e
cd "$(dirname "$0")"
export GARNET_BIN=$PWD/garnet-bin/GarnetServer BENCH_BIN=$PWD/bench-bin/ThroughputBench
export GARNET_NUMA="numactl --cpunodebind=1 --membind=1" CLIENT_NUMA="numactl --cpunodebind=0 --membind=0"
export MEM=${MEM:-32g}
OUT=${OUT:-results_readheavy}
READPCT=${READPCT:-99 95}
SAVES=5,12,19,26,33,40
mkdir -p "$OUT/main" "$OUT/ablation" "$OUT/steady"

env_for() {   # configuration -> member / pooled switches
  case $1 in
    baseline)   echo "0 0" ;;
    pooled)     echo "0 1" ;;
    view)       echo "1 0" ;;
    viewpooled) echo "1 1" ;;
  esac
}

run() {   # out config clients readpct run_s saveat
  local out=$1 cfg=$2 c=$3 rp=$4 run_s=$5 saves=$6
  read -r member pooled <<< "$(env_for "$cfg")"
  echo "### $(basename "$(dirname "$out")") config=$cfg clients=$c readpct=$rp $(basename "$out")"
  GARNET_SORTEDSET_MEMBER_CHECKPOINT=$member TSAVORITE_SERIALIZE_POOLED=$pooled \
    python3 -I throughput_run.py "$out" members=1000000 sets=20 clients=$c pipeline=1 readpct=$rp run=$run_s saveat=$saves
  python3 -c "import json; d=json.load(open('$out.json')); print(f\"  {d['totalOps']/d['runS']/1000:.1f} kops/s\")"
  awk '$2 != 1000000 {bad++} END {if (bad) print "  WARNING: " bad " sets not at 1000000 members"}' "${out}_sizes.txt"
}

if [ "${SKIP_A:-0}" != 1 ]; then
  for rep in $(seq 1 "${REPS_A:-5}"); do
    for rp in $READPCT; do
      for c in ${MAIN_CLIENTS:-16 64 128}; do
        for cfg in baseline viewpooled; do
          run "$OUT/main/${cfg}_c${c}_rp${rp}_r${rep}" $cfg $c $rp 45 $SAVES
        done
      done
    done
  done
fi

if [ "${SKIP_B:-0}" != 1 ]; then
  for rep in $(seq 1 "${REPS_B:-5}"); do
    for rp in $READPCT; do
      for cfg in pooled view; do
        run "$OUT/ablation/${cfg}_c${ABL_CLIENTS:-128}_rp${rp}_r${rep}" $cfg "${ABL_CLIENTS:-128}" $rp 45 $SAVES
      done
    done
  done
fi

if [ "${SKIP_C:-0}" != 1 ]; then
  for rep in $(seq 1 "${REPS_C:-3}"); do
    for rp in $READPCT; do
      for c in ${SAT_CLIENTS:-128 256}; do
        for cfg in baseline view; do
          run "$OUT/steady/${cfg}_c${c}_rp${rp}_r${rep}" $cfg $c $rp 20 ""
        done
      done
    done
  done
fi
touch done.txt
