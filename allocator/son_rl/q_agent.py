"""
q_agent.py
==========
Tabular Q-learning agent (report Sec 3.1.5).

On POWDER the agent runs in INFERENCE mode: it loads a Q-table trained in
simulation and greedily selects the best SON-allowed action for the current
state. Online Q-updates are included for completeness (and for a faster
emulated loop), but training to convergence on real hardware is impractical
because the gNB is restarted every tick, so deploy a FROZEN table instead.

Q-table shape: (N_STATES, N_ACTIONS) == (625, len(ACTIONS)).
Column index == action id from action_map.ACTIONS, so a sim-trained table maps
straight onto the POWDER controller with no re-indexing.

Dependency: numpy.
"""
from typing import Optional, Sequence
import numpy as np

from action_map import ACTIONS, N_ACTIONS
from state_discretizer import N_STATES

LEARNING_RATE: float = 0.1  # eta
DISCOUNT: float = 0.9       # gamma


class QAgent:
    def __init__(
        self,
        q_table: Optional[np.ndarray] = None,
        learning_rate: float = LEARNING_RATE,
        discount: float = DISCOUNT,
    ):
        if q_table is None:
            q_table = np.zeros((N_STATES, N_ACTIONS), dtype=np.float64)
        if q_table.shape != (N_STATES, N_ACTIONS):
            raise ValueError(
                f"Q-table shape {q_table.shape} != ({N_STATES}, {N_ACTIONS}). "
                "Re-export from the simulator using the same action_map ordering."
            )
        self.q = q_table
        self.eta = learning_rate
        self.gamma = discount

    # ----- persistence ------------------------------------------------------
    @classmethod
    def load(cls, path: str, **kw) -> "QAgent":
        """Load a frozen Q-table (.npy) trained in simulation."""
        return cls(q_table=np.load(path), **kw)

    def save(self, path: str) -> None:
        np.save(path, self.q)

    # ----- action selection -------------------------------------------------
    def select(
        self,
        state: int,
        allowed_actions: Sequence[int],
        epsilon: float = 0.0,
    ) -> int:
        """Pick an action id from `allowed_actions` (the SON-filtered set).

        epsilon == 0.0 -> pure greedy (frozen deployment on POWDER).
        epsilon  > 0.0 -> epsilon-greedy over the allowed set (training).
        """
        if not allowed_actions:
            raise ValueError("SON filter returned no safe actions for this state")
        if epsilon > 0.0 and np.random.random() < epsilon:
            return int(np.random.choice(list(allowed_actions)))
        q_row = self.q[state]
        return int(max(allowed_actions, key=lambda a: q_row[a]))

    # ----- learning (optional) ---------------------------------------------
    def update(
        self,
        state: int,
        action: int,
        reward: float,
        next_state: int,
        next_allowed: Sequence[int],
    ) -> None:
        """Standard Q-learning update, restricted to SON-allowed next actions:
        Q(s,a) <- Q(s,a) + eta * [ r + gamma * max_a' Q(s',a') - Q(s,a) ]
        """
        future = max((self.q[next_state][a] for a in next_allowed), default=0.0)
        td_target = reward + self.gamma * future
        self.q[state, action] += self.eta * (td_target - self.q[state, action])

    # ----- diagnostics ------------------------------------------------------
    def action_value_gap(self, state: int, allowed_actions: Sequence[int]) -> float:
        """Best-minus-worst Q over the allowed set — the metric Variance
        Injection degrades (report Sec 5.3.1). Log this per tick to detect the
        attack, since it is invisible in ordinary throughput/latency KPIs.
        """
        vals = [self.q[state][a] for a in allowed_actions]
        return float(max(vals) - min(vals)) if vals else 0.0


if __name__ == "__main__":
    from son_filter import filter_actions
    from state_discretizer import discretize

    agent = QAgent()  # empty table (demo only; load a trained one on POWDER)
    tel = {"embb_load": 0.6, "urllc_load": 0.3, "mmtc_load": 0.4, "backhaul_congestion": 0.5}
    s = discretize(tel)
    allowed = filter_actions(ACTIONS, tel["backhaul_congestion"])
    a = agent.select(s, allowed)
    print(f"state={s}  allowed={len(allowed)} actions  chose id={a} -> {ACTIONS[a]}")
    print(f"action-value gap = {agent.action_value_gap(s, allowed):.3f} (0.0 on an untrained table)")
