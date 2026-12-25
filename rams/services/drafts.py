"""Drafts of application notes and emails: what may be said in them, and saving them. RAMS never sends anything."""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

from rams.db import get_db
from rams.services.internships import MODE_NAMES
from rams.services.profile import get_profile

# kind: (name, whether it is about a saved opportunity, whether the student must say what it is for)
KINDS = {
    "application": ("Application note", True, False),
    "follow_up": ("Follow-up", True, False),
    "question": ("Question to the organiser", True, True),
    "email": ("Any other email", False, True),
}
PROFILE_LABELS = {"name": "Name", "education": "Course and year", "location": "Location", "skills": "Skills they already have",
                  "experience": "Projects and experience", "interests": "Interests"}


# ── What a draft may say ────────────────────────────────────────────────

def _skills(db_path=None) -> Tuple[List[str], List[str]]:
    """(skills the student has, skills they are still learning)."""
    parts = [s.strip() for s in get_profile(db_path)["skills"].split(",") if s.strip()]
    return [s for s in parts if not _LEARNING.search(s)], [s for s in parts if _LEARNING.search(s)]


def student_facts(db_path=None) -> str:
    profile = get_profile(db_path)
    have, learning = _skills(db_path)
    profile["skills"] = ", ".join(have)
    lines = [f"{label}: {profile[field]}" for field, label in PROFILE_LABELS.items() if profile[field]]
    return "\n".join(lines + ([f"Not yet skills: {', '.join(learning)}"] if learning else []))


def listing_facts(opp: Optional[Dict[str, Any]]) -> str:
    if not opp:
        return ""
    rows = {"Title": opp["title"], "Type": opp["opportunity_type"].replace("_", " "), "Organisation": opp["organizer"], "Location": opp["location"],
            "Work mode": MODE_NAMES.get(opp["work_mode"] or ""), "Duration": opp["duration"], "Themes": opp["themes"],
            "Skills asked for": opp["required_skills"], "Description": (opp["description"] or "")[:3000]}
    return "\n".join(f"{k}: {v}" for k, v in rows.items() if v)


_COUNTS = r"one|two|three|four|five|six|seven|eight|nine|ten|several|many|multiple|numerous"
_LEARNING = re.compile(r"\b(learn|learning|new to|not yet|haven't|have not|don't have|do not have|no experience|limited experience|beginner|curious|"
                       r"improve|develop my|pick up|explore|grow|asks? for|looking for|you use|uses)\b", re.I)
_DID = re.compile(r"\bI(?:'ve|’ve| have| had)?(?: (?:also|recently|previously|already|since|just|been))* (?:built|build|developed|created|designed|led|won|worked|working|"
                  r"completed|made|wrote|written|launched|published|interned|organi[sz]ed|managed|contributed|practi[sc]ed|used|using|taught|trained|studied|know(?! (?:you|that|how|this|it|the)\b)|am (?:skilled|experienced|good|familiar)|have experience)\b", re.I)
_BOAST = re.compile(r"\b(coursework|clients?|freelanc\w+|certifi\w+|experts?|expertise|proficien\w+|fluent|extensive|proven|advanced|professional experience|"
                    r"strong (?:background|foundation|experience|skills|understanding)|solid \w+|hands-on experience|years of)\b", re.I)
_PLAIN = set("that this with from have been were which their them they will would could also into using used while more some very what when where your about "
             "through during role team work working project projects application applying internship recently small various several experience".split())


def _clauses(text: str) -> List[str]:
    """Sentences, also split where a new "I ..." starts, so "I know X and I want to learn Y" is judged as two claims."""
    return [c for c in re.split(r"(?<=[.!?])\s+|\n|;|,?\s+(?:and|but|while)\s+(?=I\b)", text) if c.strip()]


def _asked_for(opp: Dict[str, Any]) -> List[str]:
    return [s for s in dict.fromkeys(s.strip() for s in re.split(r",\s*(?![^()]*\))", opp["required_skills"] or "")) if s]


def _mentions(text: str, skill: str) -> bool:
    core = re.sub(r"(\.js|\s*\(.*\))$", "", skill, flags=re.I)
    return bool(re.search(rf"(?<!\w){re.escape(core)}(?!\w)", text, re.I))


def left_out(text: str, opp: Optional[Dict[str, Any]], db_path=None) -> List[str]:
    """Skills the listing asks for and the student has, which an application does not mention."""
    if not opp:
        return []
    have = ", ".join(_skills(db_path)[0])
    # "I want to learn SQL" does not tell them the student knows SQL.
    text = "\n".join(c for c in _clauses(re.sub(re.escape(opp["title"]), "", text, flags=re.I)) if not _LEARNING.search(c))
    return [s for s in _asked_for(opp) if _mentions(have, s) and not _mentions(text, s)]


def check(text: str, purpose: str = "", opp: Optional[Dict[str, Any]] = None, db_path=None) -> List[str]:
    """Things in a draft that RAMS cannot trace to the profile, the listing or what the student asked for.
    It cannot judge everything, so the student still has to read the draft."""
    mine = f"{student_facts(db_path)}\n{purpose}"
    known = f"{mine}\n{listing_facts(opp)}".lower()
    issues = []
    blanks = re.findall(r"\[[^\]\n]{2,60}\]|<[A-Za-z][^>\n]{1,40}>|_{3,}", text)
    if blanks:
        issues.append(f"Fill in: {', '.join(dict.fromkeys(blanks))}")
    figures = [f for f in re.findall(r"(?<![\w.])\d[\d,.]*\d|(?<![\w.])\d", text) if not re.search(rf"(?<!\d){re.escape(f)}(?!\d)", known)]
    counts = [c.group(0) for c in re.finditer(rf"\b(?:{_COUNTS})\s+(?:years?|months?|projects?|internships?|hackathons?|awards?|apps?|websites?)\b", text, re.I)
              if c.group(0).lower() not in known]
    if figures or counts:
        issues.append(f"Check these figures, which are not in your profile or the listing: {', '.join(dict.fromkeys(figures + counts))}")
    claims = []
    for part in _clauses(text):
        words = {w[:6] for w in re.findall(r"[a-z+#]{4,}", part.lower()) if w not in _PLAIN}
        did = _DID.search(part)
        backed = [w for w in words if w in mine.lower()]
        boast = [b.group(0) for b in _BOAST.finditer(part) if b.group(0).lower() not in mine.lower()]
        if (did and len(backed) < len(words) * 0.4) or boast:
            claims.append(f"“{part.strip()}”")
    if claims:
        issues.append(f"RAMS can't find this in your profile: {' '.join(claims)}")
    links = [a.rstrip(".,)") for a in re.findall(r"https?://\S+|www\.\S+|[\w.+-]+@[\w-]+\.\w+", text) if a.rstrip(".,)").lower() not in known]
    if links:
        issues.append(f"RAMS doesn't know this address: {', '.join(dict.fromkeys(links))}")
    if opp and opp["required_skills"]:
        unknown = []
        without_title = re.sub(re.escape(opp["title"]), "", text, flags=re.I)
        for skill in _asked_for(opp):
            pattern = re.compile(rf"(?<![\w]){re.escape(skill)}(?![\w])", re.I)
            if _mentions(mine, skill):
                continue
            if any(pattern.search(s) and not _LEARNING.search(s) for s in _clauses(without_title)):
                unknown.append(skill)
        if unknown:
            issues.append(f"Your profile doesn't mention {', '.join(unknown)}. Keep it only if it's true.")
    return issues


_CLOSING = re.compile(r"^(?:(?:many |best |kind |warm )?(?:thanks|thank you|regards|wishes)|best|sincerely|yours \w+|cheers|with \w+ regards)[\w ]{0,30}[,.!]?$", re.I)


def sign(body: str, name: str) -> str:
    """Ends the draft with the student's real name. Models invent one, so whatever they signed with is dropped."""
    lines = body.rstrip().split("\n")
    for start in range(max(1, len(lines) - 5), len(lines)):
        if _CLOSING.match(lines[start].strip()):
            lines = lines[:start]
            break
    text = re.sub(r"\s*Thank you\.?$", "", "\n".join(lines).rstrip(), flags=re.I)
    if name.strip() and text.split("\n")[-1].strip(" ,.").lower() == name.strip().lower():
        text = text[:text.rstrip().rfind("\n") + 1].rstrip()
    return f"{text}\n\nThank you,\n{name.strip()}" if name.strip() else f"{text}\n\nThank you."


# ── Saving ──────────────────────────────────────────────────────────────

def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def save(kind: str, subject: str, body: str, purpose: str = "", opportunity_id: Optional[int] = None, db_path=None) -> int:
    if kind not in KINDS:
        raise ValueError(f"Kind must be one of: {', '.join(KINDS)}.")
    if not body.strip():
        raise ValueError("A draft needs some text.")
    with get_db(db_path) as conn:
        if opportunity_id and not conn.execute("SELECT 1 FROM opportunities WHERE id = ?;", (opportunity_id,)).fetchone():
            raise ValueError(f"Opportunity #{opportunity_id} not found.")
        return conn.execute("INSERT INTO drafts (kind, subject, body, purpose, opportunity_id, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?);",
                            (kind, subject.strip(), body.strip(), purpose.strip(), opportunity_id, _now(), _now())).lastrowid


def update(draft_id: int, subject: str, body: str, db_path=None) -> None:
    with get_db(db_path) as conn:
        conn.execute("UPDATE drafts SET subject = ?, body = ?, updated_at = ? WHERE id = ?;", (subject.strip(), body, _now(), draft_id))


def delete(draft_id: int, db_path=None) -> None:
    with get_db(db_path) as conn:
        conn.execute("DELETE FROM drafts WHERE id = ?;", (draft_id,))


def list_drafts(db_path=None) -> List[Dict[str, Any]]:
    with get_db(db_path) as conn:
        return [dict(r) for r in conn.execute(
            "SELECT d.*, o.title AS opportunity_title, o.organizer FROM drafts d LEFT JOIN opportunities o ON o.id = d.opportunity_id "
            "ORDER BY d.id DESC;")]


def mailto(subject: str, body: str) -> str:
    """Opens the student's own email app with the draft filled in. They add the address and send it."""
    return f"mailto:?subject={quote(subject)}&body={quote(body.replace(chr(10), chr(13) + chr(10)))}"
