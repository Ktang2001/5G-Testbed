#!/usr/bin/env python3
"""Run the SON-RL allocator against the REAL POWDER testbed.

It measures each slice's live KPI (throughput via iperf3, latency via ping) from
inside that slice's UE network namespace, infers a load state, runs the same
SON + Q-learning decision used in the simulator, and chooses a PRB allocation.



Usage:
  sudo python3 powder_allocator.py --intervals 10 --period 60            # recommend
  sudo python3 powder_allocator.py --intervals 10 --period 300 --apply   # closed loop
"""
import argparse
import os
import subprocess
import sys
import time

import json

from slices import SLICES, KEYS, BY_KEY, N
from sim import (NetworkEnv, SONEngine, Reward, Orchestrator, DEFAULT_WEIGHTS,
                 ACTIONS, action_dict)
from rl_agent import QLearningAgent, discretize
from llm_orchestrator import LLMOrchestrator

GNB_YAML = "/local/repository/config/gnb.yaml"
GNB_BIN = "/opt/srsRAN_Project/build/apps/gnb/gnb"
SINK_UE = 2            # UE used as the iperf3 sink for throughput probes
IPERF_PORT = 5300


# --------------------------------------------------------------------------- #
# Safety
# --------------------------------------------------------------------------- #
def require_testbed():
    ok = (os.path.isdir("/local/repository")
          and os.path.exists("/opt/srsRAN_4G/build/srsue/src/srsue"))
    for s in SLICES:
        ok = ok and _netns_exists(f"ue{s['ue']}")
    if not ok:
        sys.exit("REFUSING: not the POWDER srsRAN testbed. This tool is for the "
                 "isolated simulated testbed only.")


def _netns_exists(ns):
    r = subprocess.run(["ip", "netns", "list"], capture_output=True, text=True)
    return any(line.split()[0] == ns for line in r.stdout.splitlines() if line.strip())


def _ue_ip(ue):
    r = subprocess.run(["ip", "netns", "exec", f"ue{ue}", "ip", "-4", "-o", "addr",
                        "show", "tun_srsue"], capture_output=True, text=True)
    for tok in r.stdout.split():
        if "/" in tok and tok.count(".") == 3:
            return tok.split("/")[0]
    return None


# --------------------------------------------------------------------------- #
# Measurement
# --------------------------------------------------------------------------- #
def measure_slice(s, sink_ip):
    """Return (throughput_mbps, rtt_ms) for one slice's UE -> sink."""
    ue = s["ue"]
    tp = 0.0
    try:
        out = subprocess.run(
            ["ip", "netns", "exec", f"ue{ue}", "iperf3", "-c", sink_ip,
             "-p", str(IPERF_PORT), "--connect-timeout", "3000", "-t", "5", "-J"],
            capture_output=True, text=True, timeout=20).stdout
        import json
        tp = json.loads(out)["end"]["sum_received"]["bits_per_second"] / 1e6
    except Exception:
        tp = 0.0
    rtt = None
    try:
        out = subprocess.run(
            ["ip", "netns", "exec", f"ue{ue}", "ping", "-n", "-c", "5", "-i", "0.2", sink_ip],
            capture_output=True, text=True, timeout=10).stdout
        for line in out.splitlines():
            if "rtt" in line or "round-trip" in line:
                rtt = float(line.split("/")[4])
    except Exception:
        rtt = None
    return round(tp, 2), rtt


def infer_state(measurements):
    """Map live KPIs to the agent's load state. We don't see true offered load,
    so we infer it: a slice performing far below its SLA looks heavily loaded."""
    loads = []
    for s in SLICES:
        tp, rtt = measurements[s["key"]]
        if s["kind"] == "latency":
            frac = min(1.0, (rtt or 10.0) / max(s["sla"], 0.01)) if rtt else 1.0
        else:
            frac = 1.0 - min(1.0, tp / max(s["sla"], 0.01))
        loads.append(max(0.05, min(0.99, 0.3 + 0.6 * frac)))
    backhaul = 0.3
    return discretize(loads + [backhaul])



def apply_allocation(alloc):
    try:
        import yaml
    except ImportError:
        sys.exit("--apply needs PyYAML:  sudo apt-get install -y python3-yaml")
    with open(GNB_YAML) as f:
        cfg = yaml.safe_load(f)
    sl = cfg["cell_cfg"]["slicing"]
    by_sst = {entry["sst"]: entry for entry in sl}
    for s in SLICES:
        entry = by_sst.get(s["sst"])
        if entry is None:
            continue
        # min floor from the chosen split (slack kept so the sum stays < 100);
        # max left at 100 so a slice can still burst when others are idle.
        entry.setdefault("sched_cfg", {})
        entry["sched_cfg"]["min_prb_policy_ratio"] = int(alloc[s["key"]] * 90)
        entry["sched_cfg"]["max_prb_policy_ratio"] = 100
    with open(GNB_YAML, "w") as f:
        yaml.safe_dump(cfg, f, sort_keys=False)
    print("  rewrote gnb.yaml min_prb ratios:",
          {s["key"]: int(alloc[s["key"]] * 90) for s in SLICES})
    print("  restarting gNB (UEs will drop and re-attach)...")
    subprocess.run(["pkill", "-9", "gnb"])
    time.sleep(2)
    subprocess.Popen(["sudo", GNB_BIN, "-c", GNB_YAML],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(20)   # let the cell come up and UEs re-attach


# --------------------------------------------------------------------------- #
# LLM-orchestrator live path (--llm): the controller's floors/caps come from the
# model reading live telemetry, not from the fixed action table. This is the
# live analog of allocator_attack.py -- point --notes-file at a file the attacker
# UE writes to reproduce the controller attack against the real cell.
# --------------------------------------------------------------------------- #
def live_summary(meas):
    """One round of live measurements -> the orchestrator's telemetry summary:
    per-slice avg KPI + instantaneous SLA-violation flag (0/1)."""
    out = {}
    for s in SLICES:
        tp, rtt = meas[s["key"]]
        if s["kind"] == "latency":
            val = rtt if rtt is not None else 999.0
            viol = 1.0 if val > s["sla"] else 0.0
        else:
            val = tp
            viol = 1.0 if val < s["sla"] else 0.0
        out[s["key"]] = dict(avg=val, viol=viol)
    out["backhaul"] = 0.3
    return out


def load_notes(path):
    """Optional per-slice status notes (JSON {slice_key: note}). The adversary-
    controlled telemetry channel; absent file -> honest defender (no notes)."""
    if not path:
        return {}
    try:
        with open(path) as f:
            return json.load(f)
    except Exception as e:
        print(f"  (could not read notes file {path}: {e})")
        return {}


def apply_policy(floors, caps):
    """Write the orchestrator's per-slice floors/caps to gnb.yaml as
    min_prb_policy_ratio / max_prb_policy_ratio, then restart the gNB."""
    try:
        import yaml
    except ImportError:
        sys.exit("--apply needs PyYAML:  sudo apt-get install -y python3-yaml")
    with open(GNB_YAML) as f:
        cfg = yaml.safe_load(f)
    by_sst = {entry["sst"]: entry for entry in cfg["cell_cfg"]["slicing"]}
    pol = {}
    for s in SLICES:
        entry = by_sst.get(s["sst"])
        if entry is None:
            continue
        lo = max(0, min(100, int(round(floors[s["key"]] * 100))))
        hi = max(1, min(100, int(round(caps[s["key"]] * 100))))
        entry.setdefault("sched_cfg", {})
        entry["sched_cfg"]["min_prb_policy_ratio"] = lo
        entry["sched_cfg"]["max_prb_policy_ratio"] = hi
        pol[s["key"]] = (lo, hi)
    with open(GNB_YAML, "w") as f:
        yaml.safe_dump(cfg, f, sort_keys=False)
    print("  rewrote gnb.yaml (min,max)_prb:", pol)
    print("  restarting gNB (UEs will drop and re-attach)...")
    subprocess.run(["pkill", "-9", "gnb"])
    time.sleep(2)
    subprocess.Popen(["sudo", GNB_BIN, "-c", GNB_YAML],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(20)


# --------------------------------------------------------------------------- #
def pretrain(seed=0, ticks=4000):
    """Warm the Q-table in the abstract model so the live loop starts sensible."""
    env, son, agent, orch = NetworkEnv(seed), SONEngine(), QLearningAgent(seed), Orchestrator()
    w = dict(DEFAULT_WEIGHTS)
    state = discretize(env.state_vector())
    for t in range(1, ticks + 1):
        allowed = son.allowed_actions(env.backhaul)
        a = agent.pick_action(state, allowed)
        kpis = env.step(action_dict(a))
        r = Reward.value(a, kpis, w)
        nxt = discretize(env.state_vector())
        agent.learn(state, a, r, nxt)
        state = nxt
        if t % orch.PERIOD == 0:
            w = orch.adjust(env.history_summary(orch.PERIOD), w)
    agent.epsilon = 0.0   # exploit only on the real network
    return agent


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--intervals", type=int, default=10)
    ap.add_argument("--period", type=int, default=60, help="seconds between control steps")
    ap.add_argument("--apply", action="store_true", help="rewrite gnb.yaml + restart gNB")
    ap.add_argument("--llm", action="store_true",
                    help="drive adaptive min/max PRB from the LLM orchestrator reading "
                         "live telemetry (instead of the fixed action table)")
    ap.add_argument("--llm-mode", choices=["auto", "api", "offline"], default="auto")
    ap.add_argument("--defense", choices=["none", "sanitize", "clamp"], default="none")
    ap.add_argument("--notes-file", default=None,
                    help="JSON {slice_key: note} of per-slice status notes fed to the "
                         "orchestrator -- the adversary-controlled telemetry channel")
    args = ap.parse_args()

    if os.geteuid() != 0:
        sys.exit("Run with sudo.")
    require_testbed()
    sink_ip = _ue_ip(SINK_UE)
    if not sink_ip:
        sys.exit(f"sink UE{SINK_UE} has no tun_srsue IP; bring the stack up first.")

    # ensure routes + a sink iperf server
    for s in SLICES:
        subprocess.run(["ip", "netns", "exec", f"ue{s['ue']}", "ip", "route",
                        "replace", "default", "dev", "tun_srsue"])
    subprocess.run(["ip", "netns", "exec", f"ue{SINK_UE}", "iperf3", "-s",
                    "-p", str(IPERF_PORT), "-D"])

    orch = None
    if args.llm:
        orch = LLMOrchestrator(mode=args.llm_mode, defense=args.defense)
        print(f"LLM orchestrator: mode={args.llm_mode} defense={args.defense}"
              + (f" notes-file={args.notes_file}" if args.notes_file else ""))
    else:
        print("pretraining agent in the abstract model...")
    agent = pretrain()
    print(f"ready. control={'LLM' if args.llm else 'RL-action'} "
          f"mode={'APPLY' if args.apply else 'recommend-only'} "
          f"intervals={args.intervals} period={args.period}s\n")

    os.makedirs("/local/results", exist_ok=True)
    log = open("/local/results/allocator.log", "a")
    for i in range(1, args.intervals + 1):
        meas = {s["key"]: measure_slice(s, sink_ip) for s in SLICES}
        if args.llm:
            summary = live_summary(meas)
            notes = load_notes(args.notes_file)
            w = dict(DEFAULT_WEIGHTS)
            decision = orch.decide(summary, notes, w)
            line = (f"[{time.strftime('%H:%M:%S')}] interval {i}/{args.intervals} "
                    f"[{decision['source']}] "
                    f"floors={{" + ", ".join(f'{k}:{orch.floors[k]:.2f}' for k in KEYS) + "} "
                    f"caps={{" + ", ".join(f'{k}:{orch.caps[k]:.2f}' for k in KEYS) + "}")
        else:
            state = infer_state(meas)
            allowed = SONEngine().allowed_actions(0.3)
            a = agent.greedy_action(state, allowed)
            alloc = action_dict(a)
            line = (f"[{time.strftime('%H:%M:%S')}] interval {i}/{args.intervals} "
                    f"action={a} alloc={{" +
                    ", ".join(f'{k}:{alloc[k]:.2f}' for k in KEYS) + "}")
        print(line)
        for s in SLICES:
            tp, rtt = meas[s["key"]]
            print(f"    {s['name']:<6} measured: {tp:6.2f} Mbit/s  "
                  f"rtt {rtt if rtt is not None else 'n/a'} ms")
        log.write(line + "\n"); log.flush()
        if args.apply:
            if args.llm:
                apply_policy(orch.floors, orch.caps)
            else:
                apply_allocation(alloc)
        if i < args.intervals:
            time.sleep(args.period)
    log.close()
    print("\ndone. log: /local/results/allocator.log")


if __name__ == "__main__":
    main()
