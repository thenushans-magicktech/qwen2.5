"""Export rooms + backend intake preferences for the MagickTech backend rule engine (fine-tune run 3, part C).

    python3 finetune/real_rooms_export.py OUT.jsonl [--briefs 2] [--gen-seed 101]

One line per job: {"id", "kind": "real"|"gen", "scene": {nodes, rootNodeIds}, "prefs": {backend intake keys}}.
Rooms: the real Magickhome rooms (mongo_dataset.load_rooms, READ-ONLY DB) + the generated rooms of rules.jsonl
(same seed -> same room). Item AND annotation nodes are stripped, so the rule engine decides the sink / hob
itself (a Water / Gas annotation would otherwise fix them while the prompt does not show it).
Preferences use only the intake keys the backend's AI prompt reads (magick-ai/preferences.ts toPreferences):
kitchenType, budgetTier, hobFuel, appliancesRequired, householdSize, cookingIntensity.
No personal data: geometry + preference values only.
"""
from __future__ import annotations

import argparse
import json
import random
import sys

import common  # noqa: F401  (sets sys.path)
from common import DATA, read_jsonl
from rooms import random_room
from scene_parser import strip_items

KT = ["l_shape", "u_shape", "straight"]
FUEL = ["Cylinder LPG", "Piped Gas", "Induction"]
BUDGET = ["Essential", "Premium", "Luxury"]
APPS = [None, ["hob", "chimney", "sink"], ["hob", "chimney", "sink", "microwave"], ["hob", "chimney", "sink", "oven"],
        ["hob", "chimney", "sink", "oven", "microwave"]]


def clean_scene(doc: dict) -> dict:
    d = strip_items(doc, lambda n: n.get("type") in ("item", "annotation"))
    sc = d["scene"]
    return {"nodes": sc["nodes"], "rootNodeIds": sc.get("rootNodeIds") or []}


def walls_of(scene: dict) -> int:
    return sum(1 for n in scene["nodes"].values() if isinstance(n, dict) and n.get("type") == "wall")


def random_intake(rng: random.Random, walls: int, saved: dict | None = None) -> dict:
    kts = [k for k in KT if not (k == "u_shape" and walls < 3)]
    p = {"kitchenType": rng.choices(kts, weights=[45, 40, 15][:len(kts)])[0],
         "budgetTier": rng.choices(BUDGET, weights=[45, 40, 15])[0]}
    if rng.random() < 0.85:
        p["hobFuel"] = rng.choices(FUEL, weights=[55, 30, 15])[0]
    a = rng.choices(APPS, weights=[40, 25, 15, 10, 10])[0]
    if a:
        p["appliancesRequired"] = a
    if rng.random() < 0.5:
        p["householdSize"] = rng.choice(["1-2", "3-4", "5+"])
    if rng.random() < 0.4:
        p["cookingIntensity"] = rng.choice(["Heavy", "Light"])
    for k, v in (saved or {}).items():  # the room's own saved choices win (only valid values)
        if k == "kitchenType" and v in KT and not (v == "u_shape" and walls < 3):
            p[k] = v
        elif k == "budgetTier" and v in BUDGET:
            p[k] = v
        elif k == "hobFuel" and isinstance(v, str) and v.strip().lower() in ("cylinder lpg", "piped gas", "induction"):
            p[k] = {"cylinder lpg": "Cylinder LPG", "piped gas": "Piped Gas", "induction": "Induction"}[v.strip().lower()]
    return p


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--briefs", type=int, default=2)
    ap.add_argument("--gen-seed", type=int, default=101)
    ap.add_argument("--max-real", type=int, default=300)
    args = ap.parse_args()
    jobs = []
    from mongo_dataset import load_rooms, mongo_db
    for room in load_rooms(mongo_db(), args.max_real):
        sc = clean_scene(room["doc"])
        n = walls_of(sc)
        for b in range(args.briefs + 1):
            rng = random.Random(f"run3-{room['id']}-{b}")
            jobs.append({"id": f"real-{room['id']}-b{b}", "kind": "real", "scene": sc,
                         "prefs": random_intake(rng, n, room["prefs"] if b == 0 else None)})
    for r in read_jsonl(DATA / "rules.jsonl"):
        i = int(r["id"].rsplit("-", 1)[1])
        rng = random.Random(args.gen_seed * 1_000_003 + i)
        room = random_room(rng, r["id"])
        sc = clean_scene(room.build())
        jobs.append({"id": f"gen-s{args.gen_seed}-{i:05d}", "kind": "gen", "scene": sc,
                     "prefs": random_intake(random.Random(f"run3-gen-{i}"), walls_of(sc))})
    with open(args.out, "w", encoding="utf-8") as f:
        for j in jobs:
            f.write(json.dumps(j) + "\n")
    print(f"{len(jobs)} jobs -> {args.out} (real {sum(j['kind'] == 'real' for j in jobs)}, gen {sum(j['kind'] == 'gen' for j in jobs)})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
