"""Turn the Ivanti incident export into a small, redacted OpenSearch bulk file.

Steps:
  1. pick N varied incidents (spread across Services, P1/P2 first, useful resolutions)
  2. redact PII / PCI / credentials from free text
  3. map to the index contract in infra/opensearch/README.md (drops people columns)
  4. write `_bulk` NDJSON, optionally with Titan V2 embeddings (--embed, needs AWS creds)

Usage:
  uv run python scripts/prepare_sample_data.py <export.json> [-n 25] [--embed] [-o out.ndjson]
Load:
  curl -XPOST "$OS/_bulk" -H 'Content-Type: application/x-ndjson' --data-binary @out.ndjson
"""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------- redaction

def luhn_ok(digits: str) -> bool:
    total, alt = 0, False
    for ch in reversed(digits):
        d = int(ch)
        if alt:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
        alt = not alt
    return total % 10 == 0


def _card(m: re.Match[str]) -> str:
    digits = re.sub(r"\D", "", m.group(0))
    return "[CARD]" if 13 <= len(digits) <= 19 and luhn_ok(digits) else m.group(0)


# Capitalised words that follow "spoke with", "user" etc. but are not names.
NOT_NAMES = {
    "Store", "Manager", "Team", "Support", "Desk", "Service", "User", "Users", "Associate", "Associates",
    "Access", "Email", "Issue", "Issues", "Brand", "Change", "Sales", "Productivity", "Dayforce", "Workday",
    "The", "This", "That", "Given", "Advised", "Ivanti", "Microsoft", "Teams", "Outlook", "Network", "NOC",
    "Citrix", "Okta", "Apple", "Global", "Corporate", "District", "Regional", "Help", "IT", "Vendor",
    "Password", "Login", "Account", "Device", "Ticket", "Incident", "Problem", "Please", "Hi", "Hello",
    "Aurus", "Amazon", "Granite", "Alert", "Server", "Job", "Mail", "Settings", "Inventory",
    "Found", "Findings", "Action", "Result", "Checked", "Customer", "Splunk", "SolarWinds",
    "Chico", "Chicos", "Loft", "Talbots", "Bamboo", "Rose",
}

# Names that slip past the heuristics. Found by reviewing the generated sample; extend as you review more.
DENY_NAMES = {"Jacky Wong", "Tamara Durand", "Tamara Duran"}
NAME = r"[A-Z][a-z]+(?:[-'][A-Z]?[a-z]+)?"
NAME_CUES = (r"(?:as per|per|spoke (?:to|with)|speaking (?:to|with)|contacted|called|emailed|"
             r"confirmed with|checked with|informed|thanks|regards|hi|hello|dear|user|associate|manager)")

RULES: list[tuple[str, re.Pattern[str], Any]] = [
    # credentials first so the username/password pair goes as one unit
    ("credential", re.compile(r"(?i)\b(password|passcode|pwd|pin)\s*[:=-]\s*\S+"), r"\1: [CREDENTIAL]"),
    ("username", re.compile(r"(?i)\b(username|user ?id|login id|employee ?(?:id|#|number))\s*:\s*\S+"),
     r"\1: [USER_ID]"),
    ("email", re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"), "[EMAIL]"),
    ("ssn", re.compile(r"\b\d{3}-\d{2}-\d{4}\b"), "[SSN]"),
    ("card", re.compile(r"(?<![\w-])[2-6](?:\d{12,18}|\d{3}(?:[ -]\d{4}){3}|\d{3}[ -]\d{6}[ -]\d{5})(?![\w-])"), _card),
    # receipt / payment fields
    ("card_last4", re.compile(r"(?i)\b(account|acct|card ending(?: in)?|last ?4)\s*[:#]?\s*[X*]*\d{4}\b"),
     r"\1: [CARD_LAST4]"),
    ("auth_code", re.compile(r"(?i)\b(auth(?:orization)?(?: code)?)\s*:\s*\S+"), r"\1: [AUTH_CODE]"),
    ("customer_name", re.compile(r"(?i)\b(customer name|cardholder(?: name)?)\s*:\s*[^\n]+"), r"\1: [NAME]"),
    ("employee_id", re.compile(r"(?i)\b(user|associate|desk associate|employee|emp)\s*(?:id|#)?\s*:?\s*(\d{6,8})\b"),
     r"\1 [USER_ID]"),
    ("cvv", re.compile(r"(?i)\b(cvv2?|cvc|security code)\s*[:#]?\s*\d{3,4}\b"), r"\1 [CVV]"),
    ("expiry", re.compile(r"(?i)\b(exp(?:iry|iration)?(?: date)?)\s*[:#]?\s*(?:0[1-9]|1[0-2])\s*/\s*\d{2,4}\b"),
     r"\1 [EXPIRY]"),
    ("phone", re.compile(r"(?<!\d)(?:\+?1[\s.-]?)?\(?\d{3}\)?[\s.-]\d{3}[\s.-]\d{4}(?!\d)"), "[PHONE]"),
    ("address", re.compile(r"\b\d{1,6}\s+(?:[A-Z][a-z]+\s+){1,3}(?:St|Street|Ave|Avenue|Rd|Road|Blvd|Drive|Dr|"
                           r"Lane|Ln|Way|Court|Ct|Pkwy|Parkway)\b\.?"
                           r"(?:,\s*[A-Za-z .]+,\s*[A-Z]{2}\s*\d{5}(?:-\d{4})?)?"),
     "[ADDRESS]"),
    ("order", re.compile(r"(?i)\b(order)\s*(?:#|no\.?|number)?\s*:?\s*\d{6,}"), r"\1 [ORDER_ID]"),
    ("tracking", re.compile(r"\b1Z[0-9A-Z]{16}\b"), "[TRACKING_ID]"),
    ("employee_id", re.compile(r"^\s*\d{5,8}\s*(?=\|)"), "[USER_ID] "),  # "074749 | Cashier ..."
    ("person_token", re.compile(r"\bPerson_\d+\b"), "[PERSON]"),
]

# "Amy Girouard | Password Expiration" -> requester name at the start of a Subject
SUBJECT_NAME = re.compile(rf"^\s*(?:{NAME}\s+){{1,2}}{NAME}?\s*(?=\|)")
CUED_NAME = re.compile(rf"(?i:\b{NAME_CUES}\b[:,]?\s+)((?:{NAME})(?:\s+{NAME}){{0,2}})")


# A lone first name next to a verb: "guided Sandra", "Jen confirmed", "Dawn through"
FIRST_NAME = re.compile(
    r"\b(?:guided|advised|walked|helped|informed|with|and) ([A-Z][a-z]{2,})\b(?! [A-Z])"
    r"|\b([A-Z][a-z]{2,})(?= (?:confirmed|is going|states|stated|said|will|was no longer|on making)\b)")


def _redact_first(m: re.Match[str]) -> str:
    word = m.group(1) or m.group(2)
    if word in NOT_NAMES:
        return m.group(0)
    i = m.start(1 if m.group(1) else 2) - m.start(0)
    return m.group(0)[:i] + "[NAME]" + m.group(0)[i + len(word):]


def _redact_cued(m: re.Match[str]) -> str:
    words = m.group(1).split()
    keep = []
    for w in words:  # stop at the first word that is clearly not part of a name
        if w in NOT_NAMES:
            break
        keep.append(w)
    if not keep:
        return m.group(0)
    start = m.start(1) - m.start(0)
    return m.group(0)[:start] + "[NAME]" + m.group(0)[start + len(" ".join(keep)):]


def redact(text: str | None, stats: Counter[str], extra_names: set[str]) -> str | None:
    if not text:
        return text
    for label, pat, repl in RULES:
        text, n = pat.subn(repl, text)
        stats[label] += n
    text, n = SUBJECT_NAME.subn(lambda m: "[NAME] " if not set(m.group(0).split()) & NOT_NAMES else m.group(0), text)
    stats["name"] += n
    before = text.count("[NAME]")
    text = CUED_NAME.sub(_redact_cued, text)
    stats["name"] += text.count("[NAME]") - before
    full = extra_names | DENY_NAMES
    for name in sorted(full | {x.split()[0] for x in full if " " in x}, key=len, reverse=True):
        text, n = re.subn(rf"\b{re.escape(name)}\b", "[NAME]", text)
        stats["name"] += n
    text, n = FIRST_NAME.subn(_redact_first, text)
    stats["name"] += n
    return text


def names_in(text: str | None) -> set[str]:
    """Collect full names detected by the cue rules so later mentions get redacted too."""
    found: set[str] = set()
    if not text:
        return found
    m = SUBJECT_NAME.match(text)
    if m and not set(m.group(0).split()) & NOT_NAMES:
        found.add(m.group(0).strip())
    for m in CUED_NAME.finditer(text):
        words = [w for w in m.group(1).split() if w not in NOT_NAMES]
        if len(words) >= 2:
            found.add(" ".join(words[:2]))
    return found


# ---------------------------------------------------------------- mapping

def _iso(v: Any) -> str | None:
    if not v or v == "None":
        return None
    return datetime.strptime(str(v), "%Y-%m-%d %H:%M:%S").isoformat()


def _status(v: str | None) -> str | None:
    return re.sub(r"\s+", "_", v.strip().lower()) if v else None


AUTO_CLOSED = re.compile(r"\s*\(Automatically Closed\)\s*$")
PRB_REF = re.compile(r"\b(?:PRB|problem)[\s#-]*(\d{3,})\b", re.I)


def to_doc(r: dict[str, Any], stats: Counter[str]) -> dict[str, Any]:
    num = str(r["Incident Number"])
    raw_subject, raw_res = r.get("Subject"), AUTO_CLOSED.sub("", r.get("Resolution") or "")
    extra = names_in(raw_subject) | names_in(raw_res)
    subject = redact(raw_subject, stats, extra) or f"Incident {num}"
    resolution = redact(raw_res, stats, extra) or ""
    category = " / ".join(x for x in (r.get("Category"), r.get("Subcategory")) if x)
    body = "\n".join(x for x in (
        f"Issue: {subject}",
        f"Cause code: {r['Cause Code']}" if r.get("Cause Code") else "",
        f"Resolution: {resolution}" if resolution else "",
    ) if x)
    doc: dict[str, Any] = {
        "chunk_id": f"ivanti:INC-{num}#0",
        "parent_id": f"ivanti:INC-{num}",
        "chunk_index": 0,
        "source_system": "ivanti",
        "doc_type": "incident",
        "record_id": f"INC-{num}",
        "record_number": num,
        "title": subject,
        "body": body,
        "summary": f"P{r.get('Priority')} {r.get('Status')} incident - {r.get('Service')} / {category}",
        "breadcrumb": "Resolution",
        "status": _status(r.get("Status")),
        "priority": str(r["Priority"]) if r.get("Priority") else None,
        "service": r.get("Service"),
        "category": category or None,
        "owner_team": r.get("Owner Team"),
        "created_at": _iso(r.get("Created On")),
        "updated_at": _iso(r.get("Last Mod On")),
        "related_ids": sorted({f"PRB-{m}" for m in PRB_REF.findall(raw_res or "")}),
    }
    return {k: v for k, v in doc.items() if v not in (None, "", [])}


# ---------------------------------------------------------------- selection

def select(records: list[dict[str, Any]], n: int) -> list[dict[str, Any]]:
    def useful(r: dict[str, Any]) -> bool:
        res = AUTO_CLOSED.sub("", r.get("Resolution") or "")
        receipt = any(k in res for k in ("Customer Copy", "Total Tender", "Card:"))
        return len(res) >= 80 and bool(r.get("Subject")) and not receipt

    pool = [r for r in records if useful(r)]
    by_service: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in sorted(pool, key=lambda r: (str(r.get("Priority")), -len(r.get("Resolution") or ""))):
        by_service[r.get("Service") or "?"].append(r)

    picked, seen_subjects = [], set()
    while len(picked) < n and any(by_service.values()):
        for svc in sorted(by_service, key=lambda s: -len(by_service[s])):  # round-robin across services
            while by_service[svc]:
                r = by_service[svc].pop(0)
                key = re.sub(r"\d+", "#", (r.get("Subject") or "")[:40].lower())
                if key not in seen_subjects:  # skip near-duplicate alert storms
                    seen_subjects.add(key)
                    picked.append(r)
                    break
            if len(picked) >= n:
                break
    return sorted(picked, key=lambda r: r["Incident Number"])


# ---------------------------------------------------------------- main

def load(path: Path) -> list[dict[str, Any]]:
    sheet = next(iter(json.loads(path.read_text()).values()))
    header, *rows = sheet["rows"]
    cols = [(i, h) for i, h in enumerate(header) if h]
    return [{h: row[i] for i, h in cols} for row in rows]


def embed_text(doc: dict[str, Any]) -> str:
    keys = ("record_id", "title", "breadcrumb", "service", "category")
    head = " | ".join(str(doc[k]) for k in keys if doc.get(k))
    return f"{head}\n{doc['body']}"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("source", type=Path)
    ap.add_argument("-n", type=int, default=25)
    ap.add_argument("-o", "--out", type=Path, default=Path("infra/opensearch/sample-bulk.ndjson"))
    ap.add_argument("--index", default="itops-knowledge")
    ap.add_argument("--embed", action="store_true", help="add Titan V2 embeddings via Bedrock")
    args = ap.parse_args()

    stats: Counter[str] = Counter()
    docs = [to_doc(r, stats) for r in select(load(args.source), args.n)]

    if args.embed:
        from itops_agent.config import Settings
        from itops_agent.retrieval.clients import BedrockEmbedder
        embedder = BedrockEmbedder(Settings())
        for d in docs:
            d["embedding"] = embedder.embed(embed_text(d))

    with args.out.open("w") as f:
        for d in docs:
            f.write(json.dumps({"index": {"_index": args.index, "_id": d["chunk_id"]}}) + "\n")
            f.write(json.dumps(d, ensure_ascii=False) + "\n")

    print(f"wrote {len(docs)} docs -> {args.out} (embeddings: {'yes' if args.embed else 'no'})")
    print("redactions:", dict(+stats))


if __name__ == "__main__":
    main()
