# 5G-Testbed — network slicing, attacks, and an LLM-controlled resource allocator

A software 5G-SA testbed (Open5GS core + srsRAN gNB/UE over a ZeroMQ virtual
radio) built for the [POWDER](https://powderwireless.net) research platform, plus
a reinforcement-learning slice **resource allocator** and a set of slice
**attacks** — including one that starves a slice *through* the allocator's own
LLM-driven control loop.

Everything in `allocator/` runs as a pure-Python simulation on any machine; the
POWDER pieces (`profile.py`, `scripts/`, `config/gnb.yaml`) deploy the same logic
on real hardware.

## What's here

| Path | What it is |
|---|---|
| `allocator/` | SON-RL slice allocator: abstract sim (`sim.py`), Q-learning agent (`rl_agent.py`), the **LLM orchestrator** (`llm_orchestrator.py`), the **resource-allocator attack** (`allocator_attack.py`), and the live POWDER bridge (`powder_allocator.py`) |
| `config/slices/` | One `.conf` per slice (6 service slices + 1 attacker slice) and the matching srsUE configs (`ue*.conf`) |
| `config/gnb.yaml` | srsRAN gNB config: cell, slicing (`min/max_prb_policy_ratio`), ZMQ radio |
| `scripts/` | POWDER setup (`setup-cn.sh`, `setup-ran.sh`), the ZMQ radio broker, and the slice-attack suite (`scripts/starvation/`) |
| `profile.py` | POWDER profile (RSpec): two `d740` nodes, `cn` + `ran` |
| `results/` | Measured outputs |

The allocator is a 6-slice generalization of the *SON-RL-Orchestrator Resource
Allocator* spec (eMBB, URLLC, mMTC + V2X, Video, IoT2). The spec's orchestrator
is rule-based with an unfilled "LLM slot"; `llm_orchestrator.py` fills that slot
with a real model, and `allocator_attack.py` shows it is a new attack surface.

## Run it locally (no POWDER, no hardware)

The allocator and its attack are pure Python. **The core sim needs only the
standard library** — no install, no API key.

```bash
cd allocator

# the allocator against the abstract model (optionally inject jam/flood traffic)
python3 run_sim.py --ticks 1500
python3 run_sim.py --ticks 1500 --attack jam --attack-start 800 --attack-len 200

# the resource-allocator attack: starve every slice through the controller,
# and contrast the LLM controller with the old hand-coded one
python3 allocator_attack.py --victim all --baseline-heuristic

# one surgical injection vs. a victim, and the two defenses
python3 allocator_attack.py --victim urllc --vector inject
python3 allocator_attack.py --victim urllc --vector inject --defense sanitize
python3 allocator_attack.py --victim all   --vector inject --defense clamp
```

By default (`--llm-mode auto`) the orchestrator uses a built-in **injectable
simulated-LLM** when no API key/SDK/network is present — so the attack runs and
reproduces offline. Results are written to `results/powder/`.

### Drive the real model

```bash
pip install -r requirements.txt            # installs the anthropic SDK
export ANTHROPIC_API_KEY=sk-ant-...         # or run `ant auth login`
cd allocator
python3 allocator_attack.py --victim urllc --vector inject --llm-mode api
```

`auto` calls the real `claude-opus-5-5` when credentials + network exist and
falls back offline otherwise; `api` forces the real model; `offline` forces the
stub. Each control step is one model call — a full `--victim all` sweep is
~100 calls, so start with a single `--victim`.

## Run it on POWDER

1. **Instantiate** `profile.py` (two `d740` nodes, `cn` and `ran`). Wait for the
   startup scripts to finish — watch `/local/setup.log` on each node.
2. **Bring up the stack** on `ran`, in strict order (gNB → UEs → broker **last**).
   See the command list in `profile.py`. UE7 (the attacker slice) is only needed
   for the resource-allocator attack; the other experiments ignore it.
3. **Run the LLM-driven allocator** (the live analog of the sim):
   ```bash
   cd /local/repository/allocator
   sudo python3 powder_allocator.py --llm --intervals 10 --period 60             # recommend only
   sudo python3 powder_allocator.py --llm --apply --intervals 10 --period 300    # closed loop (rewrites gnb.yaml)
   ```
   Add `--defense sanitize|clamp` to harden it, and `--notes-file notes.json`
   (a `{slice_key: "status note"}` file the attacker UE writes) to reproduce the
   controller attack on hardware.
4. **The other slice attacks** (starvation / flood / jamming) live in
   `scripts/starvation/` — see that directory's `README.md`.

## Requirements

- **Core simulation** (`run_sim.py`, `allocator_attack.py` offline): Python 3.8+,
  standard library only.
- **Real LLM orchestrator**: `anthropic` (`pip install -r requirements.txt`).
- **Live `--apply` on POWDER**: `PyYAML` (the setup scripts install it).

## Safety

Defensive security research on an **isolated, simulated-RF** testbed. No real
radio is involved. The attack scripts refuse to run anywhere but the testbed
(`require_testbed()` / `lib-guard.sh`), and the allocator attack's reach is a
Python telemetry dict, not a live network.
