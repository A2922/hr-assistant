import re
from datetime import date

from app.loader import load_documents


_EFFECTIVE_DATE = re.compile(
    r"\beffective\s+(?:date|from)\s*:?\s*(\d{4}-\d{2}-\d{2})\b", re.IGNORECASE
)
_RULE_PATTERNS = {
    "CASUAL": re.compile(
        r"casual leave:\s*.*?\b(\d+)\s+casual leaves?\s+per calendar year",
        re.IGNORECASE,
    ),
    "SICK": re.compile(
        r"sick leave:\s*.*?\b(\d+)\s+sick leaves?\s+per calendar year",
        re.IGNORECASE,
    ),
    "EARNED": re.compile(
        r"earned leave:\s*.*?\b(\d+)\s+days?\s+of earned leave per year",
        re.IGNORECASE,
    ),
    "advance_notice_days": re.compile(
        r"apply at least\s+(\d+)\s+days?\s+in advance", re.IGNORECASE
    ),
    "sick_certificate_after_days": re.compile(
        r"medical certificate is required if sick leave exceeds\s+(\d+)\s+"
        r"consecutive days",
        re.IGNORECASE,
    ),
    "approval": re.compile(
        r"all leave requests are approved by\s+([^.\n]+)", re.IGNORECASE
    ),
}


def inspect_leave_policies(today: date | None = None) -> dict:
    """Extract only explicit leave rules; never infer or reconcile policy text."""
    today = today or date.today()
    sources = []
    values_by_rule = {}
    issues = []

    for document in load_documents():
        text = document["text"]
        date_match = _EFFECTIVE_DATE.search(text)
        effective_date = date_match.group(1) if date_match else None
        try:
            effective = date.fromisoformat(effective_date) if effective_date else None
        except ValueError:
            effective = None
            issues.append({
                "source": document["source"],
                "issue": "Invalid effective date; HR review required.",
            })
        is_current = (
            effective_date is None
            or (effective is not None and effective <= today)
        )
        extracted = {}
        if is_current:
            for name, pattern in _RULE_PATTERNS.items():
                matches = list(pattern.finditer(text))
                values = [
                    int(match.group(1)) if name != "approval" else match.group(1).strip()
                    for match in matches
                ]
                if values:
                    extracted[name] = values[0] if len(set(values)) == 1 else "conflicting statements"
                for value in values:
                    values_by_rule.setdefault(name, {}).setdefault(str(value), []).append(
                        document["source"]
                    )
        sources.append({
            "source": document["source"],
            "access": document["access"],
            "effective_date": effective_date,
            "current": is_current,
            "rules": extracted,
        })

    conflicts = []
    for rule, values in values_by_rule.items():
        if len(values) > 1:
            conflicts.append({
                "rule": rule,
                "values": [
                    {"value": value, "sources": sorted(set(names))}
                    for value, names in sorted(values.items())
                ],
            })

    rules = {}
    for rule, values in values_by_rule.items():
        if len(values) == 1:
            value = next(iter(values))
            rules[rule] = value if rule == "approval" else int(value)
    return {
        "rules": rules,
        "sources": sources,
        "conflicts": conflicts,
        "issues": issues,
        "review_required": bool(conflicts or issues),
    }
