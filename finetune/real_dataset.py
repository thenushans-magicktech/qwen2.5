"""Fine-tune run 3 data from the REAL MagickHome sources only.

    python3 finetune/real_dataset.py                      # knowledge Q&A + cleaned chat + validation
    python3 finetune/real_dataset.py --designs RUN.jsonl  # + design rows labelled by the MagickTech backend
    python3 finetune/merge.py --run3                      # -> train.jsonl / val.jsonl for run 3

Sources (nothing else is treated as a rule):
  1. MongoDB `ai_design` (READ-ONLY): Magickhome client cli_c8b8b53465a245fe + global (clientId null) - kitchenrules,
     mandatoryrules, admin_rules, technicalrules and the rule glossary collections (rulesubcategories, rulecategories,
     ruletags, ruletriggerobjects, rulemfgsubcategories, ruleactionenums, ruleenumerations, rulefactfamilies,
     rulefactproperties, rulefactsubtypes, rulefacts, ruleobjects, rulelookups). No consultations / feedback / users.
  2. The Excel rule book Kitchen_Rule_Engine_V1_Dev (3).xlsx - sheet Rules (R1-R81 = S.No) + its glossary sheets.
  3. The cabinet catalogue (backend getCatalog(), dumped to data/real_catalog.json) + the backend corner docs
     (BLIND_CORNER_UNITS.md, WALL_CORNER_PLACEMENT.md, CORNER_CABINET_ROTATION.md) for the blind-corner facts.

Writes data/real_knowledge.jsonl, data/real_noinvent.jsonl, data/chat_clean.jsonl (chat.jsonl without the
aidesignernew-only guidance), data/real_designs.jsonl (with --designs), data/real_stats.json and
data/real_samples.md (10 random rows per new kind).
"""
from __future__ import annotations

import argparse
import json
import random
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
XLSX = HERE.parent / "Kitchen_Rule_Engine_V1_Dev (3).xlsx"
CATALOG = DATA / "real_catalog.json"
CLIENT_ID = "cli_c8b8b53465a245fe"
APP_SYSTEM = "You are the MagickHome kitchen designer assistant, made by MagickTech."
SYSTEMS = [None, None, None, "You are a helpful assistant.", APP_SYSTEM,
           "You are the MagickHome kitchen designer assistant, made by MagickTech. Answer in short, friendly sentences."]
rng = random.Random(3)


def clean(t) -> str:
    s = re.sub(r"\s+", " ", str(t if t is not None else "")).strip()
    return "" if s.lower() in ("none", "nan", "null") else s


def dot(t: str) -> str:
    t = clean(t)
    return t if not t or t[-1] in ".!?" else t + "."


def glossary_text(t: str) -> str:
    """A glossary description without the stale rule-count sentences ("6 direct rules - ...")."""
    t = re.sub(r"(?<![-\d])\b\d+\s+(?:[A-Za-z/&]+\s+){0,4}?rules?\b(?:\s*@\s*[\d.]+)?\s*(?:[—:-]\s*)?", "", clean(t))
    sents = re.split(r"(?<=[.])\s+", t)
    bad = re.compile(r"\b\d+\s+(direct\s+|HARD\s+|SOFT\s+|DERIVE\s+)?rules?\b|this workbook|rules? (currently )?use", re.I)
    keep = [s for s in sents if not bad.search(s)]
    out = " ".join(keep).strip()
    out = re.sub(r"\s+[—-]\s*$", "", out)
    out = re.sub(r"(^|[.]\s+)([a-z])", lambda m: m.group(1) + m.group(2).upper(), out)
    return dot(out) if out else ""


class Rows:
    def __init__(self):
        self.rows: list[dict] = []
        self.seen: set = set()

    def add(self, kind: str, rid: str, q: str, a: str, system="random"):
        q, a = clean(q), clean(a)
        if not q or not a:
            return
        if system == "random":
            system = rng.choice(SYSTEMS)
        key = (q.lower(), system)
        if key in self.seen:
            return
        self.seen.add(key)
        msgs = ([{"role": "system", "content": system}] if system else []) + [
            {"role": "user", "content": q}, {"role": "assistant", "content": a}]
        self.rows.append({"id": f"real-{kind}-{rid}", "source": f"real-{kind}", "teacher": "real-sources",
                          "score": None, "messages": msgs})

    def multi(self, kind: str, rid: str, qs: list[str], a: str, n: int = 2):
        for i, q in enumerate(rng.sample(qs, min(n, len(qs)))):
            self.add(kind, f"{rid}-{i}", q, a)


# ── loading ─────────────────────────────────────────────────────────────────

def load_excel() -> tuple[dict[int, dict], dict[str, list[tuple[str, str]]]]:
    import warnings

    import openpyxl
    warnings.filterwarnings("ignore")
    wb = openpyxl.load_workbook(XLSX, read_only=True, data_only=True)
    rows = list(wb["Rules"].iter_rows(values_only=True))
    head = [clean(h) for h in rows[0]]
    rules = {}
    for r in rows[1:]:
        d = dict(zip(head, r))
        if isinstance(d.get("S.No"), (int, float)) and clean(d.get("description")):
            rules[int(d["S.No"])] = {k: clean(v) if not isinstance(v, (int, float)) else v for k, v in d.items()}
    gloss = {}
    for ws in wb.worksheets[1:]:
        vals = list(ws.iter_rows(values_only=True))
        if len(vals) < 2 or len(vals[0]) < 2 or not clean(vals[0][1]) or clean(vals[0][1]).lower() != "description":
            continue
        gloss[ws.title] = [(clean(v[0]), clean(v[1])) for v in vals[1:] if v and clean(v[0]) and clean(v[1])]
    return rules, gloss


def load_mongo() -> dict[str, list[dict]]:
    sys.path.insert(0, str(HERE))
    from mongo_dataset import mongo_db  # reads DB_URI from the backend .env (never printed)
    db = mongo_db()
    q = {"clientId": {"$in": [CLIENT_ID, None]}}
    out = {}
    for c in ("kitchenrules mandatoryrules admin_rules technicalrules rulesubcategories rulecategories ruletags "
              "ruletriggerobjects rulemfgsubcategories ruleactionenums ruleenumerations rulefactfamilies "
              "rulefactproperties rulefactsubtypes rulefacts ruleobjects rulelookups").split():
        docs = list(db[c].find(q))
        out[c] = docs or list(db[c].find({}))  # registries without a clientId field are global
    return out


# ── A1. Excel rule book R1-R81 ──────────────────────────────────────────────

TYPE_MEANING = {
    "HARD": "a HARD rule - non-negotiable: it must be satisfied for the layout to be valid",
    "SOFT": "a SOFT rule - recommended: breaking it only costs score / a warning",
    "DERIVE": "a DERIVE rule - it computes and fills in a value (a default or a size) rather than checking the design",
}


def scope_text(r: dict) -> str:
    kt, sz = r.get("kitchen_type") or "All", r.get("size_category") or "All"
    parts = []
    parts.append("all kitchen shapes" if kt == "All" else f"{kt} kitchens")
    if sz != "All":
        parts.append(f"the {sz} size band ({r.get('size_min_sqft')}-{r.get('size_max_sqft')} sqft)")
    else:
        parts.append("every size")
    if r.get("budget_scope"):
        parts.append(f"the {r['budget_scope']} budget only")
    for k, label in (("vastu_scope", "Vastu"), ("fuel_scope", "fuel"), ("user_count_scope", "user count")):
        if r.get(k):
            parts.append(f"{label} {r[k]}")
    return ", ".join(parts)


def excel_rows(R: Rows, rules: dict[int, dict]) -> None:
    by_trigger, by_budget = defaultdict(list), defaultdict(list)
    for n, r in sorted(rules.items()):
        rid, desc = f"R{n}", dot(r["description"])
        why, viol = dot(r.get("rationale")), dot(r.get("on_violation_message"))
        typ, pri = r.get("rule_type") or "", r.get("priority")
        trig = r.get("trigger_object") or ""
        if trig:
            by_trigger[trig].append(n)
        if r.get("budget_scope"):
            by_budget[r["budget_scope"]].append(n)
        if why:
            R.multi("excel-why", rid, [f"Why does rule {rid} exist?", f"What is the reason behind {rid}?",
                                       f"Why does MagickHome have rule {rid}?", f"{rid} - why?",
                                       f"What's the rationale of rule {rid}?"],
                    f"{rid}: {desc} Why: {why}")
        R.multi("excel-type", rid, [f"Is {rid} a must?", f"Is rule {rid} HARD or SOFT?", f"Can rule {rid} be broken?",
                                    f"How strict is {rid}?", f"What type of rule is {rid}?"],
                f"{rid} is {TYPE_MEANING.get(typ, typ)} (priority {pri}). {desc}", n=2)
        if viol:
            R.multi("excel-violation", rid, [f"What happens if rule {rid} is broken?",
                                             f"What should I tell the customer when {rid} is violated?",
                                             f"What is the violation message for {rid}?",
                                             f"If a design breaks {rid}, what does the engine say?"],
                    f"When {rid} is broken the engine reports: \"{viol}\" ({typ}, priority {pri}.)", n=2)
        sc = f"{rid} applies to {scope_text(r)}" + (f"; trigger object: {trig}" if trig else "") + \
             (f"; catalogue type: {r['mfg_subcategory']}" if r.get("mfg_subcategory") else "") + \
             f". Category {r.get('category')} / {r.get('subcategory')}."
        R.multi("excel-scope", rid, [f"Which kitchens does rule {rid} apply to?", f"What is the scope of {rid}?",
                                     f"When does rule {rid} apply?"], sc, n=1)
        if r.get("tags"):
            R.add("excel-scope", f"{rid}-tags", f"What are the tags of rule {rid}?", f"{rid} tags: {r['tags']}.")
        # reverse look-up: SET_VALUE width rules ("what hob width in a Large L-Shape kitchen?")
        if r.get("action") == "SET_VALUE" and r.get("action_target_property") == "width" and isinstance(r.get("action_min"), (int, float)):
            kt, sz = r.get("kitchen_type"), r.get("size_category")
            if kt and kt != "All" and sz and sz != "All":
                unit = r.get("action_target_family") or trig
                ans = (f"{int(r['action_min'])} mm - rule {rid}: {desc}")
                R.multi("excel-size", rid, [f"What {unit} width does a {sz} {kt} kitchen get?",
                                            f"How wide is the {unit} in a {sz.lower()} {kt} kitchen?",
                                            f"{unit} size for a {sz} {kt} kitchen ({r.get('size_min_sqft')}-{r.get('size_max_sqft')} sqft)?"],
                        ans, n=2)
    for trig, ns in by_trigger.items():
        ids = ", ".join(f"R{n}" for n in ns)
        lst = "; ".join(f"R{n}: {rules[n]['description']}" for n in ns)
        a = f"Rules for the {trig}: {ids}." if len(lst) > 1400 else f"Rules for the {trig} - {lst}"
        R.multi("excel-topic", re.sub(r'\W+', '_', trig), [f"Which MagickHome rules apply to the {trig}?",
                                                         f"List the rules about the {trig}.",
                                                         f"What rules cover the {trig}?"], a, n=2)
    for b, ns in by_budget.items():
        R.add("excel-topic", f"budget-{b}", f"Which rules apply only to the {b} budget?",
              f"{b}-only rules: " + "; ".join(f"R{n}: {rules[n]['description']}" for n in ns))
    n = max(rules)
    hard = [k for k, v in rules.items() if v.get("rule_type") == "HARD"]
    der = [k for k, v in rules.items() if v.get("rule_type") == "DERIVE"]
    R.multi("excel-topic", "count", ["How many rules are in the MagickHome kitchen rule book?",
                                     "How many kitchen rules does MagickHome have?", "How many R rules are there?"],
            f"The MagickHome Kitchen Rule Engine rule book has {len(rules)} rules, R1 to R{n}: {len(hard)} HARD and "
            f"{len(der)} DERIVE rules (all active). On top of them the platform has the mandatory rules "
            f"(mand-excel-0001 to mand-excel-0240), the technical defaults and 17 platform-wide SOFT scoring rules (129-145).", n=3)


# ── A2. MongoDB rule tables ─────────────────────────────────────────────────

def mongo_rule_rows(R: Rows, m: dict[str, list[dict]]) -> None:
    # platform-wide kitchen rules 129-145 (global, SOFT scoring) - R1-R81 are the Excel rules above
    for r in m["kitchenrules"]:
        if not str(r.get("ruleId", "")).isdigit() or int(r["ruleId"]) <= 81 or r.get("status") != "active":
            continue
        rid, desc, why = r["ruleId"], dot(r.get("description")), dot(r.get("rationale"))
        viol = dot(r.get("violationMessage"))
        base = f"Platform rule {rid} ({r.get('ruleType')}, priority {r.get('priority')}, {r.get('category')} / {r.get('subcategory')}): {desc}"
        R.multi("mongo-kr", rid, [f"What is platform rule {rid}?", f"What does kitchen rule {rid} say?",
                                  f"Explain the platform scoring rule {rid}."], base + (f" Why: {why}" if why else ""), n=2)
        R.add("mongo-kr", f"{rid}-type", f"Is platform rule {rid} a must?",
              f"No - rule {rid} is a SOFT scoring rule: the engine rewards layouts that follow it, and a violation only "
              f"lowers the score" + (f" (\"{viol.rstrip('.')}\")." if viol else ".") if r.get("ruleType") == "SOFT"
              else f"Rule {rid} is a {r.get('ruleType')} rule. {desc}")
    # mandatory rules (Magickhome) + the admin IF/THEN form (admin_rules bucket mandatory, sNo = id number)
    admin = {int(a["sNo"]): a for a in m["admin_rules"] if a.get("bucket") == "mandatory" and str(a.get("sNo", "")).isdigit()}
    for r in m["mandatoryrules"]:
        if r.get("status") != "active":
            continue
        rid, desc = r["ruleId"], dot(r.get("description"))
        sev = str(r.get("severity") or "")
        must = ("an error-level rule - it must not be violated" if sev == "error"
                else "a warning-level rule - a recommendation; breaking it gives a warning")
        el = clean(r.get("element"))
        R.multi("mongo-mand", rid, [f"What does mandatory rule {rid} say?", f"Explain {rid}.", f"What is {rid}?"],
                f"{rid} ({r.get('category')}{', ' + el if el else ''}): {desc}", n=1)
        R.add("mongo-mand", f"{rid}-sev", rng.choice([f"Is {rid} a must?", f"Can {rid} be broken?", f"How strict is {rid}?"]),
              f"{rid} is {must}. {desc}")
        a = admin.get(int(rid.rsplit("-", 1)[1]))
        if a and clean(a.get("ruleText")) and clean(a.get("description")).rstrip(".") == desc.rstrip("."):
            R.add("mongo-mand", f"{rid}-logic", f"How is {rid} written as an engine condition?",
                  f"{rid}: {re.split(r' \| | Sub Category:', clean(a['ruleText']))[0]} (severity {clean(a.get('severity'))}).")
    # technical defaults (technicalrules; inactive ones said so)
    for r in m["technicalrules"]:
        rid, desc = clean(r.get("ruleId")), dot(clean(r.get("description")).split(" Source:")[0])
        if not rid or rid == "tech-NaN" or not desc:
            continue
        state = "" if r.get("status") == "active" else " This technical rule is currently inactive."
        R.multi("mongo-tech", rid, [f"What is the technical rule {rid}?", f"What does {rid} set?"], f"{rid}: {desc}{state}", n=1)


# ── A3. glossary (Excel sheets + Mongo registries) ──────────────────────────

GLOSS_SHEETS = {  # sheet -> (question templates, phrasings)
    "Rule Type": (["What does rule type {k} mean?", "What is a {k} rule?", "What does {k} mean in the MagickHome rules?"], 3),
    "Priority": (["What does rule priority {k} mean?", "What is priority {k} in the rule book?"], 2),
    "Category": (["What is the rule category {k}?", "What does the {k} category cover?"], 2),
    "Subcategory": (["What is the rule subcategory {k}?", "What does {k} mean in the rule book?"], 1),
    "Kitchen Type": (["What is a {k} kitchen?", "Describe the {k} kitchen layout.", "What does kitchen type {k} mean?"], 2),
    "Size Category": (["What is the {k} size band?", "What counts as a {k} kitchen?", "What does size category {k} mean?"], 2),
    "Trigger Object": (["What is the trigger object {k}?", "In the rules, what is {k}?"], 1),
    "action": (["What does the rule action {k} do?", "What is the {k} action?"], 2),
    "action_enum": (["What does the action value {k} mean?"], 1),
    "Tags": (["What does the rule tag {k} mean?"], 1),
    "Region": (["What does region {k} mean for a rule?"], 1),
    "MFG_Subcategory": (["What is a {k}?", "What is the manufacturing subcategory {k}?"], 1),
    "MFG Shutter": (["What is the shutter type {k}?"], 1),
    "Status": (["What does rule status {k} mean?"], 1),
    "Fact Family": (["What is the fact family {k}?"], 1),
    "Fact Sub-type": (["What is the fact sub-type {k}?"], 1),
    "Fact Property": (["What is the fact property {k}?"], 1),
}

MONGO_GLOSS = [  # collection, key field, question templates
    ("rulesubcategories", "subcategory", ["What is the rule subcategory {k}?"]),
    ("ruletriggerobjects", "triggerObject", ["What is the trigger object {k}?"]),
    ("rulemfgsubcategories", "mfgSubcategory", ["What is a {k}?"]),
    ("rulecategories", "category", ["What is the rule category {k}?"]),
    ("ruletags", "tag", ["What does the rule tag {k} mean?"]),
    ("ruleactionenums", "value", ["What does the action value {k} mean?"]),
    ("rulefactfamilies", "family", ["What is the fact family {k}?"]),
    ("rulefactsubtypes", "subtype", ["What is the fact sub-type {k}?"]),
    ("rulefactproperties", "property", ["What is the fact property {k}?"]),
]


def glossary_rows(R: Rows, gloss: dict, m: dict) -> None:
    done = set()
    for sheet, (qs, n) in GLOSS_SHEETS.items():
        for k, desc in gloss.get(sheet, []):
            t = glossary_text(desc)
            if not t or len(t) < 8:
                continue
            ans = f"{k}: {t}"
            if sheet == "Size Category" and k in ("Small", "Medium", "Large"):
                band = {"Small": "60-80", "Medium": "81-120", "Large": "121-180"}[k]
                ans = f"{k} = a kitchen of {band} sqft floor area. {t}"
            R.multi("glossary", f"{sheet}-{k}"[:80], [q.format(k=k) for q in qs], ans, n=n)
            done.add((qs[0].format(k=k)).lower())
    for coll, field, qs in MONGO_GLOSS:
        for d in m.get(coll, []):
            k, desc = clean(d.get(field)), glossary_text(d.get("description"))
            if not k or not desc or qs[0].format(k=k).lower() in done:
                continue
            done.add(qs[0].format(k=k).lower())
            R.add("glossary", f"{coll}-{k}"[:80], qs[0].format(k=k), f"{k}: {desc}")
    for d in m.get("rulefacts", []):
        k, desc = clean(d.get("factId")), clean(d.get("description"))
        if k and desc:
            R.add("glossary", f"fact-{k}", f"What is the rule fact {k}?",
                  f"{k}: {dot(desc)} Type {clean(d.get('dataType'))}, unit {clean(d.get('unit'))}, from {clean(d.get('source'))}"
                  + (f", e.g. {clean(d.get('example'))}." if clean(d.get('example')) else "."))
    for d in m.get("ruleobjects", []):
        k, name = clean(d.get("objectId")), clean(d.get("displayName"))
        if k and name:
            R.add("glossary", f"obj-{k}", f"What is the rule object {name}?",
                  f"{name} ({clean(d.get('category'))} object `{k}`); also called: {clean(d.get('aliases'))}.")
    enums = defaultdict(list)
    for d in m.get("ruleenumerations", []):
        if clean(d.get("enumSet")) and clean(d.get("value")):
            enums[clean(d["enumSet"])].append(clean(d["value"]) + (f" ({clean(d.get('notes'))})" if clean(d.get("notes")) else ""))
    for s, vals in enums.items():
        R.add("glossary", f"enum-{s}", f"What values can {s} take in the MagickHome rules?", f"{s}: " + "; ".join(vals) + ".")


# ── A4. cabinet catalogue (whole getCatalog(), one kind = a few Q&A) ─────────

def mm_list(vals) -> str:
    v = sorted({int(x) for x in vals if x})
    return ", ".join(str(x) for x in v) + " mm"


def catalogue_rows(R: Rows, cat: list[dict]) -> dict:
    kinds = defaultdict(list)
    for r in cat:
        if r.get("isActive") is False:
            continue
        kinds[(clean(r["unitFamily"]), clean(r["category"]))].append(r)
    info = {}
    for (fam, kind), rs in sorted(kinds.items()):
        combos = Counter(clean(r["cabinetCombination"]) for r in rs)
        styles = sorted({clean(r["doorStyle"]) for r in rs if clean(r["doorStyle"])})
        d0 = clean(rs[0]["description"])
        # "Base-Base Hob Unit-900 x 560 x 700 mm — Drawer, Triple Drawer - A, Slab (Plain) finish. ..." -> the type part
        level = {"Base": "a base (floor) cabinet under the counter", "Wall": "a wall cabinet above the counter",
                 "Tall": "a tall floor-to-wall-top unit", "Loft": "a loft cabinet above the wall run, up to the ceiling",
                 "Base Corner": "a base corner cabinet for a wall junction", "Wall Corner": "a wall corner cabinet for a wall junction",
                 "Loft Corner": "a loft corner cabinet", "Accessories": "a wall accessory unit"}.get(fam, fam)
        door = Counter(clean(r["doorType"]) for r in rs if clean(r["doorType"]))
        acc = sum(1 for r in rs if r.get("isApplianceAccessory"))
        what = (f"The {kind} is {level} (unit family {fam}). It comes as: {', '.join(c for c, _ in combos.most_common(8))}"
                + (f" (+{len(combos) - 8} more)" if len(combos) > 8 else "") + f". Door styles: {', '.join(styles)}.")
        if acc:
            what += " It is an appliance / accessory unit (it carries a sink, hob, cylinder or appliance)." if acc == len(rs) else ""
        sizes = (f"{kind} sizes in the MagickHome catalogue - widths {mm_list(r['width'] for r in rs)}; depth "
                 f"{mm_list(r['depth'] for r in rs)}; height {mm_list(r['height'] for r in rs)} ({len(rs)} SKUs).")
        info[kind.lower()] = {"widths": sorted({int(r["width"]) for r in rs}), "fam": fam, "kind": kind}
        k = f"{fam}-{kind}"[:70]
        R.multi("catalog", f"{k}-what", [f"What is a {kind}?", f"What is the {kind} used for?", f"Explain the {kind} cabinet."], what, n=2)
        R.multi("catalog", f"{k}-size", [f"What sizes does the {kind} come in?", f"Which widths are available for the {kind}?",
                                         f"How big is a {kind}?"], sizes, n=2)
        R.add("catalog", f"{k}-example", f"Describe one {kind} from the catalogue.", f"For example {rs[0]['aid']}: {d0}")
        # each combination of the kind: what it is (counts / opening) - deduplicated across door styles and sizes
        for c, _ in combos.items():
            cr = [r for r in rs if clean(r["cabinetCombination"]) == c]
            sh = sorted({int(r.get("shutterCount") or 0) for r in cr})
            dr = sorted({int(r.get("drawerCount") or 0) for r in cr})
            ob = sorted({int(r.get("openBoxCount") or 0) for r in cr})
            op = sorted({clean(r["openingDirection"]) for r in cr if clean(r["openingDirection"])})
            it = sorted({clean(r["internals"]) for r in cr if clean(r["internals"])})
            parts = [f"{kind} - {c}: widths {mm_list(r['width'] for r in cr)}, height {mm_list(r['height'] for r in cr)}",
                     f"{'/'.join(map(str, sh))} shutter(s), {'/'.join(map(str, dr))} drawer(s)"
                     + (f", {'/'.join(map(str, ob))} open box(es)" if any(ob) else ""),
                     f"opens {', '.join(op)}" if op else "", f"internals {', '.join(it)}" if it else ""]
            R.add("catalog", f"{k}-{c}"[:90], rng.choice([f"What is the {kind} '{c}'?", f"Tell me about the {c} {kind}.",
                                                           f"What does a {kind} ({c}) have?"]),
                  "; ".join(p for p in parts if p) + ".")
    fams = defaultdict(list)
    for (fam, kind) in kinds:
        fams[fam].append(kind)
    for fam, ks in fams.items():
        R.multi("catalog", f"family-{fam}", [f"What kinds of {fam.lower()} cabinets are in the MagickHome catalogue?",
                                             f"List the {fam} cabinet types."], f"{fam} cabinets: {', '.join(sorted(ks))}.", n=2)
    R.multi("catalog", "count", ["How many cabinets are in the MagickHome catalogue?", "How big is the cabinet catalogue?"],
            f"The MagickHome cabinet catalogue has {len(cat)} SKUs in {len(kinds)} kinds across the families "
            f"{', '.join(sorted(fams))}, in the door styles Slab (Plain), Shaker 1 and Common (style-free open units).", n=2)
    return info


# ── A5. blind corners / corner units (catalogue + rules + backend docs) ─────

def corner_rows(R: Rows, cat: list[dict], rules: dict, mand: dict) -> None:
    def widths(fam, kind_prefix):
        return mm_list(r["width"] for r in cat if r["unitFamily"] == fam and clean(r["category"]).lower().startswith(kind_prefix))
    bc = widths("Base Corner", "blind corner unit")
    wbc = widths("Wall Corner", "blind corner unit")
    facts = [
        (["What is a blind corner unit?", "Explain a blind corner cabinet.", "What does blind corner mean?"],
         "A blind corner unit sits at a wall junction but has a RECTANGULAR body (unlike the L-shaped L corner unit). Only one "
         "side takes a neighbouring cabinet on the same wall; the other side is 'blind' - the corner space behind it is reached "
         "only from that open side."),
        (["What is the difference between a blind corner unit and an L corner unit?", "Blind corner vs L corner unit?"],
         "The L corner unit (Base L corner unit 960 x 960 mm, Wall L Corner 650 x 650 mm) is L-shaped with an arm on both walls. "
         f"A blind corner unit is a straight rectangular cabinet (base {bc}, 560 deep; wall {wbc}, 330 deep) whose back end runs "
         "blind into the corner."),
        (["What do the L and R in blind corner unit – L / – R mean?", "Which side is a left blind corner?",
          "Blind corner unit L or R - what's the difference?"],
         "L / R is seen from the cabinet's own front, standing in the room: Blind corner unit – L (combination 'Blind Corner – Left') "
         "takes its same-wall neighbour on its LEFT side; – R ('Blind Corner – Right') on its RIGHT side. The other end is the blind one."),
        (["Which blind corner variant goes at which corner?", "How does the engine pick blind corner L or R?"],
         "At the END of the host wall the neighbouring cabinet is toward the wall start - the cabinet's left edge - so the engine "
         "uses the – L variant; at the START of the host wall it uses – R (with the wall side flipping it). The engine inverts the "
         "junction orientation for blind corners for exactly this reason."),
        (["When does a corner get an L corner unit and when a blind corner?", "How does MagickHome decide the corner cabinet?",
          "What is the corner ladder?"],
         "At every L/U junction the engine tries, in order: 1) an L corner unit with companion cabinets on BOTH arms; 2) a blind "
         "corner with a cabinet on the connected wall butting its blind back (the blind back may never face an open wall); "
         "3) a straight run, only when neither fits (openings too close, no connector, both sides starved). The symmetric L corner "
         "is always tried before the handed blind units."),
        (["What blind corner sizes are there?", "How wide is a blind corner unit?"],
         f"Base blind corner units (– L and – R) come {bc} wide, 560 mm deep, 700 mm high. Wall blind corner units come {wbc} "
         "wide, 330 mm deep, 600 / 700 / 900 mm high."),
        (["What blind corner width does the rule book set?", "Which rule sets the blind corner width?"],
         "R5, R16 and R21 set the Blind Corner Unit width to 1050 mm in Small, Medium and Large L-Shape kitchens "
         "(catalogue type Blind Corner – Left/Right)."),
        (["Can a straight or parallel kitchen have a blind corner unit?", "Are blind corners allowed in a parallel kitchen?"],
         "No. mand-excel-0008: blind corner units are not permitted in straight (single-wall) kitchens; mand-excel-0009: not "
         "permitted in parallel kitchens - there is no corner."),
        (["What is a blind corner cylinder unit?", "Explain the blind corner cylinder unit w/o bottom."],
         "Blind corner cylinder unit w/o bottom – L / – R: a blind corner cabinet that houses the LPG cylinder, with no bottom panel "
         f"and no toe-kick (it stands on the floor), {widths('Base Corner', 'blind corner cylinder')} wide, 800 mm high. The plain "
         "Blind Corner Unit rules never pick it; it needs its own trigger."),
        (["What is a blind corner sink unit?", "Explain the Blind Corner Sink Unit."],
         f"Blind Corner Sink Unit (with bottom, 700 mm high) and Blind Corner Sink Unit w/o bottom (800 mm high), {widths('Base Corner', 'blind corner sink')} "
         "wide, in Left and Right versions: a sink cabinet that sits in a corner. It belongs to the sink placement, not the corner phase."),
        (["What loft goes above a blind corner?", "Is there a loft corner over a blind corner unit?"],
         f"R75: at an internal corner with a Blind Corner unit below (Essential), the loft corner stays an open void 330 x 330 mm "
         f"with a filler on each side for door clearance. With an L Corner unit below (Premium/Luxury) R71 puts a Loft Corner unit there."),
        (["What corner accessory goes with each budget?", "Which corner does each budget tier use?"],
         f"mand-excel-0097: Economy uses a Void Corner; Midrange a Blind Corner; Premium a Magic Corner; Luxury a Magick Corner."),
        (["How many corner cabinets does an L or U kitchen get?", "How many corners in a U-shape kitchen?"],
         "tech-corner-count rules: a straight kitchen has 0 corner junctions, L-shape 1, U-shape 2, G-shape 3; the engine places one "
         "base and one wall corner cabinet per junction."),
        (["How is the countertop handled over a blind corner?", "Does the countertop overhang a blind corner?"],
         "Over a blind-corner slice the countertop is cut flush with the cabinet front (blind-corner front and side overhang 0 mm) "
         "so it does not run into the cabinets on the other wall; the cabinets are not moved. The normal front overhang is 30 mm."),
        (["What are the Base L corner unit sizes?", "How big is an L corner unit?"],
         "Base L corner unit: 960 x 960 mm, 700 mm high (combination L Corner). Wall L Corner and Wall Open L Corner: 650 x 650 mm, "
         "600 / 700 / 900 mm high. Loft L corners: 650, 830 or 960 x 650 mm by loft depth (R72-R74)."),
    ]
    for m in ("mand-excel-0021", "mand-excel-0141", "mand-excel-0145", "mand-excel-0151", "mand-excel-0045"):
        if m in mand:
            facts.append(([f"What does {m} say about corner units?"], f"{m}: {dot(mand[m]['description']).replace('Blind Blind', 'Blind').replace(' (L/R) (L/R)', ' (L/R)')}"))
    for i, (qs, a) in enumerate(facts):
        R.multi("corner", f"{i:02d}", qs, a, n=min(2, len(qs)))


# ── A6. no inventing ────────────────────────────────────────────────────────

def noinvent_rows(R: Rows, rules: dict, cat_info: dict, n_mand: int) -> None:
    n = max(rules)
    bad = [x for x in range(n + 1, 400) if not 129 <= x <= 145]
    for x in rng.sample(bad, 24):
        R.add("noinvent", f"r{x}", rng.choice([f"What does rule R{x} say?", f"Explain rule R{x}.", f"Is R{x} a HARD rule?",
                                                f"Why does rule R{x} exist?"]),
              f"There is no rule R{x}. The MagickHome rule book goes from R1 to R{n} (plus the platform scoring rules 129-145 "
              f"and the mandatory rules mand-excel-0001 to mand-excel-{n_mand:04d}). Ask me about one of those.")
    for x in rng.sample(range(n_mand + 1, 999), 8):
        R.add("noinvent", f"m{x}", f"What does mand-excel-{x:04d} say?",
              f"There is no mand-excel-{x:04d}: the mandatory rules go from mand-excel-0001 to mand-excel-{n_mand:04d}.")
    probes = [("base sink unit", "Base Sink Unit", "sink unit"), ("base hob unit", "Base Hob Unit", "hob unit"),
              ("wall unit", "Wall Unit", "wall unit"), ("tall unit", "Tall Unit", "tall unit"),
              ("base spice pull out", "Base Spice Pull Out", "spice pull-out"), ("base cylinder unit", "Base Cylinder Unit", "cylinder unit"),
              ("wall aquaguard unit", "Wall Aquaguard Unit", "Aquaguard unit"), ("base grain trolley", "Base Grain Trolley", "grain trolley")]
    for key, kind, word in probes:
        ws = cat_info.get(key, {}).get("widths") or []
        if not ws:
            continue
        fakes = [w for w in (250, 350, 550, 650, 950, 1100, 1300, 1400, 1500, 1600, 2000) if w not in ws]
        for w in rng.sample(fakes, min(3, len(fakes))):
            R.add("noinvent", f"{word}-{w}".replace(" ", "_"), rng.choice([f"Is there a {w} mm {word}?", f"Can I get a {w} mm {word}?",
                                                                            f"Do you have a {w} mm {kind}?"]),
                  f"No - there is no {w} mm {kind} in the MagickHome catalogue. It comes in {mm_list(ws)} widths.")
    for q in ["Is it a MagickHome rule that the sink must go under the window?", "Does MagickHome require the sink under the window?",
              "Which rule puts the sink under the window?"]:
        R.add("noinvent", f"sinkwin-{q[:12]}", q,
              "No - there is no MagickHome rule that puts the sink under the window. R25 places the Base Sink Unit on the "
              "customer's secondary wall; a sink close to a window is only general guidance for light and air. What IS a rule is "
              "that the hob must not go directly under an operable window (mand-excel-0028, mand-excel-0187).", system=None)
        R.add("noinvent", f"sinkwin-{q[:12]}-s", q,
              "There is no sink-under-window rule. The sink goes on the customer's secondary wall (R25), and the hob on the primary "
              "wall (R24), never directly under an operable window (mand-excel-0028 / mand-excel-0187).", system=APP_SYSTEM)


# ── B. chat.jsonl without the aidesignernew-only guidance ───────────────────

REWRITE = {  # chat.jsonl playbook id -> answer from the real sources (None = drop)
    "chat-playbook-000": None,  # sink centred under the window - aidesignernew only (real: R25 secondary wall)
    "chat-playbook-001": "The hob must not go directly under an operable window (mand-excel-0028, error level) - wind can blow the "
                         "flame out and curtains or the window frame sit too close. mand-excel-0187 also says: avoid the hob directly "
                         "under a window, a beam or a Wall Unit.",
    "chat-playbook-002": "Keep the sink and the hob apart: mand-excel-0006 requires at least 450 mm between them; mand-excel-0190 says "
                         "ideally 600-900 mm and mand-excel-0099 prefers a 900 mm preparation counter between them. mand-excel-0191: "
                         "avoid putting the sink and the hob on the same wall unless unavoidable.",
    "chat-playbook-003": None,  # 600 mm from a door - not in the real rules
    "chat-playbook-004": "Tall Unit Rules: one tall unit per kitchen (600 x 560), placed at the outer end of the design - start or end "
                         "of a straight wall, start of the first or end of the last wall of an L / U - or beside a door; never mid-run. "
                         "mand-excel-0100: a tall unit must never separate the sink from the hob.",
    "chat-playbook-005": "Not between the hob and the sink: mand-excel-0100 says the sink shall not be separated from the hob by a tall "
                         "unit, and the Tall Unit Rules put the single tall unit at an outer end of the run (wall end or beside a door).",
    "chat-playbook-006": "The work triangle links the refrigerator, the sink and the hob; mand-excel-0090 requires them to form a "
                         "functional work triangle. Platform rule 131 rewards layouts where the household traffic path does not cross it.",
    "chat-playbook-007": None, "chat-playbook-008": None, "chat-playbook-009": None, "chat-playbook-010": None,
    "chat-playbook-011": "The rule book sets the sink unit width by kitchen shape and size band, e.g. R2: 600 mm in a Small L-Shape, "
                         "R13: 900 mm in a Medium L-Shape, R18: 1200 mm in a Large L-Shape. The catalogue has sink units of "
                         "{sink} wide.",
    "chat-playbook-012": "The rule book sets it by shape and size band, e.g. R1: 600 mm in a Small L-Shape, R17: 900 mm in a Large "
                         "L-Shape, R69: 900 mm in a Large U-Shape. The catalogue has hob units {hob} wide.",
    "chat-playbook-013": "The rule book's hob unit is the Triple Drawer - A version (e.g. R17, R69), and platform rule 135 rewards "
                         "drawers instead of doors in the cook zone around the hob.",
    "chat-playbook-014": "One spice pull-out per kitchen (R44), seated right beside the hob on the side opposite the cylinder unit "
                         "(R29). The rule book sets its width, e.g. R19: 300 mm in a Large L-Shape kitchen.",
    "chat-playbook-015": "Yes by default: R11 includes the Base Cylinder Unit (LPG assumed) unless the hob fuel is piped gas or "
                         "induction. R28 seats it right beside the hob, on the opposite side from the spice pull-out, and R23 builds "
                         "it 800 mm high with no legs so its top meets the counter line.",
    "chat-playbook-017": "R47: a loft is generated only where the ceiling reaches 2658 mm (600 mm loft + 18 mm reveal on a 600 mm "
                         "wall run); below that the space above the wall run stays open. R53: one loft over each wall and tall unit "
                         "at the same width.",
    "chat-playbook-018": None, "chat-playbook-019": None, "chat-playbook-020": None, "chat-playbook-021": None,
    "chat-playbook-022": "The budget decides how leftover base gaps are filled: Essential - single-shutter Base Units under 600 mm (R6); "
                         "Luxury - double-drawer Base Units for 600 mm+ gaps (R10, R38). mand-excel-0098: Economy uses hinged "
                         "shutters, Premium and Luxury use tandem drawers.",
    "chat-playbook-023": None,
    "chat-playbook-024": "Corners take corner cabinets: the engine tries an L corner unit with cabinets on both arms first, then a blind "
                         "corner unit with a cabinet on the connected wall, and only then a straight run.",
    "chat-playbook-025": "R26 / R27: at least 450 mm of counter between the hob (or the sink) and its wall end or corner end - a "
                         "minimum that may be increased to balance the run.",
}
KEEP_PLAYBOOK = {"chat-playbook-016", "chat-playbook-026", "chat-playbook-027", "chat-playbook-028"}
FAKE = re.compile(r"(sink[^.]{0,60}(under|below|beneath)[^.]{0,20}window|(under|below)[^.]{0,15}window[^.]{0,40}sink|"
                  r"centred under the window|sink on the window wall|window wall (is|as) the wet zone)", re.I)


def clean_chat(cat_info: dict, rules: dict) -> tuple[list[dict], dict]:
    src = [json.loads(line) for line in (DATA / "chat.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    out, stats, examples = [], Counter(), defaultdict(list)
    sink = mm_list(cat_info.get("base sink unit", {}).get("widths", []))
    hob = mm_list(cat_info.get("base hob unit", {}).get("widths", []))
    texts = {f"R{n}": r["description"] for n, r in rules.items()}
    for r in src:
        base = r["id"].rsplit("-", 1)[0]
        q, a = r["messages"][-2]["content"], r["messages"][-1]["content"]
        if r["id"].startswith("chat-identity"):
            out.append(r); stats["identity kept"] += 1; continue
        if r["id"].startswith("chat-rules"):
            ids = re.findall(r"\bR(\d+)\b", a)
            if all(f"R{i}" in texts for i in ids) and not FAKE.search(a):
                m = re.match(r"Rule (R\d+) of the MagickHome Kitchen Rule Engine: (.*)$", a)
                if m and clean(texts.get(m.group(1))) != clean(m.group(2)):
                    stats["rules dropped (text differs from the Excel)"] += 1; continue
                out.append(r); stats["rules kept (R ids + texts match the Excel)"] += 1
            else:
                stats["rules dropped (unknown id)"] += 1
            continue
        if r["id"].startswith("chat-cabinets"):
            stats["cabinets dropped (aidesignernew knowledge-pack notes)"] += 1
            if len(examples["cabinets dropped"]) < 3:
                examples["cabinets dropped"].append({"q": q, "a": a[:220]})
            continue
        if base in KEEP_PLAYBOOK:
            out.append(r); stats["playbook kept (real rule)"] += 1; continue
        if base in REWRITE and REWRITE[base]:
            new = dict(r, id=r["id"] + "-real", source="chat-real", messages=r["messages"][:-1] + [
                {"role": "assistant", "content": REWRITE[base].format(sink=sink, hob=hob)}])
            out.append(new); stats["playbook rewritten from the real rules"] += 1
            if len(examples["rewritten"]) < 6 and r["id"].endswith("-0"):
                examples["rewritten"].append({"q": q, "old": a[:200], "new": new["messages"][-1]["content"][:260]})
            continue
        stats["playbook dropped (aidesignernew-only guidance)"] += 1
        if len(examples["dropped"]) < 8 and r["id"].endswith("-0"):
            examples["dropped"].append({"q": q, "a": a[:200]})
    return out, {"counts": dict(stats), "examples": dict(examples), "source_rows": len(src)}


# ── C. design rows from the backend rule engine ─────────────────────────────

def design_rows(paths: list[str]) -> tuple[list[dict], dict]:
    rows, errs, notes = [], Counter(), Counter()
    seen = set()
    for p in paths:
        for line in Path(p).read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            r = json.loads(line)
            if r.get("error"):
                e = re.sub(r"\d+", "N", r["error"])[:90]
                errs[e] += 1
                continue
            if r["id"] in seen:
                continue
            seen.add(r["id"])
            for n in r.get("notes", []):
                notes[re.sub(r"\d+", "N", n)[:80]] += 1
            a = r["answer"]
            if a["sink_wall"] == a["hob_wall"]:  # single run: "secondary wall" reads wrong when it is the hob's wall too
                a["sink_why"] = re.sub(r"^R25: the sink goes on the secondary wall, ([^.]+)\.",
                                       r"R25 / R24: sink and hob share the single run on \1.", a["sink_why"])
            msgs = r["messages"] + [{"role": "assistant", "content": json.dumps(a, ensure_ascii=False)}]
            rows.append({"id": f"be-{r['id']}", "source": "backend-rules", "teacher": "magicktech-rule-engine", "score": None,
                         "messages": msgs, "meta": {"prefs": r["prefs"], "kind": r["kind"], "cites": r["cites"],
                                                    "notes": r.get("notes", []), "engine": r.get("meta"), "wallChoice": r.get("wallChoice")}})
    return rows, {"kept": len(rows), "rejected": dict(errs.most_common()), "notes": dict(notes.most_common())}


# ── E. validation + stats ───────────────────────────────────────────────────

RULE_REF = re.compile(r"\b(R\d+|mand-excel-\d{4}|tech-[a-z0-9-]+|platform (?:scoring )?rule \d+|rule \d+)\b", re.I)


def validate(rows: list[dict], rules: dict, mand_ids: set, tech_ids: set, kr_ids: set) -> dict:
    bad_ids, fake, schema_bad = Counter(), [], 0
    for r in rows:
        a = r["messages"][-1]["content"]
        q = r["messages"][-2]["content"]
        noinv = r["source"] == "real-noinvent" or "There is no rule" in a or a.startswith("There is no ")
        for m in RULE_REF.findall(a):
            t = m.lower()
            ok = True
            if re.fullmatch(r"r\d+", t):
                ok = int(t[1:]) in rules
            elif t.startswith("mand-excel"):
                ok = t in mand_ids
            elif t.startswith("tech-"):
                ok = t in tech_ids or t.startswith("tech-corner-count") or t.startswith("tech-seed")
            elif t.startswith("platform") or t.startswith("rule "):
                k = int(re.findall(r"\d+", t)[0]); ok = k in kr_ids or k in rules
            if not ok and not noinv:
                bad_ids[m] += 1
        if FAKE.search(a) and not re.search(r"\bno (MagickHome )?rule|is no sink-under-window|There is no sink", a, re.I):
            fake.append(r["id"])
    return {"unknown_rule_ids": dict(bad_ids), "sink_under_window_claims": fake}


def tok(rows: list[dict]) -> dict:
    try:
        from transformers import AutoTokenizer  # Qwen tokenizer when available (offline cache), else chars/3.6
        tk = AutoTokenizer.from_pretrained("Qwen/Qwen2.5-1.5B-Instruct", local_files_only=True)
        n = [len(tk.apply_chat_template(r["messages"], tokenize=True)) for r in rows]
        how = "Qwen tokenizer"
    except Exception:
        n = [int(sum(len(m["content"]) for m in r["messages"]) / 3.6) + 6 * len(r["messages"]) for r in rows]
        how = "estimate: chars / 3.6"
    n.sort()
    if not n:
        return {}
    pct = lambda p: n[min(len(n) - 1, int(p * len(n)))]  # noqa: E731
    return {"how": how, "rows": len(n), "min": n[0], "p50": pct(.5), "p90": pct(.9), "p99": pct(.99), "max": n[-1],
            "mean": sum(n) // len(n), "over_4096": sum(x > 4096 for x in n)}


def write(path: Path, rows: list[dict]) -> None:
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--designs", nargs="*", default=[], help="backend relabel outputs (jsonl) to convert")
    args = ap.parse_args()
    rules, gloss = load_excel()
    m = load_mongo()
    cat = json.loads(CATALOG.read_text(encoding="utf-8"))
    mand = {r["ruleId"]: r for r in m["mandatoryrules"]}
    R = Rows()
    excel_rows(R, rules)
    mongo_rule_rows(R, m)
    glossary_rows(R, gloss, m)
    cat_info = catalogue_rows(R, cat)
    corner_rows(R, cat, rules, mand)
    knowledge = [r for r in R.rows if r["source"] != "real-noinvent"]
    N = Rows()
    noinvent_rows(N, rules, cat_info, len(mand))
    chat, chat_report = clean_chat(cat_info, rules)
    designs, design_report = design_rows(args.designs) if args.designs else ([], {})
    write(DATA / "real_knowledge.jsonl", knowledge)
    write(DATA / "real_noinvent.jsonl", N.rows)
    write(DATA / "chat_clean.jsonl", chat)
    if args.designs:
        write(DATA / "real_designs.jsonl", designs)
    tech_ids = {clean(r.get("ruleId")) for r in m["technicalrules"]}
    kr_ids = {int(r["ruleId"]) for r in m["kitchenrules"] if str(r.get("ruleId", "")).isdigit()}
    # validate every row that will go into run 3 (old kept files included)
    keep_old = [json.loads(l) for f in ("mongo_chat.jsonl", "boost.jsonl") for l in (DATA / f).read_text().splitlines() if l.strip()]
    for r in keep_old:
        r.setdefault("source", "old")
    checks = {"knowledge": validate(knowledge, rules, set(mand), tech_ids, kr_ids),
              "noinvent": validate(N.rows, rules, set(mand), tech_ids, kr_ids),
              "chat_clean": validate(chat, rules, set(mand), tech_ids, kr_ids),
              "designs": validate(designs, rules, set(mand), tech_ids, kr_ids),
              "mongo_chat+boost": validate(keep_old, rules, set(mand), tech_ids, kr_ids)}
    bad_json = 0
    for r in designs:
        try:
            json.loads(r["messages"][-1]["content"])
        except ValueError:
            bad_json += 1
    stats = {
        "knowledge_rows_by_kind": dict(Counter(r["source"] for r in knowledge)),
        "noinvent_rows": len(N.rows), "chat_clean": chat_report, "designs": design_report,
        "design_json_parse_errors": bad_json, "validation": checks,
        "tokens": {"knowledge": tok(knowledge), "noinvent": tok(N.rows), "chat_clean": tok(chat), "designs": tok(designs)},
    }
    (DATA / "real_stats.json").write_text(json.dumps(stats, indent=1, ensure_ascii=False), encoding="utf-8")
    # 10 random examples of each new kind
    rs = random.Random(11)
    kinds = defaultdict(list)
    for r in knowledge + N.rows + [c for c in chat if c.get("source") == "chat-real"] + designs:
        kinds[r["source"]].append(r)
    md = ["# Run 3 - 10 random examples per new kind\n"]
    for k, rows in sorted(kinds.items()):
        md.append(f"\n## {k} ({len(rows)} rows)\n")
        for r in rs.sample(rows, min(10, len(rows))):
            sysm = next((x["content"] for x in r["messages"] if x["role"] == "system"), None)
            q = r["messages"][-2]["content"]
            md.append(f"- **id** `{r['id']}`" + (f" - system: _{sysm[:60]}_" if sysm and len(sysm) < 200 else (" - system: trained design prompt" if sysm else "")))
            md.append(f"  - **Q:** {q if len(q) < 400 else q[:200] + ' ... ' + q[-200:]}")
            md.append(f"  - **A:** {r['messages'][-1]['content'][:1200]}")
    (DATA / "real_samples.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in stats.items() if k not in ("chat_clean",)}, indent=1)[:6000])
    print(json.dumps(chat_report["counts"], indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
