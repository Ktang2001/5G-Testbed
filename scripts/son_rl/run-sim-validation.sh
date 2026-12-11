#!/bin/bash
# Validate the COMPLETE SON-RL controller and both attacks in simulation before
# touching hardware (Basit's step 1). No POWDER, no sudo, no gNB -- runs on a
# laptop or the node. Produces baseline vs. confused_deputy weight distortion
# and the gaming violations/alerts gap.
#
#   bash scripts/son_rl/run-sim-validation.sh [TICKS]
set -e
# resolve repo root whether run from a laptop checkout or /local/repository
HERE=$(cd "$(dirname "$0")/../.." && pwd)
TICKS=${1:-5000}
STAMP=$(date +%Y%m%d-%H%M%S)
OUT=$HERE/results/powder/son-rl-sim-validation-$STAMP.txt
QT=$HERE/allocator/son_rl/qtable.npy

cd "$HERE/allocator/son_rl"
if [ ! -f "$QT" ]; then
  echo "qtable.npy missing -- training one (needs numpy)..."
  python3 train_qtable.py
fi
mkdir -p "$HERE/results/powder"
python3 powder_controller.py --mode sim --compare --ticks "$TICKS" --qtable "$QT" --out "$OUT"
echo "done: $OUT"
