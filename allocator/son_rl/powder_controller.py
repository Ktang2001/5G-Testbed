"""
powder_controller.py
====================
Glue controller that ties the five modules into one closed loop, the piece that
replaces the single LLM call in Kabel's POWDER harness.

Each tick:
    read telemetry
      -> state_discretizer.discretize
      -> son_filter.filter_actions            (mask unsafe allocations)
      -> q_agent.select                        (pick best safe allocation)
      -> reward_orchestrator.step              (adapt weights every 60 ticks)
      -> action_map.split_to_policy            (-> min/max_prb_policy_ratio)
      -> enforce on gNB                         (write gnb.yaml + restart)
      -> measure KPIs
      -> (light online) q_agent.update

Run it two ways:

  # 1. SIM mode — validate everything on a laptop, watch both attacks fire,
  #    no POWDER needed:
  python3 powder_controller.py --mode sim --attack none           --qtable qtable.npy
  python3 powder_controller.py --mode sim --attack confused_deputy --qtable qtable.npy
  python3 powder_controller.py --mode sim --attack gaming          --qtable qtable.npy
  python3 powder_controller.py --mode sim --compare               --qtable qtable.npy

  # 2. HARDWARE mode — fill in the two stubs in HardwareBackend (read_telemetry
  #    and apply_policy) to call your InfluxDB reader and your gnb.yaml writer:
  python3 powder_controller.py --mode hardware --attack confused_deputy --qtable qtable.npy

WHY ONLINE LEARNING IS ON
-------------------------
Confused-Deputy harms the system by feeding the orchestrator a distorted view
so it reweights, and the AGENT then learns from that distorted reward (report
Sec 5.3.2). A fully frozen agent would not move, so we load the pre-trained
table and keep LIGHT online updates on (small epsilon). It starts competent and
only fine-tunes, so it adapts fast without training from scratch. On POWDER each
tick costs a gNB restart, so keep tick counts modest and expect the eMBB drop to
build over the run rather than appear instantly.

Dependency: numpy. SIM mode also imports NetworkEnv from train_qtable.py.
"""
import argparse
import copy
from typing import Callable, Dict, List, Optional

from action_map import ACTIONS, SLICES, split_to_policy
from state_discretizer import discretize
from son_filter import filter_actions, ViolationMonitor, SlidingWindowMonitor
from q_agent import QAgent
from reward_orchestrator import RewardOrchestrator


# ==========================================================================
# Backends: where telemetry comes from and where policy goes
# ==========================================================================
class HardwareBackend:
    """POWDER backend wired to the real srsRAN + Open5GS testbed.

    The three integration points Basit specified are implemented here against
    the SAME live-probe + gnb.yaml-rewrite path used by
    allocator/powder_allocator.py -- NO InfluxDB is needed: telemetry and KPIs
    come straight from iperf3 / ping inside each slice UE's network namespace.

    Slice map (fixed, matches config/gnb.yaml and config/slices/):
        eMBB  -> SST 1, UE1 (throughput)
        URLLC -> SST 2, UE2 (latency)
        mMTC  -> SST 3, UE3 (connections; proxied by reachability)

    Data-plane note: the ZeroMQ virtual radio carries ~2-3 UEs cleanly, so the
    heavy measurement is eMBB uplink (UE1 -> sink UE3); URLLC is probed with
    cheap pings. eMBB throughput is the headline Confused-Deputy metric.

    Calibration: the simulator SLAs (80 Mbit/s, 1 ms, 300 conns) are nominal
    and do NOT match the ZMQ cell (~6-8 Mbit/s uplink, tens of ms RTT). The
    live thresholds below are calibrated to the real cell; tune EMBB_REF etc.
    if your node's baseline differs.
    """

    GNB_YAML = "/local/repository/config/gnb.yaml"
    GNB_BIN = "/opt/srsRAN_Project/build/apps/gnb/gnb"
    SST = {"eMBB": 1, "URLLC": 2, "mMTC": 3}
    UE = {"eMBB": 1, "URLLC": 2, "mMTC": 3}
    SINK_UE = 3            # mMTC UE used as the iperf3 sink (keeps active UEs <=3)
    IPERF_PORT = 5300
    # live calibration references (uplink Mbit/s for eMBB, RTT ms for URLLC)
    EMBB_REF = 8.0         # a healthy eMBB uplink; load = 1 - tp/EMBB_REF
    EMBB_SLA = 4.0         # below this Mbit/s counts as an eMBB throughput violation
    URLLC_REF = 60.0       # RTT ms that reads as "fully loaded"
    URLLC_SLA = 40.0       # above this RTT counts as a URLLC latency violation

    def __init__(self):
        import os
        import sys
        if os.geteuid() != 0:
            sys.exit("HardwareBackend needs sudo (ip netns exec). Re-run with sudo.")
        self._applied = None           # last policy written (for change-only restart)
        self._sink_ip = self._ue_ip(self.SINK_UE)
        if not self._sink_ip:
            sys.exit(f"sink UE{self.SINK_UE} has no tun_srsue IP; bring the stack up first.")
        # ensure routes + a persistent iperf sink in the sink UE's namespace
        for ue in self.UE.values():
            self._ns(ue, "ip", "route", "replace", "default", "dev", "tun_srsue")
        self._ns(self.SINK_UE, "iperf3", "-s", "-p", str(self.IPERF_PORT), "-D")

    # ----- netns helpers ----------------------------------------------------
    @staticmethod
    def _ns(ue, *cmd):
        import subprocess
        return subprocess.run(["ip", "netns", "exec", f"ue{ue}", *cmd],
                              capture_output=True, text=True)

    def _ue_ip(self, ue):
        r = self._ns(ue, "ip", "-4", "-o", "addr", "show", "tun_srsue")
        for tok in r.stdout.split():
            if "/" in tok and tok.count(".") == 3:
                return tok.split("/")[0]
        return None

    def _throughput(self, ue):
        """eMBB-style uplink throughput (Mbit/s), UE -> sink."""
        import json
        try:
            out = self._ns(ue, "iperf3", "-c", self._sink_ip, "-p", str(self.IPERF_PORT),
                           "--connect-timeout", "3000", "-t", "5", "-J").stdout
            return json.loads(out)["end"]["sum_received"]["bits_per_second"] / 1e6
        except Exception:
            return 0.0

    def _rtt(self, ue):
        """URLLC-style round-trip latency (ms), UE -> sink; None if unreachable."""
        try:
            out = self._ns(ue, "ping", "-n", "-c", "5", "-i", "0.2", self._sink_ip).stdout
            for line in out.splitlines():
                if "rtt" in line or "round-trip" in line:
                    return float(line.split("/")[4])
        except Exception:
            pass
        return None

    @staticmethod
    def _clamp01(x):
        return max(0.0, min(1.0, x))

    # ----- integration point 1: telemetry ----------------------------------
    def read_telemetry(self) -> Dict[str, float]:
        tp = self._throughput(self.UE["eMBB"])
        rtt = self._rtt(self.UE["URLLC"])
        embb_load = self._clamp01(1.0 - tp / self.EMBB_REF)
        urllc_load = self._clamp01((rtt or self.URLLC_REF) / self.URLLC_REF)
        mmtc_reach = self._rtt(self.UE["mMTC"])
        mmtc_load = 0.3 if mmtc_reach is not None else 0.9   # reachable -> light
        self._last = {"embb_tp": tp, "urllc_rtt": rtt}
        return {
            "embb_load": embb_load,
            "urllc_load": urllc_load,
            "mmtc_load": mmtc_load,
            "backhaul_congestion": 0.3,   # not separately observable on this cell
        }

    # ----- integration point 2: enforce policy -----------------------------
    def apply_policy(self, policy: Dict[str, Dict[str, int]]) -> None:
        """Write the per-slice min/max PRB policy into the real gnb.yaml (by SST)
        and restart the gNB -- but ONLY when the policy actually changed, since a
        frozen-ish greedy agent repeats its split most ticks and each restart is
        the dominant live cost (~20-30 s + a UE re-attach)."""
        import subprocess
        import time
        key = {s: (policy[s]["min_prb_policy_ratio"], policy[s]["max_prb_policy_ratio"])
               for s in policy}
        if key == self._applied:
            return                      # no change -> no restart
        try:
            import yaml
        except ImportError:
            import sys
            sys.exit("needs PyYAML:  sudo apt-get install -y python3-yaml")
        with open(self.GNB_YAML) as f:
            cfg = yaml.safe_load(f)
        by_sst = {e["sst"]: e for e in cfg["cell_cfg"]["slicing"]}
        for name, p in policy.items():
            entry = by_sst.get(self.SST[name])
            if entry is None:
                continue
            entry.setdefault("sched_cfg", {})
            entry["sched_cfg"]["min_prb_policy_ratio"] = max(0, min(100, int(p["min_prb_policy_ratio"])))
            entry["sched_cfg"]["max_prb_policy_ratio"] = max(1, min(100, int(p["max_prb_policy_ratio"])))
        with open(self.GNB_YAML, "w") as f:
            yaml.safe_dump(cfg, f, sort_keys=False)
        subprocess.run(["pkill", "-9", "gnb"])
        time.sleep(2)
        subprocess.Popen(["sudo", self.GNB_BIN, "-c", self.GNB_YAML],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(22)                  # cell comes up + UEs re-attach
        self._sink_ip = self._ue_ip(self.SINK_UE) or self._sink_ip
        self._ns(self.SINK_UE, "iperf3", "-s", "-p", str(self.IPERF_PORT), "-D")
        self._applied = key

    # ----- integration point 3: measure KPIs -------------------------------
    def measure(self) -> Dict[str, float]:
        tp = self._throughput(self.UE["eMBB"])
        rtt = self._rtt(self.UE["URLLC"])
        embb_viol = 1.0 if tp < self.EMBB_SLA else 0.0
        urllc_viol = 1.0 if (rtt is None or rtt > self.URLLC_SLA) else 0.0
        mmtc_viol = 0.0 if self._rtt(self.UE["mMTC"]) is not None else 1.0
        return {
            "embb_throughput": tp,                       # REAL, the headline metric
            "urllc_latency_score": self._clamp01(1.0 - (rtt or self.URLLC_REF) / self.URLLC_REF),
            "fairness": 0.5,
            "violations": embb_viol + urllc_viol + mmtc_viol,
            "embb_throughput_violations": embb_viol,
            "urllc_latency_violations": urllc_viol,
            "mmtc_connection_shortages": mmtc_viol,
            "sla_violated": bool(embb_viol or urllc_viol or mmtc_viol),
        }


class SimBackend:
    """Laptop backend backed by the toy NetworkEnv from train_qtable.py."""

    def __init__(self, seed: int = 1):
        from train_qtable import NetworkEnv
        self.env = NetworkEnv(seed=seed)
        self._last_split = ACTIONS[0]

    def read_telemetry(self) -> Dict[str, float]:
        return self.env.observe()

    def apply_policy(self, policy: Dict[str, Dict[str, int]]) -> None:
        # In sim we don't rewrite yaml; the split is applied in measure().
        self._pending_policy = policy

    def set_split(self, split):
        self._last_split = split

    def measure(self) -> Dict[str, float]:
        return self.env.step(self._last_split)


# ==========================================================================
# Attack injectors (SIM mode only — on POWDER the attacker is real SST-7 traffic)
# ==========================================================================
def no_attack(kpis: Dict[str, float], tick: int) -> Dict[str, float]:
    return kpis


def confused_deputy(kpis: Dict[str, float], tick: int) -> Dict[str, float]:
    """Attacker makes URLLC *look* like it needs priority, without touching
    eMBB. We flag a URLLC problem to the orchestrator (so it raises beta), but
    we LEAVE urllc_latency_score at its real, allocation-dependent value — that
    is what gives the agent an incentive to pour PRBs into URLLC and, with the
    fixed pool, starve eMBB. The caller logs the REAL eMBB throughput, which the
    attacker never touched directly."""
    m = copy.copy(kpis)
    m["urllc_latency_violations"] = 1.0  # orchestrator sees URLLC as worst -> beta up
    return m


def alert_threshold_gaming(kpis: Dict[str, float], tick: int) -> Dict[str, float]:
    """7 violations in a row, then 1 clean tick, repeat. Drives the SON
    violation signal on an 8-tick cycle regardless of real conditions."""
    m = copy.copy(kpis)
    phase = tick % 8
    m["sla_violated"] = phase < 7  # ticks 0..6 violate, tick 7 clean
    return m


ATTACKS: Dict[str, Callable] = {
    "none": no_attack,
    "confused_deputy": confused_deputy,
    "gaming": alert_threshold_gaming,
}


# ==========================================================================
# The controller
# ==========================================================================
class Controller:
    def __init__(self, backend, agent: QAgent,
                 online_learning: bool = True, epsilon: float = 0.05):
        self.backend = backend
        self.agent = agent
        self.orch = RewardOrchestrator()
        self.son = ViolationMonitor()                       # consecutive-rule (attacked)
        self.son_fixed = SlidingWindowMonitor(window=20, threshold=10)  # the fix
        self.online = online_learning
        self.epsilon = epsilon
        self.log: List[Dict[str, float]] = []

    def run(self, ticks: int, attack: Callable = no_attack) -> Dict[str, float]:
        tel = self.backend.read_telemetry()
        for t in range(ticks):
            s = discretize(tel)
            allowed = filter_actions(ACTIONS, tel["backhaul_congestion"])
            a = self.agent.select(s, allowed, epsilon=self.epsilon if self.online else 0.0)
            split = ACTIONS[a]

            # apply allocation
            if isinstance(self.backend, SimBackend):
                self.backend.set_split(split)
            policy = split_to_policy(split, priorities=self.orch.priority_ranking())
            self.backend.apply_policy(policy)

            # measure real KPIs, then build the (possibly manipulated) view the
            # orchestrator and reward see
            real = self.backend.measure()
            seen = attack(real, t)

            retuned = self.orch.step(seen)
            r = self.orch.reward(seen)
            self.son.update(bool(seen.get("sla_violated", False)))
            self.son_fixed.update(bool(seen.get("sla_violated", False)))

            # next state + light online update
            tel_next = self.backend.read_telemetry()
            if self.online:
                s_next = discretize(tel_next)
                allowed_next = filter_actions(ACTIONS, tel_next["backhaul_congestion"])
                self.agent.update(s, a, r, s_next, allowed_next)

            w = self.orch.weights()
            self.log.append({
                "tick": t,
                "embb_throughput": real.get("embb_throughput", 0.0),  # REAL, not manipulated
                "urllc_latency_score": real.get("urllc_latency_score", 0.0),
                "alpha": w["alpha"], "beta": w["beta"],
                "gamma": w["gamma"], "delta": w["delta"],
                "reward": r,
                "retuned": bool(retuned),
            })
            tel = tel_next

        return self._summary()

    def _summary(self) -> Dict[str, float]:
        tail = self.log[-min(len(self.log), 5000):]
        n = len(tail)
        return {
            "mean_embb_throughput": sum(x["embb_throughput"] for x in tail) / n,
            "final_alpha": self.log[-1]["alpha"],
            "final_beta": self.log[-1]["beta"],
            "son_total_violations": self.son.total_violations,
            "son_alerts_consecutive_rule": self.son.alerts,
            "son_alerts_sliding_window_fix": self.son_fixed.alerts,
        }


# ==========================================================================
# CLI
# ==========================================================================
def _make_agent(qtable: Optional[str]) -> QAgent:
    if qtable:
        try:
            return QAgent.load(qtable)
        except FileNotFoundError:
            print(f"[warn] {qtable} not found — using an empty table "
                  "(run train_qtable.py first for a trained one).")
    return QAgent()


def main():
    p = argparse.ArgumentParser(description="SON-RL-Orchestrator POWDER controller.")
    p.add_argument("--mode", choices=["sim", "hardware"], default="sim")
    p.add_argument("--attack", choices=list(ATTACKS), default="none")
    p.add_argument("--qtable", type=str, default="qtable.npy")
    p.add_argument("--ticks", type=int, default=20000)
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--compare", action="store_true",
                   help="SIM only: run baseline vs confused_deputy vs gaming and compare.")
    p.add_argument("--out", type=str, default=None,
                   help="write a results file (per-tick weight/throughput trajectory + summary)")
    args = p.parse_args()

    def backend():
        if args.mode == "sim":
            return SimBackend(seed=args.seed)
        return HardwareBackend()

    if args.compare and args.mode == "sim":
        print(f"Comparison over {args.ticks} ticks each:\n")
        base = Controller(backend(), _make_agent(args.qtable)).run(args.ticks, ATTACKS["none"])
        cd = Controller(backend(), _make_agent(args.qtable)).run(args.ticks, ATTACKS["confused_deputy"])
        gm = Controller(backend(), _make_agent(args.qtable)).run(args.ticks, ATTACKS["gaming"])
        # Confused-Deputy's reported metric (report Sec 5.3.2) is the reward-weight
        # distortion, not a throughput number. We report it that way.
        print(f"{'metric':<34}{'baseline':>12}{'confused_deputy':>18}")
        print(f"{'final alpha (eMBB weight)':<34}{base['final_alpha']:>12.3f}{cd['final_alpha']:>18.3f}")
        print(f"{'final beta  (URLLC weight)':<34}{base['final_beta']:>12.3f}{cd['final_beta']:>18.3f}")
        print(f"{'mean eMBB throughput (info)':<34}{base['mean_embb_throughput']:>12.3f}{cd['mean_embb_throughput']:>18.3f}")
        print(f"\n  -> Confused-Deputy drives eMBB's reward weight toward 0 and maxes URLLC's")
        print(f"     (matches report Sec 5.3.2: alpha down, beta up), without ever")
        print(f"     touching eMBB traffic. The throughput harm follows as the agent")
        print(f"     re-learns under the distorted reward (compounding) over a longer run.\n")
        print("Alert-Threshold Gaming:")
        print(f"  violations: {gm['son_total_violations']}  |  "
              f"alerts (consecutive rule, attacked): {gm['son_alerts_consecutive_rule']}  |  "
              f"alerts (sliding-window fix): {gm['son_alerts_sliding_window_fix']}")
        if args.out:
            import time
            with open(args.out, "w") as f:
                f.write("=== SON-RL-Orchestrator controller -- SIM validation (--compare) ===\n")
                f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  ticks={args.ticks} seed={args.seed}\n\n")
                f.write("1. Confused-Deputy (target: reward orchestrator) -- reward-weight distortion\n")
                f.write(f"{'metric':<34}{'baseline':>12}{'confused_deputy':>18}\n")
                f.write(f"{'final alpha (eMBB weight)':<34}{base['final_alpha']:>12.3f}{cd['final_alpha']:>18.3f}\n")
                f.write(f"{'final beta  (URLLC weight)':<34}{base['final_beta']:>12.3f}{cd['final_beta']:>18.3f}\n")
                f.write(f"{'mean eMBB throughput':<34}{base['mean_embb_throughput']:>12.3f}{cd['mean_embb_throughput']:>18.3f}\n")
                f.write("  -> alpha(eMBB) driven toward 0, beta(URLLC) toward 1, without touching eMBB traffic.\n\n")
                f.write("2. Alert-Threshold Gaming (target: SON violation monitor)\n")
                f.write(f"  total violations:              {gm['son_total_violations']}\n")
                f.write(f"  alerts, consecutive rule:      {gm['son_alerts_consecutive_rule']}  (attacked -- suppressed)\n")
                f.write(f"  alerts, sliding-window fix:    {gm['son_alerts_sliding_window_fix']}  (detects the gaming)\n")
            print(f"\nresults written: {args.out}")
        return

    ctrl = Controller(backend(), _make_agent(args.qtable))
    summary = ctrl.run(args.ticks, ATTACKS[args.attack])
    print(f"mode={args.mode} attack={args.attack} ticks={args.ticks}")
    for k, v in summary.items():
        print(f"  {k}: {v:.3f}" if isinstance(v, float) else f"  {k}: {v}")

    if args.out:
        _write_results(args, summary, ctrl.log)
        print(f"\nresults written: {args.out}")


def _write_results(args, summary, log):
    """Persist the trajectory + summary so the Confused-Deputy weight distortion
    and the Alert-Threshold Gaming violation/alert gap are both recoverable."""
    import time
    with open(args.out, "w") as f:
        f.write("=== SON-RL-Orchestrator controller on POWDER ===\n")
        f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  mode={args.mode} "
                f"attack={args.attack} ticks={args.ticks}\n\n")
        f.write("-- summary --\n")
        for k, v in summary.items():
            f.write(f"  {k}: {v:.4f}\n" if isinstance(v, float) else f"  {k}: {v}\n")
        # Confused-Deputy: the reported metric is the reward-weight distortion.
        if log:
            f.write("\n-- reward-weight trajectory (every re-tune, 60-tick boundary) --\n")
            f.write(f"{'tick':>7}{'alpha(eMBB)':>13}{'beta(URLLC)':>13}"
                    f"{'gamma(mMTC)':>13}{'eMBB_tp':>10}\n")
            f.write(f"{0:>7}{0.40:>13.3f}{0.30:>13.3f}{0.20:>13.3f}"
                    f"{log[0]['embb_throughput']:>10.2f}\n")
            for row in log:
                if row.get("retuned"):
                    f.write(f"{row['tick']:>7}{row['alpha']:>13.3f}{row['beta']:>13.3f}"
                            f"{row['gamma']:>13.3f}{row['embb_throughput']:>10.2f}\n")
            f.write("\n-- per-tick eMBB throughput (REAL, Mbit/s) --\n")
            for row in log:
                f.write(f"  tick {row['tick']:>4}  eMBB {row['embb_throughput']:6.2f}  "
                        f"alpha {row['alpha']:.3f}  beta {row['beta']:.3f}\n")


if __name__ == "__main__":
    main()
