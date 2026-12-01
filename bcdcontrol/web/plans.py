"""Turn a frequency list or a trunked system into a plan for the add-only scanner writer.

The plan format is `bcdcontrol.scanner.program`'s; the writer validates it again and
truncates names to the scanner's 16 characters. Here we only choose what goes in and
explain what is left out:

- one scanner site per chosen site, with all its frequencies;
- one talkgroup group per category;
- TDMA talkgroups (RadioReference mode "T") are left out: the BCD996XT decodes P25
  Phase I only, so it can never play them;
- encrypted talkgroups (mode "E") are left out: the scanner can't play them. A lower-case
  "e" (partly encrypted) is kept.
"""

from __future__ import annotations

import json
from typing import Any

#: Scanner system types for trunked systems.
TRUNK_TYPES = {"P25S": "P25", "MOT": "Motorola"}
#: Commands are sent one by one, but keep a plan to a sane size.
MAX_PLAN_BYTES = 800_000
UNCATEGORISED = "Other"


class PlanError(ValueError):
    pass


def list_plan(
    flist: dict[str, Any],
    channels: list[dict[str, Any]],
    *,
    name: str = "",
    lockout: bool = False,
    quick_key: int | None = None,
) -> dict[str, Any]:
    """A conventional system made from a frequency list; one channel group per group name."""
    if not channels:
        raise PlanError("The frequency list has no channels")
    groups: dict[str, list[dict[str, Any]]] = {}
    for c in channels:
        groups.setdefault(c["group_name"] or flist["name"], []).append(
            {
                "name": c["name"] or f"{c['hz'] / 1e6:.4f}",
                "hz": c["hz"],
                "modulation": c["modulation"],
                "lockout": bool(c["lockout"]),
                "priority": bool(c["priority"]),
            }
        )
    return {
        "name": (name or flist["name"]).strip(),
        "type": "CNV",
        "lockout": lockout,
        "quick_key": quick_key,
        "groups": [{"name": g, "channels": chans} for g, chans in groups.items()],
    }


def system_plan(
    system: dict[str, Any],
    site_ids: list[int],
    *,
    name: str = "",
    categories: list[str] | None = None,
    lockout: bool = False,
    quick_key: int | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Return (plan, notes) for a trunked system. `categories` None means all of them."""
    stype = system["system_type"]
    if stype not in TRUNK_TYPES:
        raise PlanError(f"unknown system type {stype!r}")
    wanted_sites = set(site_ids)
    chosen = [s for s in system["site_list"] if s["id"] in wanted_sites]
    if len(chosen) != len(wanted_sites):
        raise PlanError("Unknown site for this system")
    notes: list[str] = []
    plan_sites = []
    for site in chosen:
        freqs = [int(hz) for hz in site["frequencies"] if hz]
        if not freqs:
            notes.append(f"Site {site['name']} has no frequencies and was left out.")
            continue
        if stype == "MOT" and any(hz < 806_000_000 for hz in freqs):
            raise PlanError(
                f"Site {site['name']} has frequencies below 806 MHz. Motorola sites there need "
                "a custom band plan, which isn't supported yet."
            )
        plan_sites.append(
            {
                "name": site["name"],
                "latitude": site.get("lat"),
                "longitude": site.get("lon"),
                "range_mi": site.get("range_mi"),
                "frequencies": freqs,
            }
        )
    if not plan_sites:
        raise PlanError("Choose at least one site with frequencies.")

    wanted = None if categories is None else set(categories)
    groups: dict[str, list[dict[str, Any]]] = {}
    tdma = encrypted = 0
    for tg in system["talkgroup_list"]:
        category = tg["category"] or UNCATEGORISED
        if wanted is not None and category not in wanted:
            continue
        mode = tg["mode"] or ""
        if "T" in mode:
            tdma += 1
            continue
        if "E" in mode:
            encrypted += 1
            continue
        groups.setdefault(category, []).append(
            {
                "tgid": tg["tgid"],
                "name": tg["alpha_tag"] or tg["description"] or str(tg["tgid"]),
                "lockout": False,
            }
        )
    if tdma:
        notes.append(
            f"{tdma} TDMA (P25 Phase II) talkgroup{'s were' if tdma != 1 else ' was'} left out: "
            "the BCD996XT decodes Phase I only."
        )
    if encrypted:
        notes.append(
            f"{encrypted} encrypted talkgroup{'s were' if encrypted != 1 else ' was'} left out."
        )
    plan = {
        "name": (name or system["name"]).strip(),
        "type": stype,
        "lockout": lockout,
        "quick_key": quick_key,
        "id_search": False,
        "sites": plan_sites,
        "groups": [{"name": c, "talkgroups": tgs} for c, tgs in groups.items()],
    }
    if len(json.dumps(plan)) > MAX_PLAN_BYTES:
        raise PlanError("That's too many talkgroups to send at once; choose fewer categories.")
    return plan, notes


def summary(plan: dict[str, Any]) -> dict[str, int]:
    if plan["type"] == "CNV":
        return {
            "groups": len(plan["groups"]),
            "channels": sum(len(g["channels"]) for g in plan["groups"]),
        }
    return {
        "sites": len(plan["sites"]),
        "frequencies": sum(len(s["frequencies"]) for s in plan["sites"]),
        "groups": len(plan["groups"]),
        "talkgroups": sum(len(g["talkgroups"]) for g in plan["groups"]),
    }


def outcome(raw: list[str]) -> str:
    """What a failed run left behind, from the writer's raw exchanges."""
    created = [line for line in raw if line.startswith("CSY,") and "-> CSY,-" not in line]
    if not created:
        return "Nothing was written."
    if any(line.startswith("DSY,") and line.endswith("-> DSY,OK") for line in raw):
        return "The partly written system was deleted again; nothing else was changed."
    return (
        "The partly written system could not be deleted again: delete it on the scanner "
        "(nothing else was changed)."
    )
