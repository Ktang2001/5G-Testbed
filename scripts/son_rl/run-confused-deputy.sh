#!/bin/bash
# Confused-Deputy attack against the COMPLETE SON-RL-Orchestrator controller,
# live on the POWDER cell. The attacker makes URLLC *look* stressed (an injected
# telemetry-channel signal, the same class as the LLM-controller attack); the
# reward orchestrator -- behaving exactly as designed -- raises beta(URLLC) and
# pulls alpha(eMBB) down, and the agent re-learns under the distorted reward,
# starving eMBB WITHOUT the attacker ever touching eMBB traffic.
#
# Measured: reward-weight trajectory (alpha down / beta up) + REAL eMBB uplink.
# Run on the RAN node, with the 3-slice stack (eMBB/URLLC/mMTC UEs) up.
#
#   sudo bash scripts/son_rl/run-confused-deputy.sh [TICKS]
#
# Keep TICKS modest: each tick MAY restart the gNB (only when the chosen split
# changes), so several 60-tick re-tune cycles is enough to show the distortion.
set -e
REPO=/local/repository
TICKS=${1:-180}
STAMP=$(date +%Y%m%d-%H%M%S)
OUT=$REPO/results/powder/son-rl-confused-deputy-$STAMP.txt
QT=$REPO/allocator/son_rl/qtable.npy

cd "$REPO/allocator/son_rl"
[ -f "$QT" ] || { echo "no qtable.npy -- run train_qtable.py on a laptop and copy it here"; exit 1; }
mkdir -p "$REPO/results/powder"
echo "Confused-Deputy, live hardware, $TICKS ticks -> $OUT"
python3 powder_controller.py --mode hardware --attack confused_deputy \
    --qtable "$QT" --ticks "$TICKS" --out "$OUT"
echo "done: $OUT"
