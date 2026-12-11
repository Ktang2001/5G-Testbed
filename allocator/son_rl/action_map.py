"""
action_map.py
=============
Canonical resource-allocation action space for the SON-RL-Orchestrator
controller, plus conversion from a chosen slice split into the per-slice
min/max PRB policy ratios that the POWDER harness writes into gnb.yaml.

Slices (FIXED order): eMBB, URLLC, mMTC.

A single "action" is a resource split (percentages that sum to 100):
    (embb_pct, urllc_pct, mmtc_pct)

The action space is deliberately restricted (report Sec 3.1.3):
    eMBB  in {20, 30, 40, 50, 60} %
    URLLC in {20, 25, 30, 35, 40} %
    mMTC  = 100 - eMBB - URLLC, and must be >= MMTC_MIN

The INDEX of a split in ACTIONS is its *action id* — the same id used by the
Q-table columns (q_agent) and by the SON mask (son_filter). Keep this file the
single source of the action space on BOTH the simulator and POWDER, so a
Q-table trained in simulation maps onto the hardware controller with no
re-indexing.
"""
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

SLICES: Tuple[str, str, str] = ("eMBB", "URLLC", "mMTC")

EMBB_CHOICES: Tuple[int, ...] = (20, 30, 40, 50, 60)
URLLC_CHOICES: Tuple[int, ...] = (20, 25, 30, 35, 40)
MMTC_MIN: int = 10  # SON hard floor for mMTC; also bounds the action space

Split = Tuple[int, int, int]


def enumerate_actions() -> List[Split]:
    """Return the fixed, ordered list of valid (eMBB, URLLC, mMTC) splits."""
    actions: List[Split] = []
    for embb in EMBB_CHOICES:
        for urllc in URLLC_CHOICES:
            mmtc = 100 - embb - urllc
            if mmtc >= MMTC_MIN:
                actions.append((embb, urllc, mmtc))
    return actions


ACTIONS: List[Split] = enumerate_actions()
N_ACTIONS: int = len(ACTIONS)


@dataclass
class SlicePolicy:
    """Policy for one slice, matching the fields the POWDER loop enforces."""
    min_prb_policy_ratio: int  # floor (%)
    max_prb_policy_ratio: int  # cap (%)
    priority: int

    def as_dict(self) -> Dict[str, int]:
        return {
            "min_prb_policy_ratio": self.min_prb_policy_ratio,
            "max_prb_policy_ratio": self.max_prb_policy_ratio,
            "priority": self.priority,
        }


def split_to_policy(
    split: Split,
    priorities: Optional[Dict[str, int]] = None,
    cap_mode: str = "hard",
) -> Dict[str, Dict[str, int]]:
    """Convert a chosen split into per-slice min/max PRB policy ratios.

    Parameters
    ----------
    split : (embb_pct, urllc_pct, mmtc_pct)
        The allocation chosen by the Q-agent (percentages summing to 100).
    priorities : optional {slice_name: priority}
        Scheduling priority per slice. If omitted, every slice gets priority 1.
        To make priority track the adaptive weights, pass the orchestrator's
        weight ranking here (highest weight -> highest priority).
    cap_mode : "hard" | "soft"
        "hard" -> max == min == share (a fixed slice ratio, strongly enforced).
        "soft" -> min == share, max == 100 (slice may borrow idle PRBs).

    Returns
    -------
    {slice_name: {min_prb_policy_ratio, max_prb_policy_ratio, priority}}
    ready to merge into gnb.yaml.
    """
    if cap_mode not in ("hard", "soft"):
        raise ValueError("cap_mode must be 'hard' or 'soft'")
    if priorities is None:
        priorities = {s: 1 for s in SLICES}
    policy: Dict[str, Dict[str, int]] = {}
    for name, share in zip(SLICES, split):
        floor = int(share)
        cap = int(share) if cap_mode == "hard" else 100
        policy[name] = SlicePolicy(
            min_prb_policy_ratio=floor,
            max_prb_policy_ratio=cap,
            priority=int(priorities.get(name, 1)),
        ).as_dict()
    return policy


def write_into_gnb_yaml(policy: Dict[str, Dict[str, int]], gnb_yaml_path: str) -> str:
    """Merge a policy dict into an existing gnb.yaml in place (requires PyYAML).

    If the POWDER harness already has its own gnb.yaml writer, skip this and
    hand `policy` to that writer instead — this is just a convenience.
    """
    import yaml  # local import so the module works without PyYAML installed

    with open(gnb_yaml_path, "r") as f:
        cfg = yaml.safe_load(f) or {}
    cfg.setdefault("slice_policy", {})
    for name, p in policy.items():
        cfg["slice_policy"][name] = p
    with open(gnb_yaml_path, "w") as f:
        yaml.safe_dump(cfg, f, sort_keys=False)
    return gnb_yaml_path


if __name__ == "__main__":
    print(f"{N_ACTIONS} valid actions:")
    for i, a in enumerate(ACTIONS):
        print(f"  [{i:2d}] eMBB={a[0]:>2} URLLC={a[1]:>2} mMTC={a[2]:>2}")
    print("\nExample policy for action 0:")
    print(split_to_policy(ACTIONS[0]))
