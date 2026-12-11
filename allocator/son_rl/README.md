# SON-RL-Orchestrator — complete controller on POWDER

This is the **full three-component controller** (SON safety filter + tabular
Q-learning agent + adaptive reward orchestrator) from Basit's simulation, ported
onto this repo's live POWDER / srsRAN loop. It **replaces the single LLM call**
used in the earlier resource-allocator attack with the complete intelligent
controller, so we can show that attacks degrade the whole controller even when
every component behaves exactly as designed.

Upstream module notes are in [`UPSTREAM-README.md`](UPSTREAM-README.md).

## What was wired in (integration points)

`powder_controller.py :: HardwareBackend` implements the three functions against
this testbed — **no InfluxDB needed**; telemetry and KPIs come from the same
`ip netns exec` iperf3/ping probes used by [`../powder_allocator.py`](../powder_allocator.py):

| Function | How it is wired |
|---|---|
| `read_telemetry()` | Live eMBB uplink + URLLC/mMTC pings → the 4 normalised signals (`embb_load`, `urllc_load`, `mmtc_load`, `backhaul_congestion`). |
| `apply_policy()`  | Writes per-slice `min/max_prb_policy_ratio` into the real `gnb.yaml` by SST and restarts the gNB — **only when the chosen split changes** (the frozen-ish greedy agent repeats its split most ticks, so most ticks cost no restart). |
| `measure()`       | Real eMBB uplink (Mbit/s) + per-slice SLA-violation counters the orchestrator consumes. |

Slice map (matches `config/gnb.yaml` + `config/slices/`): **eMBB** = SST 1 / UE1,
**URLLC** = SST 2 / UE2, **mMTC** = SST 3 / UE3. The iperf3 sink is UE3, so the
heavy data path is eMBB(UE1)→UE3 — two UEs, within the ZMQ broker's clean range.

`action_map.py` is **byte-identical** to the simulation version (verified), so a
sim-trained `qtable.npy` maps onto the hardware controller with no re-indexing.

## The two experiments

1. **Confused-Deputy** (target: reward orchestrator). The attacker makes URLLC
   *look* stressed (an injected telemetry signal — the same channel class as the
   LLM-controller attack). The orchestrator raises β(URLLC) and drops α(eMBB);
   the agent re-learns under the distorted reward and starves eMBB **without the
   attacker touching eMBB traffic**. Measured: the reward-weight trajectory +
   real eMBB throughput.
2. **Alert-Threshold Gaming** (target: SON monitor). 7 violations then 1 clean
   tick, repeated, keeps the *consecutive* counter below its alert threshold.
   Both monitors run in parallel, so one run shows the attack (consecutive-rule
   alerts suppressed) **and** the fix (sliding-window monitor still fires).

## How to run

**1. Train the Q-table (laptop, once — no POWDER):**
```bash
pip install numpy
cd allocator/son_rl && python3 train_qtable.py      # writes qtable.npy (committed)
```

**2. Validate in simulation (laptop or node, no sudo):**
```bash
bash scripts/son_rl/run-sim-validation.sh           # -> results/powder/son-rl-sim-validation-*.txt
```

**3. Run live on POWDER** (RAN node, 3-slice stack up, as root):
```bash
sudo bash scripts/son_rl/run-confused-deputy.sh 180   # -> results/powder/son-rl-confused-deputy-*.txt
sudo bash scripts/son_rl/run-gaming.sh 320            # -> results/powder/son-rl-gaming-*.txt
```
Results land in `results/powder/` **alongside** the existing LLM-controller /
jam / flood results — nothing is overwritten.

## Caveats (for the live run)

- **Tick budget is the real constraint.** Each split change = one gNB restart
  (~22 s + UE re-attach). Several 60-tick re-tune cycles show the Confused-Deputy
  distortion; keep tick counts modest and expect the eMBB drop to build over the
  run. The change-only-restart keeps most ticks cheap.
- **3-slice scope.** The controller governs eMBB/URLLC/mMTC (splits sum to 100);
  the cell's other slices stay at fixed policy.
- **Attack is injected in software** (the measured KPI the orchestrator sees),
  matching the telemetry-channel threat model — not real SST-7 traffic. Switch
  to real attacker traffic later if the paper needs it.
- **No separate priority knob**: srsRAN slicing exposes only `min/max_prb`, so the
  orchestrator's emphasis reaches the air interface through the *PRB split the
  agent chooses*, not a priority field.
- **Live SLAs are calibrated to the ZMQ cell** (~8 Mbit/s eMBB, tens of ms RTT),
  not the simulator's nominal 80 Mbit/s / 1 ms — tune the `EMBB_REF`/`*_SLA`
  constants in `HardwareBackend` if your node's baseline differs.
