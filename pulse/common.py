"""Helpers shared by digests, living pages and vet."""
from __future__ import annotations

import json
import re

from . import config

ALIASES = {
    "amex": "American Express", "american express co": "American Express",
    "jpmorgan": "JPMorgan Chase", "jpmorgan chase & co": "JPMorgan Chase", "jp morgan": "JPMorgan Chase",
    "chase bank": "Chase", "citigroup": "Citi", "citibank": "Citi", "bofa": "Bank of America",
    "wells fargo & co": "Wells Fargo", "wells": "Wells Fargo", "hermès": "Hermes",
    "lvmh moet hennessy louis vuitton": "LVMH", "u.s. bank": "US Bank", "us bancorp": "US Bank",
    "capital one financial": "Capital One", "sotheby’s": "Sotheby's", "christie’s": "Christie's",
}


def canon_company(name: str) -> str:
    n = re.sub(r"\s+", " ", name.strip())
    return ALIASES.get(n.lower(), n)


def slug(s: str) -> str:
    s = s.lower().replace("&", "and").replace("'", "").replace("’", "")
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-")[:60]


def item_line(i: dict) -> str:
    parts = [f"[{i['id']}] {i['published'][:10]} | {i['source']} | {i['title']}"]
    if i.get("sections"):
        parts.append("sections: " + ",".join(i["sections"]))
    parts.append(f"rel {i.get('relevance', '?')}" + (" BREAKING" if i.get("breaking") else ""))
    if i.get("companies"):
        parts.append("companies: " + ", ".join(i["companies"]))
    if i.get("summary_ai"):
        parts.append("summary: " + i["summary_ai"])
    if i.get("take"):
        parts.append(f"{i.get('take_kind') or 'take'}: " + i["take"])
    elif i.get("why"):
        parts.append("why: " + i["why"])
    if i.get("partner"):
        parts.append("partner: " + i["partner"])
    if i.get("benefit_move"):
        parts.append(f"benefit move ({i.get('benefit_type') or 'other'}, issuer {i.get('issuer') or '?'})")
    if i.get("nyc"):
        parts.append("nyc: " + json.dumps(i["nyc"], ensure_ascii=False))
    if i.get("low_confidence"):
        parts.append("LOW CONFIDENCE: " + i["low_confidence"])
    if i.get("also"):
        parts.append(f"also covered by {len(i['also'])} other outlet(s)")
    if i.get("data_points"):
        parts.append("data: " + "; ".join(i["data_points"]))
    parts.append(i["url"])
    return " | ".join(parts)


_STOP = set("the and for with new card cards credit adds launches american express amex its their that this from "
             "into more are will has have about over after says".split())


def _toks(t: str | None) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", (t or "").lower()) if len(w) > 2 and w not in _STOP}


def story_counts(items: list[dict]) -> dict[str, int]:
    """Rough story clusters: shares a lead company and enough headline+summary words.
    Outlets headline the same launch differently, so exact dedupe misses these."""
    keys = {i["id"]: {canon_company(c) for c in (i.get("companies") or [])[:2]} for i in items}
    words = {i["id"]: _toks(i["title"]) | _toks(i.get("summary_ai")) for i in items}
    out = {}
    for i in items:
        a, n = words[i["id"]], 1 + len(i.get("also") or [])
        for j in items:
            if j is i or not keys[i["id"]] & keys[j["id"]]:
                continue
            b = words[j["id"]]
            if a and b and len(a & b) >= 4 and len(a & b) / len(a | b) >= 0.28:
                n += 1 + len(j.get("also") or [])
        out[i["id"]] = max(n, i.get("story_size") or 1)
    return out


def items_block(items: list[dict], limit: int) -> str:
    counts = story_counts(items)
    items = sorted(items, key=lambda x: (x.get("relevance", 0), counts.get(x["id"], 1), x["published"]), reverse=True)[:limit]
    lines = []
    for i in items:
        line = item_line(i)
        if counts.get(i["id"], 1) >= 3:
            line += f" | STORY COVERED BY ~{counts[i['id']]} OUTLETS"
        lines.append(line)
    return "\n".join(lines) or "(no items)"


def system_with_context(task_prompt: str) -> str:
    return config.prompt("_context") + "\n\n---\n\n" + task_prompt


def today_line() -> str:
    n = config.now_local()
    return f"Today is {n.strftime('%A, %B %-d, %Y')} ({n.strftime('%Y-%m-%d')}), {n.strftime('%-I:%M %p')} ET."


# ---------- source verification ----------

LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")


def _norm(url: str) -> str:
    from .collect import norm_url
    try:
        return norm_url(url)
    except Exception:
        return url


def allowed_sources(items: list[dict], web: list[dict] | None = None, extra: list[dict] | None = None) -> dict:
    """Map of normalized URL -> {url, label} for every link a write-up is allowed to use."""
    out: dict[str, dict] = {}
    for i in items:
        out[_norm(i["url"])] = {"url": i["url"], "label": f"{i['source']}: {i['title']}"}
        for a in i.get("also") or []:
            out.setdefault(_norm(a["url"]), {"url": a["url"], "label": f"{a['source']}: {i['title']}"})
    for w in (web or []) + (extra or []):
        if w.get("url"):
            out.setdefault(_norm(w["url"]), {"url": w["url"], "label": w.get("title") or w["url"]})
    return out


def finalize(body: str, allowed: dict, heading: str = "Sources") -> tuple[str, dict]:
    """Strip links Claude did not actually get from a source, then append a numbered source list.

    Returns (body, stats). A removed link keeps its text and is marked so readers know
    the claim has no verified source.
    """
    used: dict[str, dict] = {}
    removed = 0

    def sub(m: re.Match) -> str:
        nonlocal removed
        text, url = m.group(1), m.group(2)
        hit = allowed.get(_norm(url))
        if not hit:
            removed += 1
            return f"{text} (source not verified)"
        used.setdefault(_norm(url), hit)
        return m.group(0)

    body = LINK_RE.sub(sub, body).rstrip()
    if used:
        body += f"\n\n---\n\n**{heading}**\n\n" + "\n".join(
            f"{n}. [{v['label']}]({v['url']})" for n, v in enumerate(used.values(), 1))
    return body + "\n", {"sources": len(used), "unverified_links_removed": removed}


def has_source(url: str | None, allowed: dict) -> bool:
    return bool(url) and _norm(url) in allowed
