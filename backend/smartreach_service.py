"""SmartReach AI: recipient-file parsing, column mapping, validation and per-recipient email generation.

Nothing here sends mail. Sending and scheduling go through the existing bulk-send and scheduler code
(see routes/smartreach_routes.py). Generation only ever sees the fields the user uploaded.
"""
import csv
import difflib
import io
import json
import re
from datetime import date, datetime
from typing import Dict, List, Optional, Tuple

MAX_FILE_BYTES = 5 * 1024 * 1024
MAX_ROWS = 100                      # Smart Send writes one email per person, so the cap is lower than standard bulk
EMAIL_REGEX = re.compile(r"^[^@\s,;]+@[^@\s,;]+\.[^@\s,;]+$")
TONES = ("professional", "friendly", "formal", "persuasive")
LENGTHS = {"short": "about 60-90 words", "medium": "about 110-160 words", "detailed": "about 180-250 words"}
TONE_HINT = {
    "professional": "polished, clear and respectful",
    "friendly": "warm and conversational, still respectful",
    "formal": "formal and reserved, no contractions or casual phrasing",
    "persuasive": "confident and benefit-focused, with a clear, low-pressure call to action",
}

SYNONYMS = {
    "email": ["email", "e-mail", "email address", "mail", "email id", "emailid", "e mail"],
    "name": ["name", "full name", "fullname", "contact", "contact name", "first name", "firstname", "recipient"],
    "company": ["company", "company name", "organization", "organisation", "employer", "firm", "business", "account"],
    "position": ["position", "title", "job title", "role", "designation", "job", "job role"],
}


# ---------------------------------------------------------------- 1. file parsing

def _cell(v) -> str:
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    return str(v).strip()


def _tidy_headers(raw: List[str]) -> List[str]:
    out, seen = [], {}
    for i, h in enumerate(raw, 1):
        h = (h or "").strip() or f"Column {i}"
        n = seen.get(h.lower(), 0)
        seen[h.lower()] = n + 1
        out.append(h if n == 0 else f"{h} ({n + 1})")
    return out


def clean_address(v: str) -> Tuple[str, str]:
    """'Rahul <rahul@x.com>' -> ('rahul@x.com', 'Rahul'); 'mailto:a@x.com' -> ('a@x.com', ''). Anything else is returned unchanged."""
    v = (v or "").strip()
    if v.lower().startswith("mailto:"):
        v = v[7:].strip()
    m = re.match(r'^\s*"?([^"<>]*?)"?\s*<\s*([^<>\s]+)\s*>\s*$', v)
    return (m.group(2), m.group(1).strip()) if m else (v, "")


def _rows_from_matrix(matrix: List[List[str]]) -> Tuple[List[str], List[dict]]:
    matrix = [r for r in matrix if any(c for c in r)]
    if not matrix:
        raise ValueError("The file has no data.")
    # a title line above the real header ("My contacts") must not be taken for the column names
    widest = max(sum(1 for c in r if c) for r in matrix[:8])
    start = next((i for i, r in enumerate(matrix[:8]) if sum(1 for c in r if c) >= max(2, (widest + 1) // 2)), 0)
    matrix = matrix[start:]
    headers = _tidy_headers(matrix[0])
    rows = []
    for r in matrix[1:]:
        r = list(r) + [""] * (len(headers) - len(r))
        rows.append({h: r[i] for i, h in enumerate(headers)})
    if not rows:
        raise ValueError("The file only has a header row and no recipients.")
    return headers, rows


def parse_file(filename: str, content: bytes) -> dict:
    name = (filename or "").lower()
    if len(content) > MAX_FILE_BYTES:
        raise ValueError(f"File is too large (max {MAX_FILE_BYTES // (1024 * 1024)} MB).")
    if not content:
        raise ValueError("The file is empty.")

    if name.endswith(".xlsx") or name.endswith(".xlsm"):
        matrix = _read_xlsx(content)
    elif name.endswith(".xls"):
        matrix = _read_xls(content)
    elif name.endswith(".csv") or name.endswith(".txt"):
        matrix = _read_csv(content)
    else:
        raise ValueError("Unsupported file type. Upload a .csv, .xlsx or .xls file.")

    headers, rows = _rows_from_matrix(matrix)
    total = len(rows)
    return {
        "columns": headers, "rows": rows[:MAX_ROWS], "total_rows": total, "truncated": total > MAX_ROWS,
        "suggested_mapping": suggest_mapping(headers, rows),
    }


def _read_csv(content: bytes) -> List[List[str]]:
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = content.decode("latin-1")
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    return [[_cell(c) for c in row] for row in csv.reader(io.StringIO(text), dialect)]


def _read_xlsx(content: bytes) -> List[List[str]]:
    from openpyxl import load_workbook
    try:
        wb = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    except Exception:
        raise ValueError("Could not read this Excel file. Is it a valid .xlsx?")
    try:
        ws = wb.worksheets[0]
        out = []
        for i, row in enumerate(ws.iter_rows(values_only=True)):
            if i > MAX_ROWS + 50:       # never read a million-row sheet
                break
            out.append([_cell(c) for c in row])
        return out
    finally:
        wb.close()


def _read_xls(content: bytes) -> List[List[str]]:
    import xlrd
    try:
        book = xlrd.open_workbook(file_contents=content)
    except Exception:
        raise ValueError("Could not read this Excel file. Is it a valid .xls?")
    sheet = book.sheet_by_index(0)
    out = []
    for r in range(min(sheet.nrows, MAX_ROWS + 51)):
        row = []
        for c in range(sheet.ncols):
            cell = sheet.cell(r, c)
            if cell.ctype == xlrd.XL_CELL_DATE:
                try:
                    row.append(_cell(xlrd.xldate.xldate_as_datetime(cell.value, book.datemode)))
                    continue
                except Exception:
                    pass
            row.append(_cell(cell.value))
        out.append(row)
    return out


# ---------------------------------------------------------------- 2. mapping

def _norm(h: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (h or "").lower()).strip()


def suggest_mapping(columns: List[str], rows: Optional[List[dict]] = None) -> Dict[str, Optional[str]]:
    mapping: Dict[str, Optional[str]] = {k: None for k in SYNONYMS}
    used = set()

    def mostly_addresses(c):
        vals = [r.get(c, "") for r in (rows or [])[:50] if r.get(c, "")]
        return bool(vals) and sum(1 for v in vals if EMAIL_REGEX.match(clean_address(v)[0])) * 2 >= len(vals)

    for w in SYNONYMS["email"]:                             # the email column first, so "Contact" holding
        hit = next((c for c in columns if _norm(c) == w), None)   # addresses is not mistaken for a name
        if hit:
            mapping["email"] = hit
            used.add(hit)
            break
    if not mapping["email"] and rows:                       # no usable header: find the column full of addresses
        best, best_n = None, 0
        for c in columns:
            n = sum(1 for r in rows[:50] if EMAIL_REGEX.match(clean_address(r.get(c, ""))[0]))
            if n > best_n:
                best, best_n = c, n
        if best_n:
            mapping["email"] = best
            used.add(best)
    for field, words in SYNONYMS.items():                   # exact header matches for the rest
        if mapping[field]:
            continue
        for w in words:
            hit = next((c for c in columns if _norm(c) == w and c not in used and not mostly_addresses(c)), None)
            if hit:
                mapping[field] = hit
                used.add(hit)
                break
    for field, words in SYNONYMS.items():                   # then looser "contains" match
        if mapping[field]:
            continue
        hit = next((c for c in columns if c not in used and any(w in _norm(c) for w in words if len(w) > 3)), None)
        if hit:
            mapping[field] = hit
            used.add(hit)
    return mapping


def build_recipients(rows: List[dict], mapping: dict, custom_fields: List[str]) -> dict:
    """Validates and de-duplicates. Returns valid recipients plus what was dropped and why."""
    email_col = mapping.get("email")
    if not email_col:
        raise ValueError("Choose which column holds the email address.")
    valid, invalid, duplicates, seen = [], [], [], set()
    for i, row in enumerate(rows, 2):                       # row 1 is the header
        addr, shown_name = clean_address(row.get(email_col) or "")
        if not addr:
            invalid.append({"row": i, "email": "", "reason": "Missing email address"})
            continue
        if not EMAIL_REGEX.match(addr) or len(addr) > 254:
            invalid.append({"row": i, "email": addr, "reason": "Invalid email address"})
            continue
        key = addr.lower()
        if key in seen:
            duplicates.append({"row": i, "email": addr})
            continue
        seen.add(key)
        fields = {}
        for label, col in (("company", mapping.get("company")), ("position", mapping.get("position"))):
            v = (row.get(col) or "").strip() if col else ""
            if v:
                fields[label] = v[:200]
        for col in custom_fields or []:
            v = (row.get(col) or "").strip()
            if v and col not in (email_col, mapping.get("name"), mapping.get("company"), mapping.get("position")):
                fields[col[:60]] = v[:300]
        name = (row.get(mapping["name"]) or "").strip()[:200] if mapping.get("name") else ""
        name = name or shown_name[:200]
        valid.append({"row": i, "email": addr, "name": name, "fields": fields})
    return {"valid": valid, "invalid": invalid, "duplicates": duplicates}


# ---------------------------------------------------------------- 3. generation

_SYSTEM = """You write one cold outreach email for ONE specific recipient on behalf of the sender.

Rules:
- Use ONLY the facts under RECIPIENT and SENDER GOAL. Never invent facts about the recipient, their company, its products,
  news, projects or mutual connections. If a detail is missing, leave it out; do not guess.
- Make this email genuinely its own: choose the angle, opening, structure and wording for this person's role and company.
  Do not write a generic template with names swapped in. Do not reuse phrasing from OTHER EMAILS ALREADY WRITTEN.
- Greeting: {greeting}
- Tone: {tone}. Length: {length}. Plain text, no markdown, no emojis, no placeholders like [Name] or {{company}}.
- The subject is specific, honest and under 70 characters. No clickbait, no ALL CAPS.
- {signoff}
- Follow the sender's extra instructions when they do not conflict with these rules.

Return ONLY JSON: {{"subject": "...", "body": "..."}}"""


def _invoke(prompt: str) -> str:
    """One model call; isolated so tests can replace it."""
    from backend import gemini_service
    resp = gemini_service._tracked_invoke("smartreach", prompt)
    content = resp.content
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(p.get("text", "") if isinstance(p, dict) else str(p) for p in content)
    return str(content)


def _greeting(name: str, email: str) -> str:
    from backend.gemini_service import greeting_name
    n = greeting_name(name, email)
    return f'Start with exactly "Hi {n},"'


def _signoff(sender_info: str) -> str:
    info = (sender_info or "").strip()
    if info:
        return ('End with "Best regards," on its own line, followed by these sender lines exactly as written '
                f"(add nothing else about the sender):\n{info[:600]}")
    return 'End with "Best regards," and nothing after it. Do not write any name or contact details.'


def _parse(text: str) -> dict:
    t = re.sub(r"^```(?:json)?|```$", "", (text or "").strip(), flags=re.M).strip()
    a, b = t.find("{"), t.rfind("}")
    if a < 0 or b < 0:
        raise ValueError("The AI did not return an email.")
    return json.loads(t[a:b + 1])


_PLACEHOLDER = re.compile(r"\[[^\]\n]{2,40}\]|\{\{|\}\}|<[A-Za-z ]{2,30}>|your name", re.I)


def _clean(data: dict) -> Tuple[str, str]:
    subject = re.sub(r"\s+", " ", str(data.get("subject") or "")).strip().strip('"')[:140]
    body = str(data.get("body") or "").replace("\r\n", "\n").strip()
    if not subject or not body:
        raise ValueError("The AI returned an empty subject or body.")
    if _PLACEHOLDER.search(subject + "\n" + body):
        raise ValueError("The AI left a placeholder in the email.")
    return subject, body


def _fingerprint(body: str, tokens: List[str]) -> str:
    t = body.lower()
    for tok in tokens:
        if tok and len(tok) > 1:
            t = t.replace(tok.lower(), "")
    return re.sub(r"\s+", " ", t)


def too_similar(body: str, others: List[str], tokens: List[str], threshold: float = 0.9) -> Optional[str]:
    mine = _fingerprint(body, tokens)
    for o in others:
        if difflib.SequenceMatcher(None, mine, _fingerprint(o, tokens)).quick_ratio() > threshold and \
           difflib.SequenceMatcher(None, mine, _fingerprint(o, tokens)).ratio() > threshold:
            return o
    return None


def generate_one(settings: dict, recipient: dict, previous: str = "", others: Optional[List[str]] = None) -> Tuple[str, str]:
    """Returns (subject, body) for one recipient. Raises on failure (caller records it and allows a retry)."""
    facts = {"name": recipient.get("name") or "", "email domain": recipient["email"].split("@")[-1]}
    facts.update(recipient.get("fields") or {})
    facts = {k: v for k, v in facts.items() if v}
    tone = settings.get("tone") if settings.get("tone") in TONES else "professional"
    length = settings.get("length") if settings.get("length") in LENGTHS else "medium"
    sys_prompt = _SYSTEM.format(greeting=_greeting(recipient.get("name", ""), recipient["email"]),
                                tone=TONE_HINT[tone], length=LENGTHS[length], signoff=_signoff(settings.get("sender_info", "")))
    tokens = [recipient.get("name", ""), *(recipient.get("fields") or {}).values()]
    others = [o for o in (others or []) if o][-12:]

    extra = ""
    last_err: Optional[Exception] = None
    for attempt in range(2):
        prompt = (f"{sys_prompt}\n\nSENDER GOAL:\n{settings['objective'][:2000]}\n"
                  f"\nSENDER'S EXTRA INSTRUCTIONS:\n{(settings.get('instructions') or 'none')[:1000]}\n"
                  f"\nRECIPIENT (only these facts are known):\n{json.dumps(facts, ensure_ascii=False)}\n")
        if previous:
            prompt += f"\nTHE SENDER REJECTED THIS EARLIER DRAFT. Write a clearly different one:\n{previous[:2500]}\n"
        if others:
            prompt += "\nOTHER EMAILS ALREADY WRITTEN (do not echo their wording or structure):\n" + \
                      "\n---\n".join(o[:500] for o in others[-6:]) + "\n"
        if extra:
            prompt += extra
        try:
            subject, body = _clean(_parse(_invoke(prompt)))
        except Exception as exc:                          # malformed output: one more try, then give up
            last_err = exc
            extra = "\nYour last reply was not valid. Return ONLY the JSON object with a real subject and body.\n"
            continue
        twin = too_similar(body, others, tokens)
        if twin and attempt == 0:
            previous, extra = previous or body, "\nThat draft was nearly identical to another recipient's email. Rewrite it with a different angle and structure.\n"
            continue
        return subject, body
    raise RuntimeError(f"Could not generate this email: {last_err}" if last_err else "Could not generate a distinct email.")
