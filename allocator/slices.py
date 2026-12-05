"""Load the network slices from per-slice config files in config/slices/.

Each config/slices/<key>.conf is an INI file with a [slice] section -- the same
style as the ue*.conf files. This directory is the single source of truth: edit
a .conf (or drop in a new one) to change a slice, and both the simulator and the
POWDER bridge pick it up. Parsed with the stdlib configparser, no dependencies.

A slice's optional ``role`` field (default ``service``) separates the legitimate
tenant slices from adversary-controlled ones:

  role = service   -> a normal tenant slice the allocator serves (the default)
  role = attacker  -> an adversary-controlled slice. It is a real S-NSSAI/UE on
                      the testbed, but it is NOT part of the allocator's PRB
                      decision -- it is a telemetry source the SON/LLM
                      orchestrator reads, which is how the resource-allocator
                      attack reaches the controller. See allocator_attack.py.

Service slices are ordered by sst, so KEYS stays [embb, urllc, mmtc, v2x, video,
iot2] and lines up with the positional ACTIONS table in sim.py. Adding an
attacker slice does NOT change KEYS/N -- the 6-slice allocator is untouched.

kind: which KPI defines the slice's SLA
  throughput  -> Mbit/s, higher is better   (eMBB, Video)
  latency     -> ms, lower is better         (URLLC, V2X)
  connections -> device count, higher better (mMTC, IoT2)
"""
import configparser
import glob
import os

# config/slices/ sits next to the allocator/ folder; override with SLICES_DIR.
SLICES_DIR = os.environ.get(
    "SLICES_DIR",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "config", "slices"),
)


def _load_one(path):
    cp = configparser.ConfigParser()
    cp.read(path)
    if not cp.has_section("slice"):
        return None          # e.g. a ue*.conf srsUE config living in the same dir
    s = cp["slice"]
    scale = s.get("scale", "").strip()
    return dict(
        key=s["key"], name=s["name"], sst=int(s["sst"]), sd=s["sd"],
        dnn=s["dnn"], subnet=s["subnet"], gw=s["gateway"], tun=s["tun"],
        ue=int(s["ue"]), kind=s["kind"], sla=float(s["sla"]),
        scale=(float(scale) if scale else None), son_min=float(s["son_min"]),
        role=s.get("role", "service").strip().lower(),
    )


def _load_all(directory):
    files = sorted(glob.glob(os.path.join(directory, "*.conf")))
    if not files:
        raise FileNotFoundError(f"no slice config files in {directory}")
    slices = [s for s in (_load_one(f) for f in files) if s is not None]
    if not slices:
        raise FileNotFoundError(f"no [slice] config files in {directory}")
    return slices


def load_slices(directory=SLICES_DIR):
    """The legitimate (role=service) slices, ordered by sst. Back-compat API."""
    svc = [s for s in _load_all(directory) if s["role"] == "service"]
    svc.sort(key=lambda s: s["sst"])
    return svc


def load_attackers(directory=SLICES_DIR):
    """The adversary-controlled (role=attacker) slices, ordered by sst."""
    atk = [s for s in _load_all(directory) if s["role"] == "attacker"]
    atk.sort(key=lambda s: s["sst"])
    return atk


# --- the 6-slice service allocation (unchanged contract) ---
SLICES = load_slices()
KEYS = [s["key"] for s in SLICES]
BY_KEY = {s["key"]: s for s in SLICES}
N = len(SLICES)

# --- adversary slice(s): present on the testbed, outside the PRB decision ---
ATTACKERS = load_attackers()
ATTACKER = ATTACKERS[0] if ATTACKERS else None
ATTACKER_KEYS = [s["key"] for s in ATTACKERS]
