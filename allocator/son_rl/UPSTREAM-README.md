# SON-RL-Orchestrator controller — POWDER port

Controller modules for porting the SON + tabular-Q-learning + adaptive-reward-orchestrator
resource allocator from simulation onto the POWDER / srsRAN loop, and running the
observation-channel attacks against it.

## Files

| File | Role |
|------|------|
| `action_map.py`         | Canonical 23-action space (shared by agent + SON) and the split → `min/max_prb_policy_ratio` conversion for `gnb.yaml`. **Keep identical on sim and POWDER.** |
| `state_discretizer.py`  | Live telemetry → 625-state id. |
| `son_filter.py`         | R1–R4 safety mask + consecutive-violation `ViolationMonitor` (attacked) and `SlidingWindowMonitor` (the fix). |
| `q_agent.py`            | Tabular Q-learning agent; loads a frozen/pre-trained table, greedy select over the SON-safe set. |
| `reward_orchestrator.py`| 60-tick adaptive reward weights (α,β,γ,δ); target of Confused-Deputy. |
| `train_qtable.py`       | Standalone trainer → `qtable.npy`, using a self-contained toy env. No research sim or POWDER needed. |
| `powder_controller.py`  | Glue loop tying it all together; sim mode for laptop validation, hardware stubs for POWDER. |

## Quick start (laptop)

```bash
pip install numpy

# 1. make a Q-table (~1 s)
python3 train_qtable.py

# 2. validate the controller + watch both attacks fire
python3 powder_controller.py --mode sim --compare
```

## On POWDER

Fill in the two stubs in `HardwareBackend` (`read_telemetry`, `apply_policy`,
`measure`) in `powder_controller.py`, then:

```bash
python3 powder_controller.py --mode hardware --attack confused_deputy --qtable qtable.npy
python3 powder_controller.py --mode hardware --attack gaming          --qtable qtable.npy
```

## Division of labour

- **Sim side (Sharif):** research simulator, 30-seed stats, Variance Injection.
- **POWDER side (Kabel):** controller port, generate `qtable.npy`, run Confused-Deputy + Alert-Threshold Gaming.

## Notes

- Confused-Deputy's reported metric is the reward-weight distortion (α↓, β↑), not a throughput number; the throughput harm compounds as the agent re-learns under the distorted reward.
- Online fine-tuning is left ON in the controller so the orchestrator attack can act through learning; each POWDER tick costs a gNB restart, so keep tick counts modest.
- Variance Injection stays in simulation — it needs a fast per-tick learning loop and its effect is measured inside the Q-table, not in throughput.
