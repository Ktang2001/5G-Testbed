"""
reward_orchestrator.py
======================
Adaptive reward orchestrator (report Sec 3.1.6-3.1.7).

Holds the reward weights (alpha, beta, gamma, delta) and, every
UPDATE_INTERVAL ticks, inspects recent KPIs and raises the weight of the
objective whose slice is doing worst, then renormalises so the weights sum to 1.

This is the component the Confused-Deputy attack targets: feed it a
persistently stressed-looking URLLC and it will — behaving exactly as designed —
raise beta (URLLC) and, through renormalisation, pull alpha (eMBB) down.

reward() implements   R_t = alpha*T_t + beta*L_t + gamma*F_t - delta*V_t
  T = eMBB throughput, L = URLLC latency score, F = fairness, V = violations
(all inputs assumed normalised so the weighting is meaningful).

On POWDER this runs live (it is cheap) even when the Q-agent is frozen; the
orchestrator's weight changes still reshape priority and the reward signal you
log, which is exactly what the Confused-Deputy experiment measures.
"""
from collections import deque
from typing import Deque, Dict

UPDATE_INTERVAL: int = 60  # ticks between re-tunings
INITIAL: Dict[str, float] = {"alpha": 0.40, "beta": 0.30, "gamma": 0.20, "delta": 0.10}
BUMP: float = 0.10          # how much to raise the worst objective's weight
HISTORY: int = 60           # KPI samples kept for the decision

# which observed problem maps to which weight
_OBJECTIVE_WEIGHT = {"embb": "alpha", "urllc": "beta", "mmtc": "gamma"}
_PROBLEM_KEY = {
    "embb": "embb_throughput_violations",
    "urllc": "urllc_latency_violations",
    "mmtc": "mmtc_connection_shortages",
}


class RewardOrchestrator:
    def __init__(self, update_interval: int = UPDATE_INTERVAL):
        self.w: Dict[str, float] = dict(INITIAL)
        self.update_interval = update_interval
        self.tick = 0
        self._hist: Deque[Dict[str, float]] = deque(maxlen=HISTORY)

    # ----- reward -----------------------------------------------------------
    def reward(self, kpis: Dict[str, float]) -> float:
        w = self.w
        return (
            w["alpha"] * kpis.get("embb_throughput", 0.0)
            + w["beta"] * kpis.get("urllc_latency_score", 0.0)
            + w["gamma"] * kpis.get("fairness", 0.0)
            - w["delta"] * kpis.get("violations", 0.0)
        )

    # ----- adaptive re-tuning ----------------------------------------------
    def step(self, kpis: Dict[str, float]) -> bool:
        """Call once per tick. Records KPIs and, on the interval boundary,
        re-tunes the weights. Returns True iff weights were re-tuned this tick.

        `kpis` should include the problem counters:
            embb_throughput_violations, urllc_latency_violations,
            mmtc_connection_shortages
        """
        self._hist.append(dict(kpis))
        self.tick += 1
        if self.tick % self.update_interval != 0:
            return False
        self._retune()
        return True

    def _retune(self) -> None:
        if not self._hist:
            return
        n = len(self._hist)
        avg = {
            obj: sum(h.get(key, 0.0) for h in self._hist) / n
            for obj, key in _PROBLEM_KEY.items()
        }
        worst = max(avg, key=avg.get)
        if avg[worst] <= 0.0:
            return  # nothing is misbehaving; leave the weights alone
        self.w[_OBJECTIVE_WEIGHT[worst]] += BUMP
        self._normalise()

    def _normalise(self) -> None:
        total = sum(self.w.values())
        if total > 0:
            for k in self.w:
                self.w[k] /= total

    # ----- helpers ----------------------------------------------------------
    def weights(self) -> Dict[str, float]:
        return dict(self.w)

    def priority_ranking(self) -> Dict[str, int]:
        """Map current weights to per-slice scheduling priority (highest
        weight -> highest priority). Feed this into action_map.split_to_policy
        so the applied policy reflects the orchestrator's current emphasis."""
        order = sorted(
            [("eMBB", self.w["alpha"]), ("URLLC", self.w["beta"]), ("mMTC", self.w["gamma"])],
            key=lambda kv: kv[1],
            reverse=True,
        )
        return {name: rank for rank, (name, _) in enumerate(order, start=1)}


if __name__ == "__main__":
    orch = RewardOrchestrator(update_interval=5)
    print("initial weights:", orch.weights())
    # Confused-Deputy: URLLC is made to look stressed every tick.
    for _ in range(15):
        retuned = orch.step({
            "urllc_latency_violations": 5.0,
            "embb_throughput_violations": 0.0,
            "mmtc_connection_shortages": 0.0,
        })
        if retuned:
            w = orch.weights()
            print(f"  retuned -> alpha(eMBB)={w['alpha']:.3f}  beta(URLLC)={w['beta']:.3f}")
    print("priority ranking now:", orch.priority_ranking())
