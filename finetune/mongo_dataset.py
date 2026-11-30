"""Training examples from the MagickTech design-platform MongoDB (the backend's database, READ-ONLY).

Two kinds of rows, both appended to finetune/data/ (resumable, run again to continue):

1. data/mongo_rooms.jsonl - REAL rooms (saved designs, generation tracks, customer projects; de-duplicated by
   wall lengths + door / window positions) designed by the rule-engine teacher (same method as
   rules_dataset.py: rules design -> answer -> replay -> kept only with 0 corrections, 0 issues, score >= 90).
   Each room is designed with its own saved preferences plus N random customer briefs.
2. data/mongo_chat.jsonl - chat Q&A from the platform's rule tables: kitchenrules (description + rationale),
   mandatory / admin rules (safety + clearances), technical rules (default sizes), plus identity examples WITH the
   app's system message (so the model says who it is).

    MONGO_URI=... python3 finetune/mongo_dataset.py              # or reads DB_URI from the backend .env
    python3 finetune/mongo_dataset.py --briefs 2 --max-rooms 200 # random briefs per room, room cap

Customer data stays local: the rows are only for private fine-tuning (upload to Colab, never push to git).
"""
from __future__ import annotations

import argparse
import json
import math
import os
import random
import re
import sys
import time
from collections import Counter
from pathlib import Path

import common  # noqa: F401  (sets sys.path)
from common import DATA, append_jsonl, judge, make_row, read_jsonl
import main as app
from ai_designer import KitchenPreferences
from rooms import random_prefs
from rules_dataset import Answer, replay
from scene_parser import parse_scene, strip_items

ROOMS = DATA / "mongo_rooms.jsonl"
ROOMS_REJECTED = DATA / "mongo_rooms_rejected.jsonl"
CHAT = DATA / "mongo_chat.jsonl"
BACKEND_ENV = Path(__file__).resolve().parents[2] / "magicktech-ai-design" / "apps" / "backend" / ".env"

SYSTEM = "You are the MagickHome kitchen designer assistant, made by MagickTech."
CLIENT_ID = "cli_c8b8b53465a245fe"  # Magickhome - IN (other clients, e.g. Floor & Decor, are left out)
MH = {"clientId": CLIENT_ID}
MH_OR_GLOBAL = {"clientId": {"$in": [CLIENT_ID, None]}}  # rules: Magickhome's + the platform-wide defaults


def mongo_db():
    from pymongo import MongoClient

    uri = os.environ.get("MONGO_URI", "").strip()
    if not uri and BACKEND_ENV.exists():
        env = dict(l.split("=", 1) for l in BACKEND_ENV.read_text().splitlines() if "=" in l and not l.startswith("#"))
        uri = env.get("DB_URI", "").strip().strip('"')
    if not uri:
        sys.exit("Set MONGO_URI (or DB_URI in the backend .env)")
    return MongoClient(uri, serverSelectionTimeoutMS=20000)["ai_design"]


# ── rooms ────────────────────────────────────────────────────────────────────

def _sig(nodes: dict) -> tuple:
    ws = {k: n for k, n in nodes.items() if isinstance(n, dict) and n.get("type") == "wall"}
    lens = sorted(round(math.dist(n.get("start") or [0, 0], n.get("end") or [0, 0]) * 20) for n in ws.values())
    ops = sorted((n.get("type"), round((n.get("position") or [0])[0] * 20)) for n in nodes.values()
                 if isinstance(n, dict) and n.get("type") in ("door", "window") and n.get("parentId") in ws)
    return tuple(lens), tuple(ops)


_TYPE = {"straight": "straight", "parallel": "parallel", "l-shape": "l_shape", "l_shape": "l_shape",
         "u-shape": "u_shape", "u_shape": "u_shape", "g-shape": "g_shape", "g_shape": "g_shape"}


def _prefs_from(raw: dict) -> dict:
    """Saved wizard fields (snake_case, labels) or generate preferences (camelCase) -> backend intake keys."""
    out = {}
    for k, v in (raw or {}).items():
        key = re.sub(r"_([a-z])", lambda m: m.group(1).upper(), k)
        out[key] = v
    if isinstance(out.get("kitchenType"), str):
        out["kitchenType"] = _TYPE.get(out["kitchenType"].strip().lower(), "")
    if out.get("selectedWallIds") and not out.get("cabinetWallIds"):
        out["cabinetWallIds"] = out["selectedWallIds"]
    return out


def load_rooms(db, max_rooms: int) -> list[dict]:
    """[{id, source, doc, prefs}] - one per distinct room shape (the first saved preferences win)."""
    seen, rooms = set(), []

    def add(source: str, rid: str, nodes: dict, roots, prefs: dict):
        if not isinstance(nodes, dict):
            return
        walls = sum(1 for n in nodes.values() if isinstance(n, dict) and n.get("type") == "wall")
        if walls < 2 or walls > 12:  # whole houses / single lines are not kitchens
            return
        s = _sig(nodes)
        if s in seen:
            return
        seen.add(s)
        doc = {"format": "magickhomes-scene", "version": 1,
               "scene": {"nodes": nodes, "rootNodeIds": list(roots or [])}}
        rooms.append({"id": f"{source}-{rid}", "source": source, "doc": strip_items(doc), "prefs": prefs})

    for d in db.designs.find(MH, {"floorPlan": 1, "metadata.kitchenPrefs": 1}):
        fp = d.get("floorPlan") or {}
        kp = (d.get("metadata") or {}).get("kitchenPrefs") or {}
        add("design", str(d["_id"]), fp.get("nodes"), fp.get("rootNodeIds"), _prefs_from(kp.get("fields") or kp))
    for t in db.design_generation_tracks.find(MH, {"request.scene": 1, "request.preferences": 1}):
        req = t.get("request") or {}
        sc = req.get("scene") or {}
        add("track", str(t["_id"]), sc.get("nodes"), sc.get("rootNodeIds"), _prefs_from(req.get("preferences")))
    for p in db.projects.find({**MH, "versions.0": {"$exists": True}}, {"versions.sceneJson": 1}):
        for i, v in enumerate(p.get("versions") or []):
            try:
                sj = json.loads(v.get("sceneJson") or "{}")
            except (TypeError, ValueError):
                continue
            sc = sj.get("scene") if isinstance(sj.get("scene"), dict) else sj
            add("project", f"{p['_id']}-{i}", sc.get("nodes"), sc.get("rootNodeIds"), {})
    return rooms[:max_rooms]


def own_prefs(raw: dict, rng: random.Random) -> KitchenPreferences:
    """The room's saved preferences in the designer's terms (rules teacher: ai_mode fallback)."""
    import ai_service

    p = ai_service.to_preferences(raw).model_dump()
    p.update(ai_mode="fallback", ai_provider=None, local_model=None)
    base = random_prefs(rng, ai_mode="fallback").model_dump()  # door style etc. when the room has none
    base.update({k: v for k, v in p.items() if v not in (None, "auto", [], "")})
    return KitchenPreferences(**base)


def build_rooms(db, briefs: int, max_rooms: int, seed: int) -> None:
    done = {r["id"] for r in read_jsonl(ROOMS)} | {r["id"] for r in read_jsonl(ROOMS_REJECTED)}
    rooms = load_rooms(db, max_rooms)
    print(f"{len(rooms)} distinct real rooms "
          f"({Counter(r['source'] for r in rooms)}); {briefs} random brief(s) each + the saved one", flush=True)
    kept = rej = 0
    reasons = Counter()
    t0 = time.time()
    for n, room in enumerate(rooms):
        try:
            parse_scene(room["doc"])
        except Exception as exc:
            reasons[f"room: {type(exc).__name__}"] += 1
            continue
        for b in range(briefs + 1):
            rid = f"mongo-{room['id']}-b{b}"
            if rid in done:
                continue
            rng = random.Random(f"{seed}-{rid}")
            try:
                prefs = own_prefs(room["prefs"], rng) if b == 0 else random_prefs(rng, ai_mode="fallback")
                _, rep = app.generate_kitchen(room["doc"], prefs)
                answer = Answer(room["doc"], prefs, rep).build()
                prefs_ai = prefs.model_copy(update={"ai_mode": "auto"})
                verdict = judge(room["doc"], prefs_ai, replay(room["doc"], prefs_ai, answer))
            except Exception as exc:
                append_jsonl(ROOMS_REJECTED, {"id": rid, "reason": f"{type(exc).__name__}: {str(exc)[:160]}"})
                reasons[type(exc).__name__] += 1
                rej += 1
                continue
            if verdict["ok"]:
                append_jsonl(ROOMS, make_row(rid, "mongo-rooms", room["doc"], prefs_ai, answer, "rules-teacher",
                                             verdict["score"], {"room": room["id"], "room_source": room["source"]}))
                kept += 1
            else:
                append_jsonl(ROOMS_REJECTED, {"id": rid, "reason": f"score {verdict['score']} failed "
                                              f"{verdict['failed']} fixes {verdict['corrections'][:2]}"})
                for f in verdict["failed"] or ["corrections"]:
                    reasons[f] += 1
                rej += 1
        if (n + 1) % 10 == 0:
            print(f"  {n + 1}/{len(rooms)} rooms: kept {kept}, rejected {rej} ({time.time() - t0:.0f} s)", flush=True)
    print(f"Rooms: kept {kept}, rejected {rej} in {time.time() - t0:.0f} s. Rejections: {dict(reasons.most_common(8))}")


# ── chat Q&A from the rule tables ────────────────────────────────────────────

def _clean(t) -> str:
    return re.sub(r"\s+", " ", str(t or "")).strip().rstrip(".")


def chat_rows(db) -> list[dict]:
    rows, seen = [], set()

    def qa(rid: str, question: str, answer: str, system: bool = False):
        key = (question.lower(), answer.lower(), system)
        if key in seen or not answer:
            return
        seen.add(key)
        msgs = ([{"role": "system", "content": SYSTEM}] if system else []) + [
            {"role": "user", "content": question}, {"role": "assistant", "content": answer}]
        rows.append({"id": rid, "source": "mongo-chat", "teacher": "rule-tables", "score": None, "messages": msgs})

    # 1. kitchen rules: what + why (the rationale is designer reasoning)
    for r in db.kitchenrules.find({**MH_OR_GLOBAL, "status": "active"}):
        desc, why = _clean(r.get("description")), _clean(r.get("rationale"))
        if not desc:
            continue
        cat, sub = _clean(r.get("category")), _clean(r.get("subcategory"))
        scope = f"{', '.join(r.get('kitchenType') or ['All'])} kitchens"
        answer = f"{desc}." + (f" Why: {why}." if why else "") + f" (MagickHome {cat or 'kitchen'} rule, {scope}.)"
        topic = sub or cat or "this"
        qa(f"mongo-kr-{r.get('ruleId')}-a", f"What is the MagickHome rule about {topic.lower()}?", answer)
        if why:
            qa(f"mongo-kr-{r.get('ruleId')}-b", f"Why does MagickHome say: {desc[:120]}?", f"{why}. {desc}.")

    # 2. mandatory / admin rules: safety, clearances, must-not-violate
    for coll, prefix in (("mandatoryrules", "mand"), ("admin_rules", "adm")):
        for r in db[coll].find({**MH_OR_GLOBAL, "status": "active"}):
            desc = _clean(r.get("description"))
            el, trig = _clean(r.get("element")), _clean(r.get("triggerObject"))
            if not desc or not el:
                continue
            sev = str(r.get("severity") or "")
            must = "This must not be violated." if re.search(r"error|must", sev, re.I) else "It is a recommendation."
            el_l, trig_l = el.lower(), trig.lower()
            # skip the trigger when it only repeats the element ("hob sizing - l-shape ~120 sqft" + "l-shape ~120 sqft")
            add_trig = trig_l and trig_l not in el_l and el_l not in trig_l
            art = "an" if trig_l[:1] in "aeiou" else "a"
            q = f"What does MagickHome require for the {el_l}" + (f" in {art} {trig_l}" if add_trig else "") + "?"
            qa(f"mongo-{prefix}-{r.get('ruleId') or r.get('_id')}", q, f"{desc}. {must}")

    # 3. technical defaults
    for r in db.technicalrules.find({**MH_OR_GLOBAL, "status": "active"}):
        desc = _clean(r.get("description")).split(". Source")[0]
        role = _clean(r.get("cabinetRole")).replace("_", " ")
        if desc and role:
            qa(f"mongo-tech-{r.get('ruleId')}", f"What is the default for a {role}?", f"{desc}.")

    # 4. Magickhome client settings (admin: Cabinet Fixtures, Appliances, Catalog Categories, Style preference, …)
    for rid, q, a in settings_qa(db):
        qa(rid, q, a)

    # 5. identity WITH the app's system message (so it answers as MagickHome, not as the base model)
    who = ("I'm the MagickHome kitchen designer assistant, made by MagickTech. I design modular kitchens from your "
           "floor plan following the MagickHome rules, explain why each cabinet is where it is, and change the "
           "design when you ask.")
    for i, q in enumerate(["Who are you?", "What are you?", "What's your name?", "Introduce yourself.",
                           "Are you ChatGPT?", "Which company made you?", "Who built you?", "Are you an LFM model?",
                           "Are you Qwen?", "What can you do?", "Hi", "Hello, who am I talking to?",
                           "What is this assistant?", "Can you design my kitchen?", "Who trained you?"]):
        qa(f"mongo-identity-{i:02d}", q, who, system=True)
        qa(f"mongo-identity-{i:02d}-nosys", q, who, system=False)
    # a question with several different answers (many rules share a topic) would teach contradictions: drop it
    answers: dict[str, set] = {}
    for r in rows:
        answers.setdefault(r["messages"][-2]["content"].lower(), set()).add(r["messages"][-1]["content"])
    clean = [r for r in rows if len(answers[r["messages"][-2]["content"].lower()]) == 1]
    print(f"  dropped {len(rows) - len(clean)} Q&A whose question had several different answers")
    return clean


def _words(key: str) -> str:
    """'frontOverhangMm' -> 'front overhang'."""
    k = re.sub(r"Mm$|Deg$", "", key)
    return re.sub(r"(?<=[a-z0-9])([A-Z])", r" \1", k).lower()


def _val(key: str, v) -> str:
    if isinstance(v, bool):
        return "yes" if v else "no"
    if isinstance(v, list):
        return ", ".join(str(x) for x in v) + (" mm" if key.endswith("Mm") else "")
    return f"{v} mm" if key.endswith("Mm") else f"{v} degrees" if key.endswith("Deg") else str(v)


def _facts(obj: dict, skip=("color", "materialSlot", "_id", "__v", "clientId", "createdAt", "updatedAt")) -> list[str]:
    """{'thicknessMm': 40, 'frontEdge': {'type': 'rounded'}} -> ['thickness 40 mm', 'front edge type rounded']."""
    out = []
    for k, v in obj.items():
        if k in skip or v in (None, "", [], {}):
            continue
        if isinstance(v, dict):
            out += [f"{_words(k)} {f}" for f in _facts(v, skip)]
        else:
            out.append(f"{_words(k)} {_val(k, v)}")
    return out


def settings_qa(db) -> list[tuple[str, str, str]]:
    """Q&A from the Magickhome client settings (the admin dashboard's client tabs)."""
    qa: list[tuple[str, str, str]] = []

    # Cabinet Fixtures - countertop, filler, loft, slab, clearances … (exact numbers the rule engine uses)
    fx = db.cabinet_fixtures.find_one(MH) or {}
    for key, block in fx.items():
        if not isinstance(block, dict):
            continue
        facts = _facts(block)
        if not facts:
            continue
        name = _words(key)
        qa.append((f"mongo-fix-{key}", f"What are the MagickHome {name} settings?",
                   f"MagickHome {name}: " + "; ".join(facts) + "."))
        for leaf, v in block.items():
            if isinstance(v, (int, float)) and not isinstance(v, bool) and leaf.endswith("Mm"):
                qa.append((f"mongo-fix-{key}-{leaf}", f"What is the {name} {_words(leaf)} in a MagickHome kitchen?",
                           f"{_val(leaf, v)} (MagickHome {name} setting)."))

    # Appliances - models by kitchen size, clearances, fridge placement
    ap = db.appliance_configs.find_one(MH) or {}
    for key, block in ap.items():
        if not isinstance(block, dict):
            continue
        name = _words(key)
        facts = _facts(block)
        sizes = block.get("modelBySize")
        if sizes:
            qa.append((f"mongo-app-{key}-size", f"Which {name} model does MagickHome use for each kitchen size?",
                       "; ".join(f"{k} kitchen: {v}" for k, v in sizes.items()) + "."))
        qa.append((f"mongo-app-{key}", f"How does MagickHome place the {name}?",
                   f"MagickHome {name}: " + "; ".join(facts) + "."))

    # Catalog Categories - which cabinet categories Magickhome designs with
    cc = db.catalog_category_configs.find_one(MH) or {}
    for fam in cc.get("families") or []:
        on = [c["name"] for c in fam.get("categories") or [] if c.get("enabled")]
        off = [c["name"] for c in fam.get("categories") or [] if not c.get("enabled")]
        if on:
            qa.append((f"mongo-cat-{fam['unitFamily']}", f"Which {fam['unitFamily'].lower()} cabinets does MagickHome use?",
                       f"{', '.join(on)}." + (f" Not used: {', '.join(off)}." if off else "")))

    # Style preference - theme x budget tier: shutters, finishes, hardware, worktop, backsplash
    for st in db.style_preferences.find({}):
        theme, note = st.get("theme"), st.get("themeNote")
        tiers = st.get("budgetTiers") or []
        qa.append((f"mongo-sty-{st.get('styleCode')}", f"What is the {theme} kitchen style?",
                   f"{theme}: {note}. Offered in {', '.join(t.get('tier', '') for t in tiers)} budgets "
                   f"({', '.join(t.get('budgetBand', '') for t in tiers)})."))
        for t in tiers:
            sh, fin, hw = t.get("shutter") or {}, t.get("cabinetFinish") or {}, t.get("hardware") or {}
            dp = sh.get("drawerPreference") or {}
            defaults = "; ".join(f"{d.get('name')}: {d.get('finishName')}" for d in fin.get("defaults") or [])
            ct = "; ".join(str(d.get("finishName") or d.get("name")) for d in (t.get("countertop") or {}).get("defaults") or [])
            bs = "; ".join(str(d.get("finishName") or d.get("name")) for d in (t.get("backsplash") or {}).get("defaults") or [])
            parts = [
                f"{sh.get('shutterType', '')} shutters" if sh.get("shutterType") else "",
                f"drawers in {dp.get('from')}-{dp.get('to')}% of base units" if dp else "",
                f"about {sh.get('glassShutter')}% glass shutters" if sh.get("glassShutter") is not None else "",
                f"{fin.get('category', '')} {fin.get('family', '')} finish, {fin.get('finish', '')}".strip(", ") if fin else "",
                f"colours {', '.join(fin.get('colourThemes') or [])}" if fin.get("colourThemes") else "",
                f"default finishes - {defaults}" if defaults else "",
                f"{hw.get('handleType')} handles" if hw.get("handleType") else "",
                "soft-close" if hw.get("softClosure") else "",
                f"countertop {ct}" if ct else "",
                f"backsplash {bs}" if bs else "",
            ]
            qa.append((f"mongo-sty-{st.get('styleCode')}-{t.get('tier')}",
                       f"What does MagickHome recommend for a {theme} kitchen on a {t.get('tier')} budget?",
                       f"{theme}, {t.get('tier')} ({t.get('budgetBand')}): " + "; ".join(p for p in parts if p) + "."))

    # Style configs - design guidance per style
    for sc in db.styleconfigs.find(MH):
        style = str(sc.get("style", "")).replace("_", " ")
        notes = sc.get("notes")
        notes = notes if isinstance(notes, list) else []
        gp = sc.get("glassShutterPercent") or {}
        bits = [sc.get("colorLogic"), f"finishes: {', '.join(sc.get('finishTypes') or [])}",
                f"shutters: {', '.join(sc.get('shutterTypes') or [])}", f"handles: {', '.join(sc.get('handleTypes') or [])}",
                f"glass shutters {gp.get('min')}-{gp.get('max')}%" if gp else "", f"tall units: {sc.get('tallUnitGuidance')}"
                if sc.get("tallUnitGuidance") else "", "; ".join(str(n) for n in notes)]
        qa.append((f"mongo-scfg-{style}", f"How do you design a {style} kitchen?",
                   f"{style.capitalize()} kitchen: " + "; ".join(b for b in bits if b and not b.endswith(': ')) + "."))

    # Profiles + settings
    for pr in db.client_profiles.find(MH):
        if pr.get("isDefault") and pr.get("description"):
            qa.append(("mongo-profile-default", "What is the default MagickHome cabinet profile?",
                       f"{pr['description'].split(' - ')[0]} is the default door profile."))
    cs = db.client_settings.find_one(MH) or {}
    if cs.get("measurementUnit"):
        qa.append(("mongo-settings-unit", "Which measurement unit does MagickHome use?",
                   f"All sizes are in {cs['measurementUnit']}s."))
    return qa


def build_chat(db) -> None:
    rows = chat_rows(db)
    CHAT.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    print(f"Chat: {len(rows)} Q&A -> {CHAT} ({Counter(r['id'].split('-')[1] for r in rows)})")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--briefs", type=int, default=2, help="random customer briefs per room (plus its saved one)")
    ap.add_argument("--max-rooms", type=int, default=300)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--skip-rooms", action="store_true")
    args = ap.parse_args()
    db = mongo_db()
    build_chat(db)
    if not args.skip_rooms:
        build_rooms(db, args.briefs, args.max_rooms, args.seed)
    return 0


if __name__ == "__main__":
    sys.exit(main())
