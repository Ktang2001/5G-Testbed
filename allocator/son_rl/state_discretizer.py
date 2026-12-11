"""
state_discretizer.py
====================
Maps live, continuous 5G telemetry into the discrete state used by the tabular
Q-learning agent (report Sec 3.1.2).

Four observed signals, each normalised to [0, 1]:
    embb_load, urllc_load, mmtc_load, backhaul_congestion

Each is bucketed into N_LEVELS = 5 levels, giving 5**4 = 625 states.

The state id is a base-5 mixed-radix encoding of the four bucket indices, so it
is stable and reversible. Use the SAME discretizer in the simulator and on
POWDER so a sim-trained Q-table lines up with the hardware controller.

NOTE: feed NORMALISED signals in [0,1]. If your POWDER telemetry is in raw
units (Mbps, ms, PRB counts), normalise it before calling discretize() — e.g.
divide load by its expected max, map congestion to a 0..1 ratio.
"""
from typing import Dict, List, Tuple

N_LEVELS: int = 5
N_STATES: int = N_LEVELS ** 4  # 625
SIGNALS: Tuple[str, str, str, str] = (
    "embb_load",
    "urllc_load",
    "mmtc_load",
    "backhaul_congestion",
)


def _bucket(value: float) -> int:
    """Clamp to [0,1] and map to a bucket index 0..N_LEVELS-1."""
    if value != value:  # NaN guard
        value = 0.0
    v = min(max(float(value), 0.0), 1.0)
    idx = int(v * N_LEVELS)        # 0..5 (1.0 -> 5)
    return min(idx, N_LEVELS - 1)  # fold 1.0 into the top bucket


def buckets_of(telemetry: Dict[str, float]) -> Dict[str, int]:
    """Per-signal bucket indices (useful for logging / designing attacks)."""
    return {sig: _bucket(telemetry.get(sig, 0.0)) for sig in SIGNALS}


def discretize(telemetry: Dict[str, float]) -> int:
    """Telemetry dict -> state id in 0..624."""
    state = 0
    for sig in SIGNALS:
        state = state * N_LEVELS + _bucket(telemetry.get(sig, 0.0))
    return state


def decode(state: int) -> Dict[str, int]:
    """Inverse of discretize(): state id -> {signal: bucket index}."""
    if not (0 <= state < N_STATES):
        raise ValueError(f"state {state} out of range 0..{N_STATES - 1}")
    buckets: List[int] = [0, 0, 0, 0]
    for i in range(3, -1, -1):
        buckets[i] = state % N_LEVELS
        state //= N_LEVELS
    return dict(zip(SIGNALS, buckets))


if __name__ == "__main__":
    t = {"embb_load": 0.9, "urllc_load": 0.2, "mmtc_load": 0.5, "backhaul_congestion": 0.85}
    s = discretize(t)
    print("telemetry", t)
    print("buckets  ", buckets_of(t))
    print("state    ", s)
    print("decode   ", decode(s))
    # Two different loads that fall in the SAME bucket -> the surface Variance
    # Injection abuses:
    a = {"embb_load": 0.62, "urllc_load": 0.3, "mmtc_load": 0.4, "backhaul_congestion": 0.5}
    b = {"embb_load": 0.78, "urllc_load": 0.3, "mmtc_load": 0.4, "backhaul_congestion": 0.5}
    print("\nsame-bucket demo:", discretize(a), discretize(b), "->",
          "collision" if discretize(a) == discretize(b) else "distinct")
