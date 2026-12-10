"""Add specific stories by URL (things a teammate was sent that the sweeps missed),
and revise a published update so it includes them."""
from __future__ import annotations

import html
import re
from datetime import datetime, timezone
from urllib.parse import urlsplit

import requests

from . import collect, config, digest, enrich, llm, store

UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15"


def _meta(page: str, *names: str) -> str | None:
    for n in names:
        m = re.search(rf'<meta[^>]+(?:property|name)=["\']{re.escape(n)}["\'][^>]+content=["\']([^"\']+)', page, re.I) \
            or re.search(rf'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:property|name)=["\']{re.escape(n)}["\']', page, re.I)
        if m:
            return html.unescape(m.group(1)).strip()
    return None


def add_url(url: str) -> dict:
    """Find the story in our archive, or fetch its headline and add it as a manual item."""
    nid = collect.item_id(url)
    for m in store.months_on_disk():
        for it in store.load_month(m):
            if it["id"] == nid or collect.norm_url(it["url"]) == collect.norm_url(url):
                return it
    title, source, published, desc = None, None, None, ""
    try:
        r = requests.get(url, timeout=20, headers={"User-Agent": UA})
        r.raise_for_status()
        page = r.text[:400_000]
        title = _meta(page, "og:title", "twitter:title")
        if not title:
            t = re.search(r"<title[^>]*>(.*?)</title>", page, re.S | re.I)
            title = html.unescape(t.group(1)).strip() if t else None
        source = _meta(page, "og:site_name")
        published = _meta(page, "article:published_time", "og:updated_time", "date", "pubdate")
        desc = _meta(page, "og:description", "description") or ""
    except Exception as e:
        print(f"[manual] could not fetch {url}: {e}")
    host = urlsplit(url).netloc.replace("www.", "")
    if not title:  # fall back to the URL slug
        title = urlsplit(url).path.rstrip("/").split("/")[-1].replace("-", " ").strip().capitalize() or host
    try:
        ts = datetime.fromisoformat(published.replace("Z", "+00:00")) if published else config.now_utc()
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
    except ValueError:
        ts = config.now_utc()
    item = {"id": nid, "url": url, "title": collect.clean_text(title, 300), "source": source or host, "via": None,
            "source_type": "manual", "published": config.iso(min(ts, config.now_utc())),
            "fetched": config.iso(config.now_utc()), "summary": collect.clean_text(desc), "hint": None,
            "also": [], "enriched": False, "added_manually": True}
    store.save_items([item])
    print(f"[manual] added {item['source']}: {item['title']}")
    return item


REVISE_NOTE = ("This is a REVISED version of today's update. The must-include stories below were missed "
               "earlier and must lead the update, under Card intel. Never reply NOTHING_NEW. Keep the other "
               "items only if they still earn a place.")


def revise_update(refs: list[str]) -> dict | None:
    """refs: URLs or 'id:<item id>'. Adds/tags the stories, then rewrites today's update to lead with them."""
    must = []
    for r in refs:
        if r.startswith("id:"):
            want = r[3:]
            hit = next((i for m in store.months_on_disk() for i in store.load_month(m) if i["id"] == want), None)
            if hit:
                must.append(hit)
        elif r.startswith("http"):
            must.append(add_url(r))
    enrich.run()  # tags any manual items just added
    ids = {i["id"] for i in must}
    by_id = {i["id"]: i for m in store.months_on_disk() for i in store.load_month(m)}
    must = [by_id[i] for i in ids if i in by_id]
    today = config.now_local().strftime("%Y-%m-%d")
    idx = digest._index()
    current = next((e for e in idx["entries"] if e["id"] == f"{today}-update"), None)
    rest = [by_id[x] for x in (current or {}).get("item_ids", []) if x in by_id and x not in ids]
    s = config.settings()
    from .common import items_block, system_with_context, today_line
    body, cites = llm.complete(
        model=s["models"]["writer"], system=system_with_context(config.prompt("update") + "\n\n" + REVISE_NOTE),
        user=(f"{today_line()}\n\nMUST-INCLUDE stories ({len(must)}):\n{items_block(must, 20)}\n\n"
              f"Other items from this morning's update ({len(rest)}):\n{items_block(rest, 40)}"),
        task="digest_revise", max_tokens=4000,
        mock=lambda: "Revised.\n\n" + "\n".join(f"- **{i['title']}** ([{i['source']}]({i['url']}))" for i in must + rest))
    if current:  # replace in place, marked revised
        idx["entries"] = [e for e in idx["entries"] if e["id"] != current["id"]]
        store.write_json(digest.INDEX, idx)
    entry = digest._save("update", body, must + rest, cites, extra={"revised": True, "revised_at": config.iso(config.now_utc())})
    return entry
