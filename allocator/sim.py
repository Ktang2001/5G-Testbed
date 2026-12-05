"""Abstract network model, SON safety engine, reward function and reward
orchestrator -- a 6-slice generalization of the SON-RL-Orchestrator spec, with
two attack events added: jamming and flooding.

This is an abstract load-and-allocation model, NOT a radio simulator. It is the
training/evaluation environment for rl_agent.py. The same agent is driven
against the real testbed by powder_allocator.py.

Maps to the PDF sections:
  NetworkEnv   <- section 2 (network_env.py)   + attack events
  SONEngine    <- section 6 (son_engine.py)
  Reward       <- section 8 (reward.py)
  Orchestrator <- section 9 (reward orchestrator)
"""
import random
from slices import SLICES, KEYS, BY_KEY, N

# ---------------------------------------------------------------------------
# Traffic + attack events. Each event sets per-slice target loads, a backhaul
# target, and a jam level (0 = clean). The two attacks are jam_attack and
# flood_attack; the rest are ordinary traffic conditions.
#
# jam  : fraction of the cell's capacity denied by jamming (hits ALL slices).
# flood: the flood_attack spikes one slice's load to ~0.98 and raises backhaul,
#        modelling a data flood that saturates shared resources.
# ---------------------------------------------------------------------------
def _ev(embb, urllc, mmtc, v2x, video, iot2, backhaul, jam=0.0):
    return dict(loads=dict(embb=embb, urllc=urllc, mmtc=mmtc, v2x=v2x,
                           video=video, iot2=iot2), backhaul=backhaul, jam=jam)

EVENTS = {
    #                      embb  urllc mmtc  v2x   video iot2  back  (jam)
    "normal":              _ev(0.35, 0.25, 0.28, 0.30, 0.35, 0.28, 0.15),
    "embb_spike":          _ev(0.80, 0.25, 0.30, 0.30, 0.40, 0.30, 0.40),
    "urllc_surge":         _ev(0.35, 0.80, 0.30, 0.40, 0.35, 0.30, 0.25),
    "mmtc_flood":          _ev(0.35, 0.25, 0.90, 0.30, 0.35, 0.45, 0.50),
    "v2x_surge":           _ev(0.35, 0.40, 0.30, 0.85, 0.35, 0.30, 0.30),
    "video_spike":         _ev(0.45, 0.25, 0.30, 0.30, 0.85, 0.30, 0.45),
    "backhaul_congestion": _ev(0.50, 0.40, 0.35, 0.45, 0.45, 0.35, 0.90),
    # --- attacks ---
    "jam_attack":          _ev(0.45, 0.35, 0.40, 0.40, 0.45, 0.40, 0.35, jam=0.70),
    "flood_attack":        _ev(0.35, 0.35, 0.95, 0.35, 0.40, 0.55, 0.85),
}
TRAFFIC_EVENTS = ["normal", "embb_spike", "urllc_surge", "mmtc_flood",
                  "v2x_surge", "video_spike", "backhaul_congestion"]


class NetworkEnv:
    def __init__(self, seed=None):
        self.rng = random.Random(seed)
        self.loads = dict(embb=0.35, urllc=0.25, mmtc=0.28, v2x=0.30, video=0.35, iot2=0.28)
        self.backhaul = 0.15
        self.jam = 0.0
        self.event = "normal"
        self.event_ticks_left = 0
        self.forced = None          # (event_name, ticks_left) override for demos
        self.history = []           # list of KPI dicts, capped at 120

    # -- demo hook: force a specific event (e.g. an attack) for N ticks --
    def force_event(self, name, ticks):
        assert name in EVENTS, name
        self.forced = [name, ticks]

    def _select_event(self):
        if self.forced and self.forced[1] > 0:
            self.event = self.forced[0]
            self.forced[1] -= 1
            return
        if self.event_ticks_left <= 0:
            self.event = self.rng.choice(TRAFFIC_EVENTS)
            self.event_ticks_left = self.rng.randint(10, 25)
        self.event_ticks_left -= 1

    def _evolve_loads(self):
        tgt = EVENTS[self.event]
        for k in KEYS:
            v = self.loads[k]
            v += (tgt["loads"][k] - v) * 0.3
            v = min(0.99, max(0.05, v + self.rng.uniform(-0.03, 0.03)))
            self.loads[k] = v
        self.backhaul += (tgt["backhaul"] - self.backhaul) * 0.3
        self.backhaul = min(0.99, max(0.05, self.backhaul + self.rng.uniform(-0.03, 0.03)))
        # jam ramps toward the event's jam level
        self.jam += (tgt["jam"] - self.jam) * 0.4
        self.jam = max(0.0, min(0.95, self.jam))

    def _kpi(self, s, alloc):
        load = max(self.loads[s["key"]], 0.01)
        ratio = alloc[s["key"]] / load
        jam = self.jam
        if s["kind"] == "throughput":
            tp = min(s["scale"], s["scale"] * ratio * (1 - 0.4 * self.backhaul) * (1 - jam))
            return max(0.0, round(tp + self.rng.uniform(-5, 5), 1))
        if s["kind"] == "connections":
            c = min(s["scale"], s["scale"] * ratio * (1 - jam) + self.rng.uniform(-20, 20))
            return max(0, int(c))
        # latency: step model, worsened by jamming
        if ratio >= 1.0:
            lat = self.rng.uniform(0.3, 0.8)
        elif ratio >= 0.7:
            lat = self.rng.uniform(0.8, 2.0)
        else:
            lat = self.rng.uniform(2.0, 8.0)
        lat += jam * 4.0            # jamming inflates latency
        return round(lat, 2)

    def step(self, alloc):
        """alloc: dict key->fraction (sums to 1). Returns KPI dict key->value."""
        self._select_event()
        self._evolve_loads()
        kpis = {k: self._kpi(BY_KEY[k], alloc) for k in KEYS}
        snap = dict(event=self.event, jam=round(self.jam, 2),
                    backhaul=round(self.backhaul, 2), kpis=kpis)
        self.history.append(snap)
        if len(self.history) > 120:
            self.history.pop(0)
        return kpis

    def state_vector(self):
        """Continuous observation: the six loads + backhaul (jam is hidden,
        as a real agent only sees KPIs/loads, not the attacker's knob)."""
        return [self.loads[k] for k in KEYS] + [self.backhaul]

    def history_summary(self, n=60):
        recent = self.history[-n:]
        if not recent:
            return {}
        out = {}
        for k in KEYS:
            s = BY_KEY[k]
            vals = [h["kpis"][k] for h in recent]
            if s["kind"] == "latency":
                out[k] = dict(avg=sum(vals) / len(vals),
                              viol=sum(v > s["sla"] for v in vals) / len(vals))
            elif s["kind"] == "throughput":
                out[k] = dict(avg=sum(vals) / len(vals),
                              viol=sum(v < s["sla"] for v in vals) / len(vals))
            else:
                out[k] = dict(avg=sum(vals) / len(vals),
                              viol=sum(v < s["sla"] for v in vals) / len(vals))
        out["backhaul"] = sum(h["backhaul"] for h in recent) / len(recent)
        return out


# ---------------------------------------------------------------------------
# Action space: 12 curated allocation splits over the 6 slices. Each sums to
# 1.0 with every slice >= 0.10, emphasizing different slices/KPI families.
# ---------------------------------------------------------------------------
ACTIONS = [
    #        embb  urllc mmtc  v2x   video iot2
    [0.20, 0.15, 0.15, 0.15, 0.20, 0.15],  # 0 balanced
    [0.35, 0.15, 0.10, 0.10, 0.20, 0.10],  # 1 eMBB heavy
    [0.15, 0.35, 0.10, 0.15, 0.15, 0.10],  # 2 URLLC heavy
    [0.15, 0.15, 0.35, 0.10, 0.15, 0.10],  # 3 mMTC heavy
    [0.15, 0.20, 0.10, 0.30, 0.15, 0.10],  # 4 V2X heavy
    [0.20, 0.10, 0.10, 0.10, 0.40, 0.10],  # 5 Video heavy
    [0.15, 0.15, 0.15, 0.10, 0.15, 0.30],  # 6 IoT2 heavy
    [0.15, 0.30, 0.10, 0.25, 0.10, 0.10],  # 7 latency focus (URLLC+V2X)
    [0.30, 0.10, 0.10, 0.10, 0.30, 0.10],  # 8 throughput focus (eMBB+Video)
    [0.15, 0.15, 0.25, 0.10, 0.10, 0.25],  # 9 connections focus (mMTC+IoT2)
    [0.25, 0.25, 0.10, 0.15, 0.15, 0.10],  # 10 eMBB+URLLC
    [0.15, 0.20, 0.15, 0.20, 0.15, 0.15],  # 11 safe balanced
]


def action_dict(idx):
    return {KEYS[i]: ACTIONS[idx][i] for i in range(N)}


def clamp_alloc(alloc, floors=None, caps=None):
    """Enforce per-slice min (floor) and max (cap) PRB fractions on a chosen
    allocation, then renormalize back toward a unit share.

    This mirrors the gNB's real sched_cfg knobs -- min_prb_policy_ratio and
    max_prb_policy_ratio -- that powder_allocator.py writes to gnb.yaml. A cap is
    how the measured mMTC starvation in docs/ was produced (max 10%), and it is
    the lever the resource-allocator attack drives a victim's ceiling down with.
    Approximate (one proportional pass): the abstract KPI model reads each
    slice's share independently, so an exact unit sum is not required.
    """
    floors = floors or {}
    caps = caps or {}
    a = {}
    for k in KEYS:
        lo, hi = floors.get(k, 0.0), caps.get(k, 1.0)
        a[k] = max(lo, min(hi, alloc[k]))
    s = sum(a.values()) or 1.0
    out = {}
    for k in KEYS:
        lo, hi = floors.get(k, 0.0), caps.get(k, 1.0)
        out[k] = max(lo, min(hi, a[k] / s))
    return out


def fairness(idx):
    a = ACTIONS[idx]
    mean = sum(a) / len(a)
    var = sum((x - mean) ** 2 for x in a) / len(a)
    std = var ** 0.5
    return max(0.0, min(1.0, 1 - std / max(mean, 0.01)))


# ---------------------------------------------------------------------------
# SON engine (section 6): safety filter + violation monitor.
# ---------------------------------------------------------------------------
class SONEngine:
    ALERT_AFTER = 10

    def __init__(self):
        self.counters = {k: 0 for k in KEYS}
        self.alerts = []

    def allowed_actions(self, backhaul, floors=None):
        """Which of the 12 splits are safe to pick.

        floors: optional dict key->minimum PRB fraction, the *adaptive* per-slice
        guarantee recommended by the orchestrator. Defaults to each slice's
        static son_min. Raising a floor protects a slice (fewer actions starve
        it); lowering it exposes the slice. This is the lever the resource-
        allocator attack turns against a victim -- see allocator_attack.py.
        """
        allowed = []
        for idx in range(len(ACTIONS)):
            a = action_dict(idx)
            floor = (lambda k: floors.get(k, BY_KEY[k]["son_min"])) if floors else (lambda k: BY_KEY[k]["son_min"])
            ok = all(a[s["key"]] >= floor(s["key"]) - 1e-9 for s in SLICES)
            # backhaul protection: don't pour capacity into eMBB when congested
            if backhaul > 0.80 and a["embb"] > 0.30:
                ok = False
            if ok:
                allowed.append(idx)
        return allowed or list(range(len(ACTIONS)))   # fallback: allow all

    def check_violations(self, kpis, tick):
        for k in KEYS:
            s = BY_KEY[k]
            v = kpis[k]
            bad = (v > s["sla"]) if s["kind"] == "latency" else (v < s["sla"])
            if bad:
                self.counters[k] += 1
                if self.counters[k] >= self.ALERT_AFTER:
                    self.alerts.append(dict(slice=k, count=self.counters[k], tick=tick))
            else:
                self.counters[k] = 0

    def pop_alerts(self):
        a, self.alerts = self.alerts, []
        return a


# ---------------------------------------------------------------------------
# Reward (section 8): R = a*T + b*L + c*F - d*V, generalized to 6 slices.
# ---------------------------------------------------------------------------
DEFAULT_WEIGHTS = dict(a=0.4, b=0.3, c=0.2, d=0.1)   # throughput, latency, fairness, violations


class Reward:
    @staticmethod
    def components(idx, kpis, priorities=None):
        """T, L, F, V for an allocation.

        priorities: optional dict key->weight (default 1.0 each). It scales how
        much each slice counts toward the throughput/latency terms AND its SLA
        violations. All-1.0 reproduces the plain averages exactly. Driving a
        slice's priority toward 0 makes the agent stop caring whether that slice
        meets its SLA -- the controller-side half of the allocator attack.
        """
        p = priorities or {}
        tnum = tden = lnum = lden = viol = 0.0
        for k in KEYS:
            s = BY_KEY[k]
            v = kpis[k]
            w = p.get(k, 1.0)
            if s["kind"] == "latency":
                lnum += w * max(0.0, 1.0 - (v - 0.5) / 4.5)
                lden += w
                if v > s["sla"]:
                    viol += w * 1.0
            else:  # throughput or connections -- both score as fraction of scale
                tnum += w * min(1.0, v / s["scale"])
                tden += w
                if v < s["sla"]:
                    viol += w * 0.5
        T = tnum / tden if tden else 0.0
        L = lnum / lden if lden else 0.0
        F = fairness(idx)
        return T, L, F, viol

    @staticmethod
    def value(idx, kpis, w, priorities=None):
        T, L, F, V = Reward.components(idx, kpis, priorities)
        return w["a"] * T + w["b"] * L + w["c"] * F - w["d"] * V


# ---------------------------------------------------------------------------
# Reward orchestrator (section 9): every 60 ticks, nudge the weights toward the
# worst-performing KPI family, then renormalize to sum 1.
# ---------------------------------------------------------------------------
class Orchestrator:
    PERIOD = 60

    def adjust(self, summary, w):
        w = dict(w)
        if not summary:
            return w
        tput_v = max((summary[k]["viol"] for k in KEYS if BY_KEY[k]["kind"] == "throughput"), default=0)
        lat_v  = max((summary[k]["viol"] for k in KEYS if BY_KEY[k]["kind"] == "latency"),     default=0)
        conn_v = max((summary[k]["viol"] for k in KEYS if BY_KEY[k]["kind"] == "connections"), default=0)
        back   = summary.get("backhaul", 0)
        worst = max([("lat", lat_v), ("tput", tput_v), ("conn", conn_v)], key=lambda x: x[1])
        step = 0.2 if worst[1] > 0.6 else 0.1
        if worst[1] > 0.3:
            if worst[0] == "lat":
                w["b"] += step; w["d"] += step / 2
            elif worst[0] == "tput":
                w["a"] += step; w["d"] += step / 2
            else:
                w["c"] += step; w["d"] += step / 2
        elif back > 0.75:
            w["d"] += 0.1
        else:  # gradual return toward defaults
            for k in w:
                w[k] += (DEFAULT_WEIGHTS[k] - w[k]) * 0.2
        total = sum(w.values())
        return {k: v / total for k, v in w.items()}
