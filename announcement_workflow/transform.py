"""Node 4 - TRANSFORM: approved notes -> formatted announcement.

Deterministic template so the output is predictable and testable. (An LLM
could be swapped in here; the surrounding validation and approval gate would
stay exactly the same.)
"""
from __future__ import annotations

from typing import Any


def _sentence(note: str) -> str:
    note = note.strip()
    note = note[0].upper() + note[1:]
    if note[-1] not in ".!?":
        note += "."
    return note


def build_announcement(event: dict[str, Any]) -> dict[str, Any]:
    p = event["payload"]
    bullets = [_sentence(n) for n in p["notes"]]

    meta = [f"**To:** {p['audience']}"]
    if p["effective_date"]:
        meta.append(f"**Effective:** {p['effective_date']}")

    md = [f"# {p['title']}", "", " | ".join(meta), "", f"Hello {p['audience']},", "",
          "Here is what you need to know:", ""]
    md += [f"- {b}" for b in bullets]
    md.append("")
    if p["contact"]:
        md.append(f"Questions? Contact {p['contact']}.")
        md.append("")
    md.append(f"_Approved by {p['approved_by']}._")
    body_markdown = "\n".join(md) + "\n"

    txt = [p["title"].upper(), f"To: {p['audience']}"]
    if p["effective_date"]:
        txt.append(f"Effective: {p['effective_date']}")
    txt += ["", f"Hello {p['audience']},", "", "Here is what you need to know:"]
    txt += [f"  * {b}" for b in bullets]
    if p["contact"]:
        txt += ["", f"Questions? Contact {p['contact']}."]
    txt += ["", f"Approved by {p['approved_by']}."]
    body_text = "\n".join(txt) + "\n"

    return {
        "subject": f"[Announcement] {p['title']}",
        "audience": p["audience"],
        "body_markdown": body_markdown,
        "body_text": body_text,
        "bullet_count": len(bullets),
    }
