"""Rule mastery set for magick-qwen run 3: EVERY MagickHome rule, exactly, bound to its id.

    python3 finetune/rule_mastery.py              # -> data/rule_mastery.jsonl + data/rule_mastery_stats.json
    python3 finetune/rule_mastery.py --refresh    # re-read the rule tables from MongoDB first (read-only)
    python3 finetune/merge.py --run3              # merges it (x --rule-weight) into train / val

Why: run 2 answered "What does rule R45 say?" with the most common template (~20 rules share "In a <size>
<shape> kitchen ... set the <unit> width to <n> mm"). Each rule had ~3 rows; long design rows dominated the tokens.

Sources (nothing else is a rule):
  * Excel rule book Kitchen_Rule_Engine_V1_Dev (3).xlsx, sheet Rules: R1-R81 (= S.No) - text, type, priority, scope,
    rationale, on_violation_message, trigger, mfg_subcategory ... (identical to Mongo kitchenrules R1-R81, checked).
  * MongoDB ai_design (Magickhome cli_c8b8b53465a245fe + global), cached in data/rule_sources_mongo.json:
    kitchenrules 129-145 (platform SOFT scoring rules), mandatoryrules (mand-excel-0001..0240, error = HARD,
    warning = SOFT), technicalrules (tech-*). admin_rules are the same texts as mandatory/technical (deduped, not used).

Row kinds per rule (each answer that quotes a rule quotes it EXACTLY, always "<id>: <text>"):
  recall (5 phrasings, rotated system messages), reverse (attribute / quote -> id), contrast + compare (look-alike
  rules), cloze (the number), true/false (exact text vs a look-alike's text / a changed number), application
  (sizes / yes-no for the rule book), strictness (HARD / SOFT / DERIVE + priority), why, violation, scope, lists,
  no-inventing (ids that do not exist).
"""
from __future__ import annotations

import argparse
import difflib
import json
import random
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
XLSX = HERE.parent / "Kitchen_Rule_Engine_V1_Dev (3).xlsx"
MONGO_CACHE = DATA / "rule_sources_mongo.json"
OUT = DATA / "rule_mastery.jsonl"
CLIENT_ID = "cli_c8b8b53465a245fe"

HELPFUL = "You are a helpful assistant."
APP_SYSTEM = "You are the MagickHome kitchen designer assistant, made by MagickTech."
APP_SHORT = APP_SYSTEM + " Answer in short, friendly sentences."
SYSTEMS = [None, None, HELPFUL, APP_SYSTEM, APP_SHORT]
RECALL_SYSTEMS = [None, None, HELPFUL, APP_SYSTEM, APP_SHORT]  # one recall row of each per rule

N_EXCEL, PLATFORM = 81, range(129, 146)
BAND = {"Small": (60, 80), "Medium": (81, 120), "Large": (121, 180)}
UNIT_SHORT = {"Base Hob Unit": "hob unit", "Base Sink Unit": "sink unit", "Base Spice Pullout": "spice pull-out",
              "Base Cylinder Unit": "cylinder unit", "Blind Corner Unit": "blind corner unit"}
SHAPE_SAY = {"L-Shape": ["L-shape", "L-shaped", "L-Shape"], "U-Shape": ["U-shape", "U-shaped", "U-Shape"],
             "Straight": ["straight", "single-wall (straight)", "Straight"], "Parallel": ["parallel", "galley (parallel)", "Parallel"]}
rng = random.Random(45)


def clean(t) -> str:
    s = re.sub(r"\s+", " ", str(t if t is not None else "")).strip()
    return "" if s.lower() in ("none", "nan", "null") else s


def dot(t: str) -> str:
    t = clean(t)
    return t if not t or t[-1] in ".!?" else t + "."


def fix_mand(t: str) -> str:
    """Undo the DB's doubled replacements ("Blind Blind Corner Unit (L/R) (L/R)s", "Base Base ... Unit Unit")."""
    t = re.sub(r"Blind Blind Corner Unit \(L/R\) \(L/R\)s\b", "Blind Corner Units (L/R)", t)
    t = re.sub(r"Blind Blind Corner Unit \(L/R\) \(L/R\)", "Blind Corner Unit (L/R)", t)
    t = t.replace("Base Base Wicker Basket Unit Unit", "Base Wicker Basket Unit")
    return t


# ── loading ─────────────────────────────────────────────────────────────────

def refresh_cache() -> None:
    sys.path.insert(0, str(HERE))
    from mongo_dataset import mongo_db  # reads DB_URI from the backend .env (never printed); read-only
    db = mongo_db()
    q = {"clientId": {"$in": [CLIENT_ID, None]}}
    drop = {"_id", "createdAt", "updatedAt", "__v", "createdBy", "lastModified", "createdDate"}
    out = {c: [{k: v for k, v in d.items() if k not in drop} for d in db[c].find(q)]
           for c in ("kitchenrules", "mandatoryrules", "technicalrules")}
    MONGO_CACHE.write_text(json.dumps(out, indent=0, default=str, ensure_ascii=False), encoding="utf-8")


def load_excel() -> dict[int, dict]:
    import warnings

    import openpyxl
    warnings.filterwarnings("ignore")
    wb = openpyxl.load_workbook(XLSX, read_only=True, data_only=True)
    rows = list(wb["Rules"].iter_rows(values_only=True))
    head = [clean(h) for h in rows[0]]
    out = {}
    for r in rows[1:]:
        d = dict(zip(head, r))
        if isinstance(d.get("S.No"), (int, float)) and clean(d.get("description")):
            out[int(d["S.No"])] = {k: (v if isinstance(v, (int, float)) and not isinstance(v, bool) else clean(v)) for k, v in d.items()}
    return out


def load_rules() -> list[dict]:
    """Every MagickHome rule as one dict: id, label (how answers name it), family, text, type, ... (source order)."""
    ex = load_excel()
    m = json.loads(MONGO_CACHE.read_text(encoding="utf-8"))
    kr = {str(r["ruleId"]): r for r in m["kitchenrules"]}
    rules = []
    for n, r in sorted(ex.items()):
        assert clean(kr[str(n)]["description"]) == clean(r["description"]), f"R{n} Excel != Mongo"
        d = dict(id=f"R{n}", num=n, label=f"R{n}", family="excel", text=dot(r["description"]), type=r["rule_type"],
                 priority=r["priority"], category=r["category"], subcategory=r["subcategory"],
                 why=dot(r.get("rationale")), violation=dot(r.get("on_violation_message")),
                 kitchen_type=r.get("kitchen_type") or "All", size=r.get("size_category") or "All",
                 size_min=r.get("size_min_sqft"), size_max=r.get("size_max_sqft"), trigger=r.get("trigger_object"),
                 mfg=r.get("mfg_subcategory"), tags=r.get("tags"), budget=r.get("budget_scope"), fuel=r.get("fuel_scope"),
                 vastu=r.get("vastu_scope"), users=r.get("user_count_scope"), region=r.get("region"), action=r.get("action"),
                 prop=r.get("action_target_property"), amin=r.get("action_min"), amax=r.get("action_max"))
        w = re.search(r"set the (.+?) width to (\d+) mm", d["text"])
        if w and d["kitchen_type"] != "All" and d["size"] != "All":
            d["width_rule"] = {"unit": w.group(1), "width": int(w.group(2))}
        rules.append(d)
    for rid in sorted((k for k in kr if k.isdigit() and int(k) in PLATFORM), key=int):
        r = kr[rid]
        rules.append(dict(id=rid, num=int(rid), label=f"Rule {rid}", family="platform", text=dot(r["description"]),
                          type=r["ruleType"], priority=r["priority"], category=r["category"], subcategory=r["subcategory"],
                          why=dot(r.get("rationale")), violation=dot(r.get("violationMessage")), trigger=r.get("trigger"),
                          kitchen_type="All", size="All", size_min=r.get("sizeMinSqft"), size_max=r.get("sizeMaxSqft"),
                          tags=", ".join(r.get("tags") or [])))
    for r in sorted(m["mandatoryrules"], key=lambda x: x["ruleId"]):
        if r.get("status") != "active":
            continue
        text = dot(fix_mand(clean(r["description"])))
        err = dot(fix_mand(clean(r.get("errorMessage"))))
        rules.append(dict(id=r["ruleId"], num=int(r["ruleId"].rsplit("-", 1)[1]), label=r["ruleId"], family="mand", text=text,
                          type="HARD" if r.get("severity") == "error" else "SOFT", severity=r.get("severity"),
                          category=clean(r.get("category")), subcategory=clean(r.get("subCategory")),
                          element=clean(r.get("element")), trigger=clean(r.get("triggerObject")),
                          required=clean(r.get("requiredObject")), check=clean(r.get("conditionType")),
                          violation=err if err.rstrip(".") != text.rstrip(".") else ""))
    for r in sorted(m["technicalrules"], key=lambda x: str(x.get("ruleId"))):
        rid = clean(r.get("ruleId"))
        if not rid or rid == "tech-NaN":  # duplicate of tech-corner-mirror-base-left with a broken id
            continue
        text = dot(clean(r["description"]).split(" Source:")[0])
        rules.append(dict(id=rid, label=rid, family="tech", text=text, type="HARD", priority=r.get("priority"),
                          status=r.get("status"), kind=clean(r.get("ruleKind")), role=clean(r.get("cabinetRole")),
                          kitchen_types=r.get("kitchenTypes") or [], params=r.get("params") or {},
                          violation=dot(clean(r.get("errorMessage"))) if clean(r.get("errorMessage")).rstrip(".") != text.rstrip(".") else ""))
    return rules


def quote(r: dict) -> str:
    """The exact rule text, bound to its id."""
    return f"{r['label']}: {r['text']}" + (" (This technical rule is currently inactive.)" if r.get("status") == "inactive" else "")


def valid_ranges(rules: list[dict]) -> str:
    nm = max(r["num"] for r in rules if r["family"] == "mand")
    return (f"The MagickHome rules are: the rule book R1-R{N_EXCEL}, the platform scoring rules 129-145, the mandatory rules "
            f"mand-excel-0001 to mand-excel-{nm:04d} and the technical rules (tech-...).")


# ── helpers ─────────────────────────────────────────────────────────────────

def words(t: str) -> list[str]:
    return re.findall(r"\S+", t)


def similarity(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, words(a.lower()), words(b.lower()), autojunk=False).ratio()


def diff_hint(a: dict, b: dict) -> str:
    """How rule b's text differs from rule a's ("Hob instead of Sink; 800 instead of 900")."""
    wa, wb = words(a["text"]), words(b["text"])
    segs = []
    strip = lambda ws: " ".join(ws).strip(" .,;:()")  # noqa: E731
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, wa, wb, autojunk=False).get_opcodes():
        if op == "replace":
            segs.append(f"'{strip(wb[j1:j2])}' instead of '{strip(wa[i1:i2])}'")
        elif op == "insert":
            segs.append(f"adds '{strip(wb[j1:j2])}'")
        elif op == "delete":
            segs.append(f"without '{strip(wa[i1:i2])}'")
    segs = [s for s in segs if "''" not in s]
    if not segs or len(segs) > 3 or sum(len(s) for s in segs) > 160:
        return ""
    return "; ".join(segs)


def kitchen_say(r: dict) -> str:
    kt, sz = r.get("kitchen_type", "All"), r.get("size", "All")
    shape = rng.choice(SHAPE_SAY.get(kt, [kt])) if kt != "All" else ""
    if sz != "All" and shape:
        return rng.choice([f"{sz.lower()} {shape} kitchen", f"{sz} {shape} kitchen ({BAND[sz][0]}-{BAND[sz][1]} sqft)"])
    if sz != "All":
        return f"{sz.lower()} kitchen ({BAND[sz][0]}-{BAND[sz][1]} sqft)"
    return f"{shape} kitchen" if shape else "kitchen"


NUM = re.compile(r"(?<![\w-])(\d+(?:\.\d+)?)(?![\w])")


class Rows:
    def __init__(self):
        self.rows: list[dict] = []
        self.seen: set = set()

    def add(self, kind: str, rid: str, q: str, a: str, system="random", ids: tuple = ()):
        if system == "random":
            system = rng.choice(SYSTEMS)
        key = (q.strip().lower(), system)
        if key in self.seen:
            return False
        self.seen.add(key)
        msgs = ([{"role": "system", "content": system}] if system else []) + [
            {"role": "user", "content": q.strip()}, {"role": "assistant", "content": a.strip()}]
        self.rows.append({"id": f"rm-{kind}-{rid}-{len(self.rows)}", "source": f"rule-{kind}", "teacher": "rule-sources",
                          "score": None, "rule": rid, "messages": msgs})
        return True


# ── per-rule rows ───────────────────────────────────────────────────────────

def recall_questions(r: dict) -> list[str]:
    i, n = r["id"], r.get("num")
    if r["family"] == "excel":
        return [f"What does rule {i} say?", f"{i}?", f"Tell me MagickHome rule {i}.", f"Quote rule {i} exactly.",
                f"What is {i} in the MagickHome kitchen rules?", f"Rule {i} - what is it?", f"What's rule {n} of the MagickHome rule book?",
                f"Recite {i}.", f"what does {i.lower()} say", f"Explain rule {i}."]
    if r["family"] == "platform":
        return [f"What does platform rule {i} say?", f"Rule {i}?", f"R{i}?", f"Quote MagickHome scoring rule {i}.",
                f"What is kitchen rule {i}?", f"What does rule R{i} say?", f"Tell me platform scoring rule {i}.",
                f"What's rule {i} in the MagickHome platform rules?"]
    if r["family"] == "mand":
        return [f"What does {i} say?", f"Quote {i}.", f"{i}?", f"What is mandatory rule {n}?", f"Tell me MagickHome mandatory rule {i}.",
                f"What does mandatory rule {i} say?", f"Recite {i} exactly.", f"what is {i}", f"Explain {i}."]
    return [f"What is the technical rule {i}?", f"{i}?", f"Quote the technical rule {i}.", f"What does {i} set?",
            f"Tell me MagickHome technical rule {i}.", f"What does technical rule {i} say?"]


def strictness(r: dict) -> str:
    t, p = r["type"], r.get("priority")
    if r["family"] == "mand":
        return (f"{r['id']} is HARD - severity error: it must not be violated." if t == "HARD" else
                f"{r['id']} is SOFT - severity warning: a recommendation; breaking it raises a warning.") + f" {quote(r)}"
    if r["family"] == "platform":
        return f"Rule {r['id']} is a SOFT scoring rule (priority {p}): following it raises the layout score, breaking it only lowers the score. {quote(r)}"
    if r["family"] == "tech":
        st = "active" if r.get("status") == "active" else "currently inactive"
        return f"{r['id']} is a hard technical default (priority {p}, {st}). {quote(r)}"
    if t == "DERIVE":
        return f"{r['id']} is a DERIVE rule (priority {p}) - it fills in a unit or a value rather than checking the design. {quote(r)}"
    return f"{r['id']} is HARD (priority {p}) - it must be satisfied for the layout to be valid. {quote(r)}"


def scope(r: dict) -> str:
    if r["family"] == "excel":
        kt, sz = r["kitchen_type"], r["size"]
        parts = ["all kitchen shapes" if kt == "All" else f"{kt} kitchens",
                 "every size (60-180 sqft)" if sz == "All" else f"the {sz} size band ({r['size_min']}-{r['size_max']} sqft)"]
        for k, lab in (("budget", "budget"), ("fuel", "fuel"), ("vastu", "Vastu"), ("users", "user count")):
            if r.get(k):
                parts.append(f"{lab} {r[k]} only")
        if not r.get("budget"):
            parts.append("every budget")
        s = (f"{r['id']} applies to {', '.join(parts)}; region {r.get('region') or 'GLOBAL'}; trigger object {r['trigger']}"
             + (f"; catalogue type {r['mfg']}" if r.get("mfg") else "") + f". Category {r['category']} / {r['subcategory']}.")
        return s
    if r["family"] == "platform":
        return (f"Rule {r['id']} is platform-wide (every MagickHome kitchen shape and size, {r['size_min']}-{r['size_max']} sqft), "
                f"trigger {r['trigger']}. Category {r['category']} / {r['subcategory']}.")
    if r["family"] == "mand":
        return (f"{r['id']} is in category {r['category']}" + (f" / {r['subcategory']}" if r.get("subcategory") else "")
                + f", element {r['element']}, trigger {r['trigger']}" + (f", required object {r['required']}" if r.get("required") else "")
                + (f", check type {r['check']}" if r.get("check") else "") + f"; severity {r['severity']} ({r['type']}).")
    kts = ", ".join(r["kitchen_types"]) or "every kitchen type"
    return (f"{r['id']} is a {r['kind'].replace('_', ' ')} rule" + (f" for the {r['role'].replace('_', ' ')}" if r.get("role") else "")
            + f", kitchen types: {kts}; parameters {json.dumps(r['params'])}.")


def descriptor(r: dict) -> tuple[str, str] | None:
    """(group key, reverse question) - rules sharing a key are answered together."""
    if r["family"] == "excel":
        if r.get("width_rule"):
            w = r["width_rule"]
            sz, kt = r["size"], r["kitchen_type"]
            q = rng.choice([f"Which rule sets the {w['unit']} width in a {sz} {kt} kitchen?",
                            f"Which rule gives the {UNIT_SHORT.get(w['unit'], w['unit'])} width for a {sz.lower()} {rng.choice(SHAPE_SAY[kt])} kitchen?",
                            f"What rule decides how wide the {UNIT_SHORT.get(w['unit'], w['unit'])} is in a {sz} {kt} kitchen ({BAND[sz][0]}-{BAND[sz][1]} sqft)?"])
            return f"w|{w['unit']}|{sz}|{kt}", q
        key = f"x|{r['trigger']}|{r['subcategory']}|{r['action']}|{r.get('budget')}|{r['kitchen_type']}|{r['size']}"
        bud = f" in the {r['budget']} budget" if r.get("budget") else ""
        where = "" if r["kitchen_type"] == "All" and r["size"] == "All" else f" for {kitchen_say(r)}s"
        verb = {"SET_VALUE": f"sets the {r.get('prop') or 'value'} of", "REQUIRE": "covers", "PLACE_AT": "places",
                "REQUIRE_MIN": f"sets the minimum {(r.get('prop') or '').replace('_', ' ')} of", "REQUIRE_MAX": "limits the count of",
                "DISALLOW": "restricts", "SCORE": "flags"}.get(r["action"], "covers")
        return key, f"Which {r['subcategory']} rule {verb} the {r['trigger']}{bud}{where}?"
    if r["family"] == "platform":
        return f"p|{r['category']}|{r['subcategory']}", rng.choice(
            [f"Which platform scoring rule covers {r['category']} / {r['subcategory']}?", f"Which scoring rule is about {r['subcategory'].lower()} ({r['category']})?"])
    if r["family"] == "mand":
        return f"m|{r['element']}|{r['trigger']}", rng.choice(
            [f"Which mandatory rule covers {r['element']} for the {r['trigger']}?", f"Which mandatory rule is about {r['element']} ({r['trigger']})?"])
    return f"t|{r['kind']}|{r.get('role')}|{','.join(r['kitchen_types'])}", (
        f"Which technical rule is the {r['kind'].replace('_', ' ')}" + (f" for the {r['role'].replace('_', ' ')}" if r.get("role") else "")
        + (f" in {', '.join(r['kitchen_types'])} kitchens" if r["kitchen_types"] else "") + "?")


def cloze(r: dict) -> tuple[str, str] | None:
    """Mask one number of the text ("... set the Base Sink Unit width to ___ mm.") -> the number + the exact rule."""
    nums = [m for m in NUM.finditer(r["text"])]
    if not nums:
        return None
    m = rng.choice(nums)
    masked = r["text"][:m.start()] + "___" + r["text"][m.end():]
    return (rng.choice([f"Fill the gap in {r['label']}: \"{masked}\"", f"{r['label']} says: \"{masked}\" - what number goes in the blank?"]),
            f"{m.group(1)}. {quote(r)}")


def perturb(r: dict, pool: list[dict]) -> tuple[str, str] | None:
    """A false version of the rule: one number changed to a number used by a similar rule (or +/- a step)."""
    bands = [b.span() for b in re.finditer(r"\(\d+[–-]\d+ sqft\)", r["text"])]  # keep the size band; change the value
    nums = [m for m in NUM.finditer(r["text"]) if m.group(1) not in ("1", "2", "3")
            and not any(a <= m.start() < b for a, b in bands)]
    if not nums:
        return None
    m = rng.choice(nums)
    v = m.group(1)
    others = {x for o in pool for x in NUM.findall(o["text"]) if x != v and len(x) == len(v)}
    if not others:
        k = float(v)
        step = 50 if k >= 100 else (10 if k >= 20 else 1)
        others = {str(int(k + step)), str(int(k - step))} - {v, "0"}
    fake = rng.choice(sorted(others))
    return r["text"][:m.start()] + fake + r["text"][m.end():], f"{v}, not {fake}"


def per_rule_rows(R: Rows, rules: list[dict], look: dict, groups: dict) -> None:
    by_id = {r["id"]: r for r in rules}
    for r in rules:
        rid = r["id"]
        # 1. exact recall by id - 5 phrasings, each with a different system message
        qs = rng.sample(recall_questions(r), 5)
        for q, s in zip(qs, rng.sample(RECALL_SYSTEMS, 5)):
            R.add("recall", rid, q, quote(r), system=s)
        alikes = [by_id[x] for x in look.get(rid, [])]
        # 2. reverse: attribute -> id (with a contrast tail when it is one rule) and quote -> id
        key, q = descriptor(r)
        members = groups[key]
        if len(members) == 1:
            tail = ""
            if alikes:
                tail = " Not to be confused with " + "; ".join(
                    f"{a['label']}" + (f" ({h})" if (h := diff_hint(r, a)) else f" ({a['text'].rstrip('.')})") for a in alikes[:2]) + "."
            R.add("reverse", rid, q, quote(r) + tail)
        elif members[0] == rid:  # several rules share the descriptor: answer with all of them (asked once per group)
            R.add("reverse", rid, q, f"{len(members)} rules do: " + " ".join(quote(by_id[x]) for x in members), ids=tuple(members))
        cut = words(r["text"])
        part = " ".join(cut[: max(5, int(len(cut) * rng.uniform(0.45, 0.65)))])
        R.add("reverse", rid, rng.choice([f"Which MagickHome rule says \"{part} ...\"?", f"Which rule starts \"{part}\"?",
                                         f"What is the id of the rule: \"{part} ...\"?"]), quote(r))
        # 3. contrast + compare with look-alike rules
        if alikes:
            a = alikes[0]
            hints = "; ".join(f"{x['label']} ({h})" if (h := diff_hint(r, x)) else f"{x['label']} ({x['text'].rstrip('.')})" for x in alikes[:3])
            R.add("contrast", rid, rng.choice([f"Don't mix it up with the similar rules: what does {r['label']} say?",
                                              f"What exactly is {r['label']}? Several rules look alike.",
                                              f"Be precise - {r['label']}?"]),
                  f"{quote(r)} Not to be confused with {hints}.")
            h = diff_hint(r, a)
            R.add("compare", rid, rng.choice([f"What is the difference between {r['label']} and {a['label']}?",
                                             f"{r['label']} vs {a['label']} - how do they differ?"]),
                  f"{quote(r)} {quote(a)}" + (f" Difference: {a['label']} has {h}." if h else ""))
        else:
            q2 = [x for x in recall_questions(r) if x not in qs]
            if q2:
                R.add("recall", rid, rng.choice(q2), quote(r))
        # 4. cloze (the number) + true / false
        c = cloze(r)
        if c:
            R.add("cloze", rid, c[0], c[1])
        R.add("truefalse", rid, rng.choice([f"True or false: {r['label']} says \"{r['text']}\"",
                                           f"Is this {r['label']}: \"{r['text']}\"?"]), f"True - {quote(r)}")
        pool = alikes or [x for x in rules if x["family"] == r["family"] and x is not r]
        p = perturb(r, alikes or pool)
        if p:
            R.add("truefalse", rid, rng.choice([f"True or false: {r['label']} says \"{p[0]}\"", f"Is it right that {r['label']} says \"{p[0]}\"?"]),
                  f"False - {r['label']} says {p[1]}. {quote(r)}")
        elif alikes:
            a = alikes[0]
            R.add("truefalse", rid, f"True or false: {r['label']} says \"{a['text']}\"", f"False - that is {a['label']}. {quote(r)}")
        # 5. strictness, why, violation, scope
        R.add("strict", rid, rng.choice([f"Is {r['label']} HARD or SOFT?", f"Is {r['label']} a must?", f"How strict is {r['label']}?",
                                        f"Can {r['label']} be broken?", f"What type of rule is {r['label']}?"]), strictness(r))
        if r.get("why"):
            R.add("why", rid, rng.choice([f"Why does {r['label']} exist?", f"What is the rationale of {r['label']}?", f"{r['label']} - why?"]),
                  f"{quote(r)} Why: {r['why']}")
        if r.get("violation"):
            R.add("violation", rid, rng.choice([f"What happens if {r['label']} is broken?", f"What is the violation message for {r['label']}?",
                                               f"If a design breaks {r['label']}, what does the engine say?"]),
                  f"When {r['label']} is broken the engine reports: \"{r['violation']}\" ({r['type']}.) {quote(r)}")
        R.add("scope", rid, rng.choice([f"What is the scope of {r['label']}?", f"Where does {r['label']} apply?",
                                       f"Which category is {r['label']} in?"]), scope(r))


# ── application (numbers / yes-no) for the rule book ────────────────────────

def width_app_rows(R: Rows, rules: list[dict]) -> None:
    by_id = {r["id"]: r for r in rules}
    widths = defaultdict(set)
    for r in rules:
        if r.get("width_rule"):
            widths[r["width_rule"]["unit"]].add(r["width_rule"]["width"])
    for r in rules:
        w = r.get("width_rule")
        if not w:
            continue
        unit, wd, sz, kt = w["unit"], w["width"], r["size"], r["kitchen_type"]
        u = UNIT_SHORT.get(unit, unit)
        lo, hi = BAND[sz]
        sq = rng.randint(lo, hi)
        note = ""
        if unit == "Base Hob Unit" and sz in ("Medium", "Large"):
            ex = by_id["R55" if sz == "Medium" else "R56"]
            note = f" Exception: if the largest clear run on the primary wall is only 600-899 mm, {ex['id']} steps it down to 600 mm."
        shape = rng.choice(SHAPE_SAY[kt])
        R.add("app", r["id"], rng.choice([f"A {sq} sqft {shape} kitchen: how wide is the {u}?",
                                         f"My {shape} kitchen is {sq} sqft. What {u} width does MagickHome use?",
                                         f"What width is the {u} in a {sq} sq ft {shape} kitchen?"]),
              f"{wd} mm ({sz} band, {lo}-{hi} sqft) - {quote(r)}{note}")
        wrong = sorted(widths[unit] - {wd}) or [wd + 150]
        bad = rng.choice(wrong)
        R.add("app", r["id"], rng.choice([f"Is a {bad} mm {u} allowed in a {sz.lower()} {shape} kitchen?",
                                         f"Can I use a {bad} mm {u} in a {sz} {kt} kitchen?"]),
              f"No - {r['id']} requires {wd} mm ({r['type']}). {quote(r)}")
        R.add("app", r["id"], rng.choice([f"Is {wd} mm the right {u} width for a {sz} {kt} kitchen?",
                                         f"{wd} mm {u} in a {sz.lower()} {shape} kitchen - correct?"]),
              f"Yes - {quote(r)}")


# (rule id, question, short answer, other ids cited). Numbers in the short answer must appear in the cited rules' text.
APP = [
    ("R6", "Essential budget, a 450 mm leftover counter gap - what fills it?", "A single-shutter Base Unit", ()),
    ("R7", "Essential budget: what fills a 750 mm leftover gap?", "A double-shutter Base Unit", ("R43",)),
    ("R8", "Premium budget, a 400 mm leftover gap - which Base Unit?", "A single-shutter Base Unit", ("R39",)),
    ("R9", "Premium budget: what goes into a 900 mm leftover gap?", "A double-drawer Base Unit", ("R40",)),
    ("R38", "Luxury budget, an 800 mm leftover gap - which unit?", "A Base Double-Drawer unit", ("R10",)),
    ("R11", "My hob runs on induction. Do I still get a Base Cylinder Unit?", "No - with induction (or piped gas / PNG) the cylinder unit is dropped", ()),
    ("R11", "The customer skipped the fuel question. Is there a cylinder unit?", "Yes - LPG is assumed and the Base Cylinder Unit is kept", ()),
    ("R22", "How tall is a base carcass in a MagickHome kitchen?", "700 mm, the same for every base unit", ()),
    ("R22", "Can one base unit be stepped down lower than its neighbours?", "No - every base carcass is 700 mm and the counter line stays uniform", ()),
    ("R23", "What carcass height does the Base Cylinder Unit get?", "800 mm, with no legs", ()),
    ("R24", "On which wall does the hob unit go?", "On the user-selected primary wall", ()),
    ("R25", "On which wall does the sink unit go?", "On the user-selected secondary wall", ()),
    ("R26", "Is a 400 mm counter landing between the hob unit and the wall end enough?", "No - at least 450 mm is required", ()),
    ("R27", "Is 300 mm of counter between the sink unit and the corner enough?", "No - at least 450 mm is required", ()),
    ("R28", "Where does the cylinder unit go relative to the hob?", "Immediately beside the hob, on the side opposite the spice pull-out", ()),
    ("R29", "Where does the spice pull-out go?", "Immediately beside the hob, on the side opposite the cylinder unit", ()),
    ("R30", "A cabinet run ends against a wall. What closes it?", "A filler panel", ()),
    ("R31", "Essential budget, an exactly 600 mm gap and a 900 mm working aisle - which Base Unit?", "A Base double-shutter unit", ()),
    ("R32", "Essential budget, an exactly 600 mm gap and a 1100 mm aisle - which Base Unit?", "A Base single-shutter unit", ()),
    ("R33", "Premium budget, an exactly 600 mm gap with a narrow aisle - which unit?", "A Base double-drawer unit, whatever the aisle", ()),
    ("R34", "How is a 1000 mm gap filled?", "With two 500 mm units", ()),
    ("R42", "Fill a 1200 mm gap: 600 + 400 + filler, or two 600 mm units?", "Two 600 mm units - the fewest units at the largest widths", ("R34",)),
    ("R35", "Essential budget: which wall unit for an 800 mm wide space?", "A Wall Double-Shutter", ()),
    ("R36", "Can a wall unit span across the chimney?", "No - the wall run breaks at the chimney", ()),
    ("R37", "Can a wall unit run across a window?", "No - the wall run breaks at the window", ()),
    ("R44", "Can a kitchen have two spice pull-outs?", "No - only one Base Spice Pullout per kitchen", ()),
    ("R45", "Can a large kitchen have two hob units?", "No - only one Base Hob Unit in any kitchen", ()),
    ("R46", "Can I have two Base Sink Units in a big U-shape kitchen?", "No - only one Base Sink Unit in any kitchen", ()),
    ("R47", "The ceiling is 2500 mm high. Does the kitchen get a loft?", "No - a loft needs the ceiling to reach at least 2658 mm", ()),
    ("R47", "Ceiling height 2700 mm - is a loft generated?", "Yes - 2700 mm reaches the 2658 mm minimum", ()),
    ("R49", "Which loft combination sits above a 600 mm wall unit?", "Single Shutter - the loft inherits the 600 mm width", ()),
    ("R50", "Which loft combination sits above a 900 mm wall unit?", "Double Shutter (wider than 600 mm)", ()),
    ("R51", "How deep is the loft over the wall run at generation?", "330 mm", ()),
    ("R52", "How deep is the loft above a tall unit?", "560 mm, flush with the tall unit", ()),
    ("R55", "Medium kitchen, the largest clear run on the primary wall is 750 mm. Which hob unit width?", "600 mm", ()),
    ("R56", "Large kitchen, the primary wall's largest clear run is 850 mm. What hob unit width?", "600 mm", ()),
    ("R57", "The largest clear run on the primary wall is 550 mm. Can the hob unit go there?", "No - under 600 mm the hob unit cannot be placed; the layout must change", ()),
    ("R58", "Only 500 mm is left on the primary wall. Is the cylinder unit dropped?", "No - it is relocated to the secondary wall", ("R59",)),
    ("R60", "How is a 950 mm leftover gap filled?", "A 900 mm Base Unit plus a 50 mm filler", ()),
    ("R60", "Leftover gap of 650 mm - what goes there?", "A 600 mm Base Unit plus a 50 mm filler", ()),
    ("R70", "Does the 560 mm loft over a tall unit get a bottom panel?", "No - it sits flush with no overhang", ()),
    ("R72", "What size is the loft corner at a 330 mm loft depth?", "650 x 650 mm", ()),
    ("R73", "Loft corner size at 430 mm loft depth?", "830 x 650 mm", ()),
    ("R74", "What loft corner size is used at 560 mm loft depth?", "960 x 650 mm", ()),
    ("R75", "There is a Blind Corner unit below (Essential). What happens at the loft corner?", "It stays an open 330 x 330 mm void with a filler on each side", ()),
    ("R71", "An L Corner unit sits below (Premium). What goes at the loft corner?", "A Loft Corner unit", ()),
    ("R78", "How thick is the fascia between the loft top and the ceiling?", "18 mm thick, 18-100 mm tall", ()),
    ("R79", "The loft is 560 mm deep over a 330 mm wall unit. How much front overhang is panelled?", "230 mm", ()),
    ("R5", "Which blind corner unit width does a small L-shape kitchen use?", "1050 mm (same in Small, Medium and Large: R5, R16, R21)", ("R16", "R21")),
    ("132", "The hob is 350 mm from a corner. Does it get full ergonomic score?", "No - rule 132 rewards at least 400 mm (the safety minimum is 300 mm)", ()),
    ("133", "The sink has counter on one side only. Is that penalised?", "Yes, lightly - rule 133 rewards at least 300 mm of counter on both sides", ()),
    ("130", "What continuous counter run length gets the best score?", "Up to 1800 mm", ()),
    ("140", "Vastu is on. Where should the fridge go?", "North-West or South-West", ()),
    ("141", "With Vastu on, where should the tall units go?", "On the South or West wall", ()),
    ("142", "Vastu is on - which way should the cook face?", "East", ()),
]


def app_rows(R: Rows, rules: list[dict]) -> list[str]:
    by_id = {r["id"]: r for r in rules}
    problems = []
    for rid, q, short, also in APP:
        r = by_id[rid]
        src = r["text"] + " " + " ".join(by_id[a]["text"] for a in also)
        for n in NUM.findall(short):
            if n not in src and n not in q and n != rid:
                problems.append(f"{rid}: {n} not in the rule text")
        a = f"{short} - {quote(r)}" + (f" (See also {', '.join(by_id[x]['label'] for x in also)}.)" if also else "")
        R.add("app", rid, q, a)
    return problems


def top_up(R: Rows, rules: list[dict], target: int) -> None:
    """Every rule gets at least `target` rows: more recall phrasings, then quote -> id with another cut."""
    have = Counter(r["rule"] for r in R.rows)
    for r in rules:
        qs = recall_questions(r)
        rng.shuffle(qs)
        for q in qs:
            if have[r["id"]] >= target:
                break
            have[r["id"]] += R.add("recall", r["id"], q, quote(r))
        cut = words(r["text"])
        for frac in (0.4, 0.55, 0.7):
            if have[r["id"]] >= target:
                break
            part = " ".join(cut[: max(4, int(len(cut) * frac))])
            have[r["id"]] += R.add("reverse", r["id"], f"Which rule says \"{part} ...\"?", quote(r))


# ── lists / groups ──────────────────────────────────────────────────────────

def chunks(xs: list, n: int) -> list[list]:
    k = max(1, -(-len(xs) // n))
    size = -(-len(xs) // k)
    return [xs[i:i + size] for i in range(0, len(xs), size)]


def list_rows(R: Rows, rules: list[dict]) -> None:
    ex = [r for r in rules if r["family"] == "excel"]
    def short_list(rs):
        return " ".join(quote(r) for r in rs)
    by_trig = defaultdict(list)
    for r in ex:
        by_trig[r["trigger"]].append(r)
    for trig, rs in by_trig.items():
        ids = ", ".join(r["id"] for r in rs)
        for q in [f"Which rule-book rules apply to the {trig}?", f"List the rule ids for the {trig}."]:
            R.add("list", trig, q, f"{len(rs)} rule-book rules cover the {trig}: {ids}.")
        if len(rs) <= 6:
            R.add("list", trig, f"List the rules for the {trig}.", f"Rules for the {trig} - {short_list(rs)}")
        else:  # by subcategory, at most 6 per answer
            sub = defaultdict(list)
            for r in rs:
                sub[r["subcategory"]].append(r)
            for s, srs in sub.items():
                for i, c in enumerate(chunks(srs, 6)):
                    tag = f" (part {i + 1})" if len(srs) > 6 else ""
                    R.add("list", f"{trig}-{s}-{i}", f"List the {s} rules for the {trig}{tag}.", f"{s} rules for the {trig}{tag} - {short_list(c)}")
    cells = defaultdict(list)
    for r in ex:
        if r.get("width_rule"):
            cells[(r["kitchen_type"], r["size"])].append(r)
    for (kt, sz), rs in cells.items():
        R.add("list", f"{kt}-{sz}", rng.choice([f"Which unit widths does the rule book set for a {sz} {kt} kitchen?",
                                              f"List the width rules for a {sz.lower()} {kt} kitchen ({BAND[sz][0]}-{BAND[sz][1]} sqft)."]),
              f"{sz} {kt} ({BAND[sz][0]}-{BAND[sz][1]} sqft) width rules - " + short_list(rs))
    units = defaultdict(list)
    for r in ex:
        if r.get("width_rule"):
            units[r["width_rule"]["unit"]].append(r)
    for u, rs in units.items():
        tbl = "; ".join(f"{r['id']} {r['size']} {r['kitchen_type']} {r['width_rule']['width']} mm" for r in rs)
        R.add("list", f"w-{u}", rng.choice([f"List every {u} width rule.", f"What {u} widths does the rule book set, by kitchen?"]),
              f"{u} width rules: {tbl}.")
    bud = defaultdict(list)
    for r in ex:
        if r.get("budget"):
            bud[r["budget"]].append(r)
    for b, rs in bud.items():
        R.add("list", f"bud-{b}", f"Which rules apply only to the {b} budget?", f"{b}-only rules - {short_list(rs)}")
    for t in ("HARD", "DERIVE"):
        ids = [r["id"] for r in ex if r["type"] == t]
        R.add("list", f"type-{t}", f"Which rule-book rules are {t}?", f"{len(ids)} {t} rules: {', '.join(ids)}.")
    pl = [r for r in rules if r["family"] == "platform"]
    cat = defaultdict(list)
    for r in pl:
        cat[r["category"]].append(r)
    for c, rs in cat.items():
        R.add("list", f"pl-{c}", f"Which platform scoring rules are in the {c} category?", f"{c} scoring rules - {short_list(rs)}")
    R.add("list", "pl-all", "Which platform scoring rules exist?",
          "17 platform-wide SOFT scoring rules, 129-145: " + "; ".join(f"{r['id']} {r['category']} / {r['subcategory']}" for r in pl) + ".")
    md = [r for r in rules if r["family"] == "mand"]
    grp = defaultdict(list)
    for r in md:
        grp[(r["category"], r["element"])].append(r)
    for (c, e), rs in grp.items():
        if len(rs) < 2:
            continue
        for i, ch in enumerate(chunks(rs, 5)):
            tag = f" (part {i + 1} of {len(chunks(rs, 5))})" if len(rs) > 5 else ""
            R.add("list", f"m-{c}-{e}-{i}", f"List the mandatory {c} rules about {e}{tag}.", f"Mandatory {c} rules about {e}{tag} - {short_list(ch)}")
    cats = defaultdict(list)
    for r in md:
        cats[r["category"]].append(r)
    for c, rs in cats.items():
        hard = sum(r["type"] == "HARD" for r in rs)
        els = Counter(r["element"] for r in rs)
        R.add("list", f"mc-{c}", f"How many mandatory rules are in the {c} category?",
              f"{len(rs)} mandatory {c} rules ({hard} HARD / error, {len(rs) - hard} SOFT / warning), "
              f"from {rs[0]['id']} to {rs[-1]['id']} (not contiguous); main elements: {', '.join(e for e, _ in els.most_common(6))}.")
    hard = [r for r in md if r["type"] == "HARD"]
    R.add("list", "m-count", "How many mandatory rules are there?",
          f"{len(md)} mandatory rules, mand-excel-0001 to mand-excel-{md[-1]['num']:04d} - {len(hard)} HARD (severity error) and "
          f"{len(md) - len(hard)} SOFT (severity warning).")
    te = [r for r in rules if r["family"] == "tech"]
    R.add("list", "t-all", "Which technical rules are there?", "Technical rules - " + " ".join(quote(r) for r in te[:8]))
    R.add("list", "t-all2", "List the remaining technical rules.", "More technical rules - " + " ".join(quote(r) for r in te[8:]))
    R.add("list", "t-ids", "What are the technical rule ids?", f"{len(te)} technical rules: {', '.join(r['id'] for r in te)}.")
    R.add("list", "count", "How many MagickHome rules are there in total?",
          f"R1-R{N_EXCEL} ({len(ex)} rule-book rules: {sum(r['type'] == 'HARD' for r in ex)} HARD, {sum(r['type'] == 'DERIVE' for r in ex)} DERIVE), "
          f"{len(pl)} platform scoring rules (129-145), {len(md)} mandatory rules and {len(te)} technical rules.")


# ── no inventing ────────────────────────────────────────────────────────────

def noinvent_rows(R: Rows, rules: list[dict]) -> None:
    rng_txt = valid_ranges(rules)
    nm = max(r["num"] for r in rules if r["family"] == "mand")
    bad_r = [0] + rng.sample(range(82, 129), 26) + rng.sample(range(146, 400), 18)
    for x in bad_r:
        q = rng.choice([f"What does rule R{x} say?", f"R{x}?", f"Tell me MagickHome rule R{x}.", f"Quote rule R{x}.",
                        f"Is R{x} HARD or SOFT?", f"Why does rule R{x} exist?"])
        R.add("noinvent", f"R{x}", q, f"There is no rule R{x}. {rng_txt} Ask me about one of those.")
    for x in [0] + rng.sample(range(nm + 1, 1000), 18):
        q = rng.choice([f"What does mand-excel-{x:04d} say?", f"Quote mand-excel-{x:04d}.", f"mand-excel-{x:04d}?", f"What is mandatory rule {x}?"])
        R.add("noinvent", f"m{x}", q, f"There is no mand-excel-{x:04d}: the mandatory rules go from mand-excel-0001 to mand-excel-{nm:04d}. {rng_txt}")
    for x in (128, 146, 150, 200, 99, 120):
        R.add("noinvent", f"p{x}", rng.choice([f"What does platform rule {x} say?", f"What is platform scoring rule {x}?"]),
              f"There is no platform rule {x}: the platform scoring rules are 129-145. {rng_txt}")
    for t in ("tech-seed-sink-width", "tech-hob-height", "tech-corner-count-island", "tech-seed-loft-depth", "tech-max-wall-width"):
        R.add("noinvent", t, rng.choice([f"What is the technical rule {t}?", f"{t}?"]),
              f"There is no technical rule {t}. The technical rules are: " + ", ".join(r["id"] for r in rules if r["family"] == "tech") + ".")


# ── look-alikes + verification ──────────────────────────────────────────────

def lookalikes(rules: list[dict], thr: float = 0.62) -> dict[str, list[str]]:
    pools = defaultdict(list)
    for r in rules:
        pools["rb" if r["family"] in ("excel", "platform") else r["family"]].append(r)
    out = {}
    for pool in pools.values():
        for r in pool:
            sims = sorted(((similarity(r["text"], o["text"]), o["id"]) for o in pool if o is not r), reverse=True)
            out[r["id"]] = [i for s, i in sims[:3] if s >= thr]
    return out


LABEL = re.compile(r"\b(R\d+|Rule \d+|rule \d+|mand-excel-\d{4}|tech-[a-z0-9-]+)(?=[:\s.,;)]|$)")


def verify(rows: list[dict], rules: list[dict]) -> dict:
    """Every rule id named in an answer exists (unless it is a no-inventing row), and every "<id>: " quote is exact."""
    lab = {r["label"]: r for r in rules}
    lab.update({r["id"]: r for r in rules})
    bad_id, bad_quote, checked = Counter(), [], 0
    for row in rows:
        a = row["messages"][-1]["content"]
        noinv = row["source"] == "rule-noinvent"
        for m in LABEL.finditer(a):
            t = m.group(1)
            key = "Rule " + t.split()[1] if t.lower().startswith("rule ") else t
            r = lab.get(key)
            if r is None:
                if not noinv and not re.fullmatch(r"tech-\.*", t):
                    bad_id[t] += 1
                continue
            if a[m.end():m.end() + 2] == ": ":
                checked += 1
                if not a[m.end() + 2:].startswith(r["text"]):
                    bad_quote.append((row["id"], t, a[m.end() + 2:m.end() + 80]))
    return {"quotes_checked": checked, "bad_quotes": bad_quote[:20], "n_bad_quotes": len(bad_quote), "unknown_ids": dict(bad_id)}


def tok_counts(rows: list[dict]) -> list[int]:
    try:
        from transformers import AutoTokenizer
        tk = AutoTokenizer.from_pretrained(str(HERE / "models" / "magick-qwen-lora"))
        return [len(tk(tk.apply_chat_template(r["messages"], tokenize=False))["input_ids"]) for r in rows]
    except Exception:
        return [int(sum(len(m["content"]) for m in r["messages"]) / 3.6) + 6 * len(r["messages"]) for r in rows]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--refresh", action="store_true", help="re-read kitchenrules / mandatoryrules / technicalrules from MongoDB")
    ap.add_argument("--out", default=str(OUT))
    args = ap.parse_args()
    if args.refresh or not MONGO_CACHE.exists():
        refresh_cache()
    rules = load_rules()
    look = lookalikes(rules)
    groups = defaultdict(list)
    for r in rules:
        groups[descriptor(r)[0]].append(r["id"])
    R = Rows()
    per_rule_rows(R, rules, look, groups)
    width_app_rows(R, rules)
    problems = app_rows(R, rules)
    top_up(R, rules, 12)
    list_rows(R, rules)
    noinvent_rows(R, rules)
    rows = R.rows
    ver = verify(rows, rules)
    if problems or ver["n_bad_quotes"] or ver["unknown_ids"]:
        print("VERIFY FAILED", problems, json.dumps(ver, indent=1)[:3000])
        return 1
    Path(args.out).write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    per_rule = Counter(r["rule"] for r in rows)
    by_fam = defaultdict(list)
    for r in rules:
        by_fam[r["family"]].append(per_rule[r["id"]])
    n = tok_counts(rows)
    stats = {
        "rules": dict(Counter(r["family"] for r in rules)), "rows": len(rows),
        "rows_by_kind": dict(Counter(r["source"] for r in rows)),
        "rows_per_rule": {f: {"min": min(v), "mean": round(sum(v) / len(v), 1), "max": max(v)} for f, v in by_fam.items()},
        "rules_with_lookalikes": sum(1 for v in look.values() if v),
        "system_messages": dict(Counter((next((m["content"][:40] for m in r["messages"] if m["role"] == "system"), "none")) for r in rows)),
        "tokens": {"total": sum(n), "mean": sum(n) // len(n), "max": max(n)},
        "verify": ver,
    }
    (DATA / "rule_mastery_stats.json").write_text(json.dumps(stats, indent=1, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(stats, indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
