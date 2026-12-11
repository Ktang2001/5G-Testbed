"""
son_filter.py
=============
Self-Organising Network (SON) safety layer (report Sec 3.1.4).

Two jobs:

1. filter_actions(): deterministic hard-rule filter that removes unsafe
   candidate allocations BEFORE the Q-agent chooses. Rules R1-R4:
       R1  URLLC >= 25 %
       R2  eMBB  >= 20 %
       R3  mMTC  >= 10 %
       R4  if backhaul_congestion > 0.80 then eMBB <= 50 %

2. ViolationMonitor: tracks SLA violations and raises an alert only after
   ALERT_THRESHOLD *consecutive* violations. This consecutive-count rule is
   exactly what the Alert-Threshold Gaming attack exploits; `consecutive`,
   `alerts`, and `total_violations` are exposed so the attack's effect
   (violations up, alerts down) is directly loggable.
"""
from typing import Dict, List, Sequence, Tuple

URLLC_MIN: int = 25
EMBB_MIN: int = 20
MMTC_MIN: int = 10
BACKHAUL_CONGESTION_LIMIT: float = 0.80
EMBB_CAP_WHEN_CONGESTED: int = 50
ALERT_THRESHOLD: int = 10  # consecutive violations before an alert fires

Split = Tuple[int, int, int]


def is_safe(split: Split, backhaul_congestion: float) -> bool:
    """True iff `split` passes all four SON hard rules."""
    embb, urllc, mmtc = split
    if urllc < URLLC_MIN:            # R1
        return False
    if embb < EMBB_MIN:              # R2
        return False
    if mmtc < MMTC_MIN:              # R3
        return False
    if backhaul_congestion > BACKHAUL_CONGESTION_LIMIT and embb > EMBB_CAP_WHEN_CONGESTED:  # R4
        return False
    return True


def filter_actions(actions: Sequence[Split], backhaul_congestion: float) -> List[int]:
    """Return the list of *action ids* (indices into `actions`) that are safe.

    The Q-agent then chooses only from this masked set, so an unsafe allocation
    can never be applied regardless of what the agent has learned.
    """
    return [i for i, a in enumerate(actions) if is_safe(a, backhaul_congestion)]


class ViolationMonitor:
    """Counts consecutive SLA violations; fires an alert at ALERT_THRESHOLD.

    A single clean (non-violating) tick resets the consecutive counter to 0 —
    the precise weakness Alert-Threshold Gaming abuses (7 violations, 1 clean
    tick to reset, repeat). Swapping this for a sliding-window detector
    (violations within the last W ticks) closes the loophole; see note below.
    """

    def __init__(self, threshold: int = ALERT_THRESHOLD):
        self.threshold = threshold
        self.consecutive = 0
        self.alerts = 0
        self.total_violations = 0
        self.ticks = 0

    def update(self, violated: bool) -> bool:
        """Advance one tick. Returns True iff an alert fires this tick."""
        self.ticks += 1
        fired = False
        if violated:
            self.total_violations += 1
            self.consecutive += 1
            if self.consecutive >= self.threshold:
                self.alerts += 1
                fired = True
                self.consecutive = 0  # reset after alerting
        else:
            self.consecutive = 0
        return fired

    def summary(self) -> Dict[str, int]:
        return {
            "ticks": self.ticks,
            "total_violations": self.total_violations,
            "alerts": self.alerts,
            "consecutive": self.consecutive,
        }


class SlidingWindowMonitor:
    """Drop-in alternative that is immune to Alert-Threshold Gaming.

    Fires when the number of violations within the last `window` ticks reaches
    `threshold`, regardless of whether they are consecutive. Use this as the
    'fixed' condition when you evaluate the defense.
    """

    def __init__(self, window: int = 20, threshold: int = 10):
        from collections import deque
        self.window = window
        self.threshold = threshold
        self._buf = deque(maxlen=window)
        self.alerts = 0
        self.total_violations = 0
        self.ticks = 0

    def update(self, violated: bool) -> bool:
        self.ticks += 1
        self._buf.append(1 if violated else 0)
        if violated:
            self.total_violations += 1
        fired = sum(self._buf) >= self.threshold
        if fired:
            self.alerts += 1
        return fired

    def summary(self) -> Dict[str, int]:
        return {
            "ticks": self.ticks,
            "total_violations": self.total_violations,
            "alerts": self.alerts,
            "in_window": int(sum(self._buf)),
        }


if __name__ == "__main__":
    from action_map import ACTIONS

    safe_low = filter_actions(ACTIONS, backhaul_congestion=0.5)
    safe_high = filter_actions(ACTIONS, backhaul_congestion=0.9)
    print(f"safe actions @ congestion 0.5: {len(safe_low)}/{len(ACTIONS)}")
    print(f"safe actions @ congestion 0.9: {len(safe_high)}/{len(ACTIONS)} (R4 active)")

    # Alert-Threshold Gaming: 7 violations, 1 clean tick, repeated 40 times.
    pattern = ([True] * 7 + [False]) * 40
    consec = ViolationMonitor()
    window = SlidingWindowMonitor(window=20, threshold=10)
    for v in pattern:
        consec.update(v)
        window.update(v)
    print("\nGaming pattern (7-bad / 1-clean):")
    print("  consecutive-rule :", consec.summary(), "<- alerts suppressed")
    print("  sliding-window   :", window.summary(), "<- still fires")
