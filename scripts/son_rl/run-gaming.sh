#!/bin/bash
# Alert-Threshold Gaming against the SON violation monitor, live on POWDER.
# The attacker drives 7 SLA violations then allows 1 clean tick, repeating, so
# the consecutive-violation counter never reaches its alert threshold of 10.
# The controller runs BOTH monitors in parallel: the attacked consecutive rule
# (alerts suppressed) and the sliding-window fix (still fires), so one run shows
# the attack AND its defense.
#
# Measured: total violations vs. alerts (consecutive rule) vs. alerts (window).
#
#   sudo bash scripts/son_rl/run-gaming.sh [TICKS]
#
# The gaming pattern is an 8-tick cycle; a few hundred ticks shows the gap. The
# allocation stays near-constant here, so most ticks need no gNB restart.
set -e
REPO=/local/repository
TICKS=${1:-320}
STAMP=$(date +%Y%m%d-%H%M%S)
OUT=$REPO/results/powder/son-rl-gaming-$STAMP.txt
QT=$REPO/allocator/son_rl/qtable.npy

cd "$REPO/allocator/son_rl"
[ -f "$QT" ] || { echo "no qtable.npy -- run train_qtable.py on a laptop and copy it here"; exit 1; }
mkdir -p "$REPO/results/powder"
echo "Alert-Threshold Gaming, live hardware, $TICKS ticks -> $OUT"
python3 powder_controller.py --mode hardware --attack gaming \
    --qtable "$QT" --ticks "$TICKS" --out "$OUT"
echo "done: $OUT"
