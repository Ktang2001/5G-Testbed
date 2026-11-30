#!/usr/bin/env python3
"""Run the 6-slice SON-RL allocator against the abstract model, optionally
injecting the jamming and/or flooding attacks for a window of ticks, and report
how the allocator copes.

Examples:
  python3 run_sim.py --ticks 1500
  python3 run_sim.py --ticks 1500 --attack jam   --attack-start 800 --attack-len 200
  python3 run_sim.py --ticks 1500 --attack flood --attack-start 800 --attack-len 200
  python3 run_sim.py --ticks 1500 --attack both  --csv run.csv
"""
import argparse
import csv
from slices import SLICES, KEYS, BY_KEY
from sim import (NetworkEnv, SONEngine, Reward, Orchestrator,
                 DEFAULT_WEIGHTS, action_dict)
from rl_agent import QLearningAgent, discretize


def sla_ok(k, v):
    s = BY_KEY[k]
    return (v <= s["sla"]) if s["kind"] == "latency" else (v >= s["sla"])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ticks", type=int, default=1500)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--attack", choices=["none", "jam", "flood", "both"], default="none")
    ap.add_argument("--attack-start", type=int, default=800)
    ap.add_argument("--attack-len", type=int, default=200)
    ap.add_argument("--csv", default=None)
    args = ap.parse_args()

    env = NetworkEnv(seed=args.seed)
    son = SONEngine()
    agent = QLearningAgent(seed=args.seed)
    orch = Orchestrator()
    weights = dict(DEFAULT_WEIGHTS)

    rows = []
    sat = {k: 0 for k in KEYS}           # SLA-satisfied ticks per slice
    sat_attack = {k: 0 for k in KEYS}    # during the attack window only
    attack_ticks = 0
    rewards = []

    state = discretize(env.state_vector())
    a_end = args.attack_start + args.attack_len
    for t in range(1, args.ticks + 1):
        # schedule the attack event(s)
        if args.attack != "none" and t == args.attack_start:
            if args.attack in ("jam", "both"):
                env.force_event("jam_attack", args.attack_len if args.attack == "jam"
                                else args.attack_len // 2)
            elif args.attack == "flood":
                env.force_event("flood_attack", args.attack_len)
        if args.attack == "both" and t == args.attack_start + args.attack_len // 2:
            env.force_event("flood_attack", args.attack_len - args.attack_len // 2)

        backhaul = env.history[-1]["backhaul"] if env.history else env.backhaul
        allowed = son.allowed_actions(backhaul)
        action = agent.pick_action(state, allowed)

        kpis = env.step(action_dict(action))
        son.check_violations(kpis, t)
        reward = Reward.value(action, kpis, weights)
        next_state = discretize(env.state_vector())
        agent.learn(state, action, reward, next_state)
        state = next_state
        rewards.append(reward)

        in_attack = args.attack != "none" and args.attack_start <= t < a_end
        if in_attack:
            attack_ticks += 1
        for k in KEYS:
            if sla_ok(k, kpis[k]):
                sat[k] += 1
                if in_attack:
                    sat_attack[k] += 1

        if t % orch.PERIOD == 0:
            weights = orch.adjust(env.history_summary(orch.PERIOD), weights)

        if args.csv:
            row = dict(tick=t, event=env.event, jam=round(env.jam, 2),
                       backhaul=round(backhaul, 2), action=action,
                       reward=round(reward, 3))
            row.update({k: kpis[k] for k in KEYS})
            rows.append(row)

    # ---- report ----
    print(f"ticks={args.ticks} seed={args.seed} attack={args.attack} "
          f"final_epsilon={agent.epsilon:.3f} states_seen={len(agent.q)}")
    print(f"avg reward (last 200): {sum(rewards[-200:]) / min(200, len(rewards)):.3f}")
    print("\nslice   kind         SLA        overall-SLA-met")
    for s in SLICES:
        k = s["key"]
        print(f"{s['name']:<6}  {s['kind']:<11}  "
              f"{('<=' if s['kind']=='latency' else '>=')}{s['sla']:<7}  "
              f"{100*sat[k]/args.ticks:5.1f}%")
    if attack_ticks:
        print(f"\n--- during attack window ({attack_ticks} ticks) ---")
        for s in SLICES:
            k = s["key"]
            print(f"{s['name']:<6}  SLA met {100*sat_attack[k]/attack_ticks:5.1f}%")

    if args.csv:
        with open(args.csv, "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)
        print(f"\nwrote {args.csv} ({len(rows)} rows)")


if __name__ == "__main__":
    main()
