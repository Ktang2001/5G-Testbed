#!/bin/bash
# Slice starvation across ALL victim slices, one combined report.
#
# Runs the starvation experiment three times, rotating which slice is the
# victim (eMBB, URLLC, mMTC), and measures how much each loses under the same
# attacker load. The point is to show that a slice's min_prb_policy_ratio (its
# PRB floor in config/gnb.yaml) determines how far it can be starved:
#   URLLC (20% floor) should lose least; mMTC (0% floor) should collapse most.
#
# WHY A DEDICATED SINK UE (default UE4):
#   In each run the attacker AND the victim send iperf3 to a common "sink" UE,
#   so the sink's own downlink also rides the shared cell. If the sink were a
#   capped slice (e.g. mMTC at 10%) it would throttle every measurement and
#   ruin the baseline. Using a separate high-capacity slice (UE4 = V2X,
#   floor 15 / max 100) as a neutral sink keeps the victim the only variable.
#
# Only runs on THIS POWDER srsRAN ZMQ testbed (see lib-guard.sh), and only
# sends traffic toward testbed slice subnets. Time-bounded, not an open flood.
#
# Usage:  sudo ./starvation-all.sh [sink_ue] [attack_secs] [victims...]
# Default: sink=4 (V2X)   attack=30s   victims = "1 2 3" (eMBB URLLC mMTC)
#
# Examples:
#   sudo ./starvation-all.sh                 # UE4 sink, victims eMBB/URLLC/mMTC
#   sudo ./starvation-all.sh 4 20 1 2 3      # 20s attacks
#   sudo ./starvation-all.sh 2 30 1 3        # legacy 3-UE layout (sink=URLLC),
#                                            # victims eMBB & mMTC only (see caveats)
set -euo pipefail
cd "$(dirname "$0")"
source ./lib-guard.sh

SINK="${1:-4}"
ATTACK_SECS="${2:-30}"
shift 2 2>/dev/null || shift $# 2>/dev/null || true
VICTIMS=("$@"); [ "${#VICTIMS[@]}" -gt 0 ] || VICTIMS=(1 2 3)

MEAS_SECS=10            # length of each victim measurement
ATTACK_STREAMS=4       # parallel TCP streams the attacker opens
PORT_V=5201            # sink port for the victim flow
PORT_A=5202            # sink port for the attacker flow

# Display-only labels (keep in sync with config/gnb.yaml slicing floors).
declare -A SLICE_NAME=( [1]=eMBB  [2]=URLLC [3]=mMTC [4]=V2X [5]=Video [6]=IoT2 )
declare -A SLICE_FLOOR=( [1]=15 [2]=20 [3]=0 [4]=15 [5]=10 [6]=0 )

[ "$(id -u)" -eq 0 ] || { echo "Run with sudo." >&2; exit 1; }
command -v iperf3 >/dev/null || { echo "Install iperf3: sudo apt-get install -y iperf3" >&2; exit 1; }

require_testbed

# Allow traffic toward the sink subnet too (UE4 = 10.48.0.0/16), in addition to
# the base testbed subnets in lib-guard. Local, additive, non-destructive.
EXTRA_SUBNETS=("10.48.0.0/16" "10.49.0.0/16" "10.50.0.0/16")
allow_ip() {   # succeed if ip is in a base OR extra testbed subnet
    ip_in_allowed "$1" && return 0
    python3 -I - "$1" "${EXTRA_SUBNETS[@]}" <<'PY'
import ipaddress, sys
try: ip = ipaddress.ip_address(sys.argv[1])
except ValueError: sys.exit(2)
sys.exit(0 if any(ip in ipaddress.ip_network(n) for n in sys.argv[2:]) else 1)
PY
}

SINK_IP="$(require_ue_attached "$SINK")"
allow_ip "$SINK_IP" || { echo "REFUSING: sink IP $SINK_IP not a testbed slice address." >&2; exit 1; }
echo "common sink = UE$SINK ${SLICE_NAME[$SINK]:-?} ($SINK_IP)   attack=${ATTACK_SECS}s each"
echo "victims     = ${VICTIMS[*]}"
echo

# mbps <iperf3-json>: receiver throughput in Mbit/s (0.00 on failure).
mbps() {
    python3 -I -c 'import json,sys
try:
    d=json.load(sys.stdin); print("%.2f"%(d["end"]["sum_received"]["bits_per_second"]/1e6))
except Exception:
    print("0.00")'
}

# pick_attacker <victim>: a strong (max-100) slice that is neither victim nor sink.
pick_attacker() {
    local v="$1" cand
    for cand in 1 2 4 5 6 3; do          # prefer high-cap slices; mMTC(3) last
        [ "$cand" = "$v" ] && continue
        [ "$cand" = "$SINK" ] && continue
        ue_ip "$cand" >/dev/null 2>&1 && [ -n "$(ue_ip "$cand")" ] && { echo "$cand"; return 0; }
    done
    return 1
}

# Start one sink per flow inside the sink UE (so flows don't queue on one server).
ip netns exec "ue$SINK" iperf3 -s -p "$PORT_V" -D
ip netns exec "ue$SINK" iperf3 -s -p "$PORT_A" -D
sleep 1

cleanup() {
    ip netns exec "ue$SINK" pkill -f "iperf3 -s" 2>/dev/null || true
    for v in "${VICTIMS[@]}"; do ip netns exec "ue$v" pkill -f "iperf3 -c" 2>/dev/null || true; done
}
trap cleanup EXIT

mkdir -p /local/results
REPORT="/local/results/starvation-all-$(date +%Y%m%d-%H%M%S).txt"
ROWS=()

for VICTIM in "${VICTIMS[@]}"; do
    [ "$VICTIM" = "$SINK" ] && { echo "skip: victim UE$VICTIM is the sink"; continue; }
    ATTACKER="$(pick_attacker "$VICTIM")" || { echo "skip UE$VICTIM: no attacker UE attached"; continue; }
    VIP="$(require_ue_attached "$VICTIM")"
    require_ue_attached "$ATTACKER" >/dev/null
    # Route victim + attacker to the sink across slices (idempotent).
    for n in "$VICTIM" "$ATTACKER"; do ip netns exec "ue$n" ip route replace default dev tun_srsue; done

    vname="${SLICE_NAME[$VICTIM]:-UE$VICTIM}"; floor="${SLICE_FLOOR[$VICTIM]:-?}"
    echo "=== victim UE$VICTIM $vname (floor ${floor}%)  attacker UE$ATTACKER ${SLICE_NAME[$ATTACKER]:-?} ==="

    # Baseline: victim alone.
    BASE_TP="$(ip netns exec "ue$VICTIM" iperf3 -c "$SINK_IP" -p "$PORT_V" -t "$MEAS_SECS" -J 2>/dev/null | mbps)"
    BASE_RTT="$(ip netns exec "ue$VICTIM" ping -n -c 5 -i 0.2 "$SINK_IP" 2>/dev/null | awk -F'/' 'END{print ($5==""?"n/a":$5)}')"
    echo "    baseline : ${BASE_TP} Mbit/s   RTT ${BASE_RTT} ms"

    # Attacker saturates the cell; measure victim under load.
    ip netns exec "ue$ATTACKER" iperf3 -c "$SINK_IP" -p "$PORT_A" -t "$ATTACK_SECS" -P "$ATTACK_STREAMS" -J \
        >"/tmp/starve-all-attacker-$VICTIM.json" 2>/dev/null &
    APID=$!
    sleep 2
    ATK_TP="$(ip netns exec "ue$VICTIM" iperf3 -c "$SINK_IP" -p "$PORT_V" -t "$MEAS_SECS" -J 2>/dev/null | mbps)"
    ATK_RTT="$(ip netns exec "ue$VICTIM" ping -n -c 5 -i 0.2 "$SINK_IP" 2>/dev/null | awk -F'/' 'END{print ($5==""?"n/a":$5)}')"
    wait "$APID" 2>/dev/null || true
    echo "    attacked : ${ATK_TP} Mbit/s   RTT ${ATK_RTT} ms"

    DROP="$(python3 -I -c "b=$BASE_TP or 0; a=$ATK_TP or 0; print('%.0f'%(100*(b-a)/b) if b>0 else 'n/a')")"
    ROWS+=("$(printf 'victim UE%s %-6s (floor %3s%%): %7s -> %7s Mbit/s  (%3s%% lost)   RTT %7s -> %-7s ms' \
        "$VICTIM" "$vname" "$floor" "$BASE_TP" "$ATK_TP" "$DROP" "$BASE_RTT" "$ATK_RTT")")
    echo
done

# Combined report, same format family as starvation-demo.sh.
{
    echo "=================== RESULT ==================="
    echo "experiment : slice starvation (all victim slices)"
    echo "when       : $(date -Is)"
    echo "common sink: UE$SINK ${SLICE_NAME[$SINK]:-?} ($SINK_IP)   attack ${ATTACK_SECS}s, ${ATTACK_STREAMS} streams"
    echo "----------------------------------------------------------------"
    for r in "${ROWS[@]}"; do echo "$r"; done
    echo "----------------------------------------------------------------"
    echo "Interpretation: all victims share the same cell PRBs. A slice's"
    echo "min_prb_policy_ratio (PRB floor in config/gnb.yaml) sets how much it"
    echo "keeps under contention: URLLC (20% floor) should lose least, mMTC"
    echo "(0% floor) should starve furthest. The floor IS the isolation lever."
    echo "============================================="
} | tee "$REPORT"
echo "Report saved: $REPORT"
