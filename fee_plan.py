"""Pure pricing logic for subject-based tuition fees and test-session fees.

No Flask / database access here so it can be unit-tested on its own.
Everything is driven by an admin-editable plan stored in the KV store.
"""
import copy
from datetime import date
from math import isfinite

STUDENT_TYPES = ("TUITION", "TEST_ONLY")
FEE_MODES = ("LEGACY", "SUBJECT")
TEST_FEE_STATUSES = ("PENDING", "PAID", "WAIVED")

# Subjects where the student may take at most ONE of the group.
DEFAULT_CHOICE_GROUPS = [["Computer", "Biology"]]

def _rates_9_10(religion):
    return {
        "Maths": 700, "Physics": 700, "Chemistry": 700,
        "Computer": 700, "Biology": 700,
        "English": 600, "Urdu": 600, religion: 600, "Tarjuma": 600,
    }


DEFAULT_PLAN = {
    "choice_groups": DEFAULT_CHOICE_GROUPS,
    "classes": {
        "Class 9": {"religion": "Islamiat", "rates": _rates_9_10("Islamiat"), "caps": {"7": 4300, "8": 4500}},
        "Class 10": {"religion": "Pak Studies", "rates": _rates_9_10("Pak Studies"), "caps": {"7": 4300, "8": 4500}},
        # Rates for these are left for the admin to fill in (Settings -> Fee Plan).
        "1st Year": {"religion": "Islamiat", "rates": {}, "caps": {}},
        "2nd Year": {"religion": "Pak Studies", "rates": {}, "caps": {}},
    },
}

DEFAULT_TEST_PRICES = [
    {
        "effective_from": "2026-12-01",
        "member": {
            "cap": 1000,
            "rates": {
                "Maths": 150, "Physics": 150, "Chemistry": 150,
                "English": 120, "Computer": 120, "Biology": 120,
                "Urdu": 100, "Islamiat": 100, "Pak Studies": 100, "Tarjuma": 100,
            },
        },
        "walkin": {
            "cap": 1800,
            "rates": {
                "Maths": 250, "Physics": 250, "Chemistry": 250,
                "English": 200, "Computer": 200, "Biology": 200,
                "Urdu": 150, "Islamiat": 150, "Pak Studies": 150, "Tarjuma": 150,
            },
        },
    }
]


def default_plan():
    return copy.deepcopy(DEFAULT_PLAN)


def default_test_prices():
    return copy.deepcopy(DEFAULT_TEST_PRICES)


def _money(value, field="Amount"):
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{field} must be a number.")
    if not isfinite(number) or number < 0 or number > 10_000_000:
        raise ValueError(f"{field} is out of range.")
    return int(number) if number == int(number) else round(number, 2)


def clean_plan(raw):
    """Validate/normalise an admin-submitted plan. Raises ValueError on bad input."""
    if not isinstance(raw, dict) or not isinstance(raw.get("classes"), dict):
        raise ValueError("Fee plan must contain a classes object.")
    out = {"choice_groups": [], "classes": {}}
    groups = raw.get("choice_groups", DEFAULT_CHOICE_GROUPS)
    if not isinstance(groups, list):
        raise ValueError("Choice groups must be a list.")
    for group in groups:
        names = [str(s).strip() for s in group if str(s).strip()] if isinstance(group, list) else []
        if len(names) >= 2:
            out["choice_groups"].append(names)
    for cls, cfg in raw["classes"].items():
        name = str(cls).strip()[:60]
        if not name or not isinstance(cfg, dict):
            continue
        rates = {}
        rate_values = cfg.get("rates", {})
        cap_values = cfg.get("caps", {})
        if not isinstance(rate_values, dict) or not isinstance(cap_values, dict):
            raise ValueError("Rates and caps must be objects.")
        for subject, rate in rate_values.items():
            subject = str(subject).strip()[:60]
            if subject and rate not in (None, ""):
                rates[subject] = _money(rate, f"{subject} rate")
        caps = {}
        for count, cap in cap_values.items():
            if cap in (None, "", 0, "0"):
                continue
            try:
                key = str(int(count))
            except (TypeError, ValueError):
                raise ValueError("Cap keys must be subject counts.")
            if key not in ("7", "8"):
                raise ValueError("Monthly caps are available for seven or eight subjects.")
            caps[key] = _money(cap, "Cap")
        out["classes"][name] = {
            "religion": str(cfg.get("religion") or "").strip()[:60],
            "rates": rates,
            "caps": caps,
        }
    return out


def _clean_price_block(block, label="Test pricing"):
    if not isinstance(block, dict) or not isinstance(block.get("rates", {}), dict):
        raise ValueError(f"{label} needs an object with subject rates.")
    rates = {}
    for subject, rate in (block.get("rates") or {}).items():
        subject = str(subject).strip()[:60]
        if subject and rate not in (None, ""):
            rates[subject] = _money(rate, f"{subject} test rate")
    return {"cap": _money(block.get("cap") or 0, "Test cap"), "rates": rates}


def clean_test_prices(raw):
    """Validate test price lists. Each list has default `member`/`walkin` prices that apply
    to every class, plus an optional `classes` object with separate prices for one class."""
    if not isinstance(raw, list) or not raw:
        raise ValueError("Test price lists must be a non-empty list.")
    out = []
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError("Invalid test price list.")
        eff = str(item.get("effective_from") or "").strip()
        try:
            eff = date.fromisoformat(eff).isoformat()
        except ValueError:
            raise ValueError("Each test price list needs a start date (YYYY-MM-DD).")
        entry = {"effective_from": eff}
        for audience in ("member", "walkin"):
            entry[audience] = _clean_price_block(item.get(audience, {}))
        class_values = item.get("classes") or {}
        if not isinstance(class_values, dict):
            raise ValueError("Class test prices must be an object.")
        classes = {}
        for cls, blocks in class_values.items():
            name = str(cls).strip()[:60]
            if not name or not isinstance(blocks, dict):
                continue
            cleaned = {}
            for audience in ("member", "walkin"):
                block = _clean_price_block(blocks.get(audience, {}), f"{name} test pricing")
                if block["rates"]:
                    cleaned[audience] = block
            if cleaned:
                classes[name] = cleaned
        if classes:
            entry["classes"] = classes
        out.append(entry)
    if len({entry["effective_from"] for entry in out}) != len(out):
        raise ValueError("Test price dates must be unique.")
    out.sort(key=lambda e: e["effective_from"])
    return out


def price_block(entry, class_level, audience):
    """Prices for one audience ('member' or 'walkin') in one class.

    A class with its own prices uses them. A class with none (or no class given) keeps the
    list's default prices, exactly as before classes could be priced separately."""
    audience = "walkin" if audience == "walkin" else "member"
    own = ((entry or {}).get("classes") or {}).get(class_level or "", {}).get(audience)
    if own and own.get("rates"):
        return own
    return (entry or {}).get(audience) or {}


def offered_subjects(plan, class_level):
    cfg = (plan.get("classes") or {}).get(class_level) or {}
    return [s for s, r in (cfg.get("rates") or {}).items()]


def class_is_configured(plan, class_level):
    cfg = (plan.get("classes") or {}).get(class_level) or {}
    return any(float(r or 0) > 0 for r in (cfg.get("rates") or {}).values())


def validate_subjects(plan, class_level, subjects):
    if not isinstance(subjects, list) or any(not isinstance(subject, str) for subject in subjects):
        raise ValueError("Select subjects from the class list.")
    offered = set(offered_subjects(plan, class_level))
    chosen = []
    for s in subjects or []:
        s = str(s).strip()
        if s and s not in chosen:
            chosen.append(s)
    unknown = [s for s in chosen if s not in offered]
    if unknown:
        raise ValueError(f"Subject not offered for {class_level}: {', '.join(unknown)}")
    for group in plan.get("choice_groups") or []:
        picked = [s for s in chosen if s in group]
        if len(picked) > 1:
            raise ValueError(f"Choose only one of: {' / '.join(group)}")
    return chosen


def cap_for_count(caps, count):
    if not caps:
        return None
    parsed = {int(k): float(v) for k, v in caps.items() if float(v or 0) > 0}
    if not parsed:
        return None
    return parsed.get(count)


def compute_monthly_fee(plan, class_level, subjects):
    """Return {ok, fee, raw_total, cap, cap_applied, lines, error}."""
    cfg = (plan.get("classes") or {}).get(class_level)
    if not cfg or not class_is_configured(plan, class_level):
        return {"ok": False, "error": f"Rates are not set for {class_level}. Set them in Settings -> Fee Plan."}
    try:
        chosen = validate_subjects(plan, class_level, subjects)
    except ValueError as err:
        return {"ok": False, "error": str(err)}
    if not chosen:
        return {"ok": False, "error": "Select at least one subject."}
    lines = [{"subject": s, "rate": cfg["rates"][s]} for s in chosen]
    raw_total = sum(float(line["rate"]) for line in lines)
    count = len(chosen)
    cap = (
        cap_for_count(cfg.get("caps") or {}, count)
        if count == 8 or (count == 7 and "Tarjuma" not in chosen)
        else None
    )
    fee = min(raw_total, cap) if cap else raw_total
    fee = int(fee) if float(fee) == int(fee) else round(fee, 2)
    return {
        "ok": True,
        "fee": fee,
        "raw_total": int(raw_total) if raw_total == int(raw_total) else raw_total,
        "cap": cap,
        "cap_applied": bool(cap and raw_total > cap),
        "lines": lines,
        "count": len(chosen),
    }


def pick_test_price_list(price_lists, on_date):
    """Latest list whose start date is on or before on_date."""
    if not price_lists:
        return None
    ordered = sorted(price_lists, key=lambda e: e.get("effective_from", ""))
    chosen = None
    iso = on_date.isoformat() if hasattr(on_date, "isoformat") else str(on_date)
    for entry in ordered:
        if entry.get("effective_from", "") <= iso:
            chosen = entry
    return chosen


def compute_test_fee(price_lists, on_date, audience, subjects, class_level=None):
    """audience: 'member' (tuition student) or 'walkin' (test-only)."""
    entry = pick_test_price_list(price_lists, on_date)
    if not entry:
        return {"ok": False, "error": "No test price list is configured."}
    block = price_block(entry, class_level, audience)
    rates = block.get("rates") or {}
    unique_subjects = list(dict.fromkeys(subjects))
    if not unique_subjects or any(s not in rates for s in unique_subjects):
        return {"ok": False, "error": "Set test rates for all selected subjects."}
    lines = [{"subject": s, "rate": rates[s]} for s in unique_subjects]
    raw_total = sum(float(line["rate"]) for line in lines)
    cap = float(block.get("cap") or 0)
    fee = min(raw_total, cap) if cap > 0 else raw_total
    fee = int(fee) if float(fee) == int(fee) else round(fee, 2)
    return {"ok": True, "fee": fee, "raw_total": raw_total, "cap": cap or None, "lines": lines,
            "list_effective_from": entry.get("effective_from")}


def month_key(d):
    return f"{d.year:04d}-{d.month:02d}"


def next_month_key(d):
    year, month = (d.year + 1, 1) if d.month == 12 else (d.year, d.month + 1)
    return f"{year:04d}-{month:02d}"
