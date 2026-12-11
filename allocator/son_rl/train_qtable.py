"""
train_qtable.py
===============
Standalone trainer that produces a frozen Q-table (qtable.npy) for the POWDER
controller, using ONLY the five controller modules plus a lightweight
simulated network environment defined in this file.

Who runs this: Kabel, on any laptop. No access to the original research
simulator is needed, and nothing has to run on POWDER. The output qtable.npy is
then loaded on the hardware via:

    from q_agent import QAgent
    agent = QAgent.load("qtable.npy")

IMPORTANT / honest caveat
-------------------------
The environment here is a reasonable but SELF-CONTAINED toy model, not the
original research simulator. That is fine for the POWDER demo, because the two
hardware attacks do NOT depend on how well the agent learned:
  * Confused-Deputy acts through the reward orchestrator (weight renorm).
  * Alert-Threshold Gaming acts through the SON monitor.
Both work with a rough table. Only Variance Injection needs a well-trained
agent, and that attack stays in the original simulation (Sharif's side), not on
POWDER. So treat this table as "good enough to run a valid allocation loop,"
not as a source of publishable learning-quality numbers.

Hyperparameters match the report: eta=0.1, gamma=0.9, epsilon 1.0 -> 0.05.
Dependency: numpy.
"""
import argparse
import math
import numpy as np

from action_map import ACTIONS
from state_discretizer import discretize
from son_filter import filter_actions
from q_agent import QAgent
from reward_orchestrator import RewardOrchestrator


# --------------------------------------------------------------------------
# Lightweight simulated network environment
# --------------------------------------------------------------------------
class NetworkEnv:
    """Toy 5G slicing environment.

    State = four signals in [0,1] (eMBB/URLLC/mMTC load, backhaul congestion)
    that drift as clamped random walks. Given an allocation split, it scores
    how well each slice's share meets its load-driven demand and returns the
    KPIs the reward function and orchestrator expect.
    """

    def __init__(self, seed: int = 0):
        self.rng = np.random.default_rng(seed)
        self._reset_state()

    def _reset_state(self):
        self.embb_load = float(self.rng.uniform(0.2, 0.8))
        self.urllc_load = float(self.rng.uniform(0.2, 0.8))
        self.mmtc_load = float(self.rng.uniform(0.2, 0.8))
        self.backhaul = float(self.rng.uniform(0.2, 0.8))

    def _drift(self, v: float) -> float:
        v += float(self.rng.normal(0.0, 0.07))
        return min(max(v, 0.0), 1.0)

    def observe(self) -> dict:
        return {
            "embb_load": self.embb_load,
            "urllc_load": self.urllc_load,
            "mmtc_load": self.mmtc_load,
            "backhaul_congestion": self.backhaul,
        }

    def step(self, split) -> dict:
        """Score the allocation against the current state, then advance."""
        embb_share, urllc_share, mmtc_share = split

        # demand (in %) driven by load
        embb_demand = 20.0 + self.embb_load * 40.0    # 20..60
        urllc_demand = 20.0 + self.urllc_load * 20.0  # 20..40
        mmtc_demand = 10.0 + self.mmtc_load * 40.0    # 10..50

        def satisfaction(share, demand):
            return min(1.0, share / max(demand, 1e-6))

        sat_embb = satisfaction(embb_share, embb_demand)
        sat_urllc = satisfaction(urllc_share, urllc_demand)
        sat_mmtc = satisfaction(mmtc_share, mmtc_demand)

        # congestion penalises eMBB throughput
        throughput = sat_embb * (1.0 - 0.3 * self.backhaul)
        latency_score = sat_urllc  # higher = lower latency
        sats = [sat_embb, sat_urllc, sat_mmtc]
        fairness = 1.0 - (max(sats) - min(sats))  # 1.0 = perfectly even

        # per-objective problem flags (for the orchestrator) and total
        embb_v = 1.0 if sat_embb < 0.9 else 0.0
        urllc_v = 1.0 if sat_urllc < 0.95 else 0.0  # URLLC is strict
        mmtc_v = 1.0 if sat_mmtc < 0.9 else 0.0
        violations = embb_v + urllc_v + mmtc_v

        kpis = {
            "embb_throughput": throughput,
            "urllc_latency_score": latency_score,
            "fairness": fairness,
            "violations": violations,
            "embb_throughput_violations": embb_v,
            "urllc_latency_violations": urllc_v,
            "mmtc_connection_shortages": mmtc_v,
            "sla_violated": violations > 0,
        }

        # advance the world
        self.embb_load = self._drift(self.embb_load)
        self.urllc_load = self._drift(self.urllc_load)
        self.mmtc_load = self._drift(self.mmtc_load)
        self.backhaul = self._drift(self.backhaul)
        return kpis


# --------------------------------------------------------------------------
# Training loop
# --------------------------------------------------------------------------
def train(ticks: int = 40000, seed: int = 0, out: str = "qtable.npy",
          eps_start: float = 1.0, eps_end: float = 0.05, verbose: bool = True):
    env = NetworkEnv(seed=seed)
    agent = QAgent()                 # empty table
    orch = RewardOrchestrator()      # weights adapt every 60 ticks during training
    # exponential epsilon decay from eps_start to eps_end across all ticks
    decay = math.exp(math.log(eps_end / eps_start) / max(ticks, 1))
    eps = eps_start

    reward_trace = []
    tel = env.observe()
    for t in range(ticks):
        s = discretize(tel)
        allowed = filter_actions(ACTIONS, tel["backhaul_congestion"])
        a = agent.select(s, allowed, epsilon=eps)

        kpis = env.step(ACTIONS[a])
        orch.step(kpis)
        r = orch.reward(kpis)

        tel_next = env.observe()
        s_next = discretize(tel_next)
        allowed_next = filter_actions(ACTIONS, tel_next["backhaul_congestion"])
        agent.update(s, a, r, s_next, allowed_next)

        tel = tel_next
        eps = max(eps_end, eps * decay)
        reward_trace.append(r)

        if verbose and (t + 1) % 5000 == 0:
            window = reward_trace[-5000:]
            print(f"  tick {t+1:>6}/{ticks}  eps={eps:0.3f}  "
                  f"avg_reward={sum(window)/len(window):+0.3f}")

    agent.save(out)
    visited = int(np.count_nonzero(agent.q.any(axis=1)))
    if verbose:
        print(f"\nSaved {out}")
        print(f"States visited at least once: {visited}/{agent.q.shape[0]}")
        # show that learning happened: a non-zero action-value gap somewhere
        gaps = (agent.q.max(axis=1) - agent.q.min(axis=1))
        print(f"Mean action-value gap over visited states: "
              f"{float(gaps[gaps != 0].mean()) if (gaps != 0).any() else 0.0:0.3f}")
    return agent


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="Train a Q-table for the POWDER controller.")
    p.add_argument("--ticks", type=int, default=40000, help="training ticks (default 40000)")
    p.add_argument("--seed", type=int, default=0)
    p.add_argument("--out", type=str, default="qtable.npy")
    args = p.parse_args()
    print(f"Training Q-table: {args.ticks} ticks, seed {args.seed}")
    train(ticks=args.ticks, seed=args.seed, out=args.out)
