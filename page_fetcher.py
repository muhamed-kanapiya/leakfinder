"""Fetch a live landing page and extract a compact conversion snapshot.

Kept small and fast: one HTTP GET with a hard timeout, no browser.
"""

from __future__ import annotations

import re
import time
import urllib.parse
import urllib.request

from guard import SAFE_OPENER, BlockedURL, is_public_url
from urllib.parse import urlparse

from bs4 import BeautifulSoup

from tracking import detect as detect_tracking

URL_RE = re.compile(r"(https?://[^\s<>\"']+|(?:www\.)?[a-z0-9-]+(?:\.[a-z0-9-]+)+(?:/[^\s<>\"']*)?)", re.I)
CTA_WORDS = re.compile(
    r"\b(get|start|try|book|buy|order|sign ?up|join|request|claim|download|contact|call|"
    r"schedule|subscribe|quote|demo|free|shop|add to cart)\b",
    re.I,
)
PRICE_RE = re.compile(r"(\$|€|£|₸|usd|eur|kzt)\s?\d|\d+\s?(\$|€|£|₸)|/mo\b|per month", re.I)
PROOF_RE = re.compile(r"testimonial|review|rated|stars?\b|customers|clients|trusted by|case stud", re.I)
UA = "Mozilla/5.0 (compatible; LeakFinderBot/0.1; +https://app.merryshipmas.com)"


def _guess_page_type(low: str, buttons: list[str], has_price: bool) -> str:
    btn = " ".join(buttons).lower()
    if re.search(r"add to cart|add to bag|shop now", low):
        return "ecommerce"
    if re.search(r"free tool|100% free|free forever|open[- ]source|no sign ?up|try it free|it's free|completely free", low) and not has_price:
        return "free_tool"
    if re.search(r"free trial|book a demo|request a demo|per month|/mo\b|per user", low) or "demo" in btn:
        return "saas"
    if re.search(r"call us|get a (free )?quote|book (an )?appointment|near you|our clinic|service area|book now", low):
        return "local_service"
    return "general"


def extract_url(text: str) -> str | None:
    for m in URL_RE.finditer(text or ""):
        candidate = m.group(0).rstrip(".,);:!?")
        if "." not in candidate:
            continue
        if not candidate.lower().startswith("http"):
            candidate = "https://" + candidate
        host = urlparse(candidate).hostname or ""
        if "." in host:
            return candidate
    return None


def extract_urls(text: str, limit: int = 2) -> list[str]:
    """All distinct page URLs in the message, in order (max `limit`)."""
    found: list[str] = []
    rest = text or ""
    while len(found) < limit:
        url = extract_url(rest)
        if not url:
            break
        bare = url.split("://", 1)[1]
        idx = rest.find(bare)
        rest = rest[idx + len(bare):] if idx >= 0 else ""
        if url not in found:
            found.append(url)
    return found


def fetch_snapshot(url: str, timeout: float = 6.0, max_bytes: int = 4_000_000) -> dict:
    started = time.perf_counter()
    if not is_public_url(url):
        raise BlockedURL("only public http(s) pages can be checked")
    # Open the page the way an ad click does: with a gclid and UTM tags, then see if they survive redirects.
    probe = url + ("&" if "?" in url else "?") + f"gclid={PROBE}&utm_source=leakfinder&utm_medium=cpc"
    req = urllib.request.Request(probe, headers={"User-Agent": UA, "Accept": "text/html"})
    with SAFE_OPENER.open(req, timeout=timeout) as resp:
        raw = resp.read(max_bytes)
        final_url = resp.geturl()
        charset = resp.headers.get_content_charset() or "utf-8"
    server_ms = int((time.perf_counter() - started) * 1000)
    final_clean = _strip_probe(final_url)
    redirected = _norm(final_clean) != _norm(url)
    params_kept = PROBE in final_url
    html = raw.decode(charset, errors="replace")
    soup = BeautifulSoup(html, "html.parser")
    tracking = detect_tracking(html)
    script_count = len(soup.find_all("script", src=True))
    image_count = len(soup.find_all("img"))

    for tag in soup(["script", "style", "noscript", "svg"]):
        tag.decompose()

    title = (soup.title.string or "").strip() if soup.title and soup.title.string else ""
    h1_tag = soup.find("h1")
    h1 = h1_tag.get_text(" ", strip=True) if h1_tag else ""
    meta = soup.find("meta", attrs={"name": re.compile("^description$", re.I)})
    meta_description = (meta.get("content") or "").strip() if meta else ""
    viewport = bool(soup.find("meta", attrs={"name": re.compile("^viewport$", re.I)}))

    body_text = soup.get_text(" ", strip=True)
    above_fold = body_text[:700]

    buttons = []
    for el in soup.find_all(["a", "button"]):
        label = el.get_text(" ", strip=True)
        if label and len(label) <= 40 and CTA_WORDS.search(label):
            buttons.append(label)
    # Approximation of "first screen": CTAs whose text appears early in the page text.
    early_ctas = [b for b in buttons if 0 <= body_text.find(b) < 700]

    forms = soup.find_all("form")
    max_fields = 0
    field_names: list[str] = []
    for f in forms:
        fields = [i for i in f.find_all(["input", "select", "textarea"])
                  if (i.get("type") or "").lower() not in ("hidden", "submit", "button", "image", "reset")]
        # Only lead/contact forms count (has an email, phone or name field); skips cart and search forms.
        is_lead = any(
            (i.get("type") or "").lower() in ("email", "tel")
            or re.search(r"e-?mail|phone|tel|name|имя|почт|телефон|контакт|contact", " ".join(
                str(i.get(a) or "") for a in ("name", "id", "placeholder", "aria-label")), re.I)
            for i in fields)
        if is_lead and len(fields) > max_fields:
            max_fields = len(fields)
            field_names = list(dict.fromkeys(_field_label(soup, i) for i in fields))

    low = body_text.lower()
    return {
        "page_type": _guess_page_type(low, buttons, bool(PRICE_RE.search(body_text))),
        "h1_len": len(h1),
        "distinct_ctas": len(set(b.lower() for b in buttons)),
        "has_video": bool(soup.find(["video", "iframe"])),
        "url": final_clean,
        "redirected_to": final_clean if redirected else None,
        "click_ids_kept": params_kept,
        "contact_links": _contact_links(html),
        "title": title[:120],
        "h1": h1[:160],
        "meta_description": meta_description[:200],
        "above_fold_text": above_fold,
        "ctas_above_fold": list(dict.fromkeys(early_ctas))[:5],
        "ctas_total": list(dict.fromkeys(buttons))[:10],
        "has_form": bool(forms),
        "form_fields": max_fields,
        "social_proof": bool(PROOF_RE.search(body_text)),
        "has_price": bool(PRICE_RE.search(body_text)),
        "has_phone": bool(re.search(r"tel:|\+\d[\d\s\-()]{7,}", html)),
        "mobile_viewport": viewport,
        "server_ms": server_ms,
        "page_kb": len(raw) // 1024,
        "script_count": script_count,
        "image_count": image_count,
        "form_field_names": [n for n in field_names if n][:8],
        "button_labels": list(dict.fromkeys(buttons))[:8],
        "tracking": tracking,
    }


PROBE = "lftest7"


def _strip_probe(u: str) -> str:
    parts = urllib.parse.urlsplit(u)
    q = [(k, v) for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
         if not (k == "gclid" and v == PROBE) and not (k in ("utm_source", "utm_medium") and v in ("leakfinder", "cpc"))]
    return urllib.parse.urlunsplit(parts._replace(query=urllib.parse.urlencode(q)))


def _norm(u: str) -> str:
    p = urllib.parse.urlsplit(u)
    host = (p.hostname or "").lower().removeprefix("www.")
    return host + (p.path.rstrip("/") or "")


def _contact_links(html: str) -> dict:
    out = {
        "phone": len(re.findall(r"href=[\"']tel:", html, re.I)),
        "whatsapp": len(re.findall(r"href=[\"'][^\"']*(wa\.me/|api\.whatsapp\.com|whatsapp://)", html, re.I)),
        "telegram": len(re.findall(r"href=[\"'][^\"']*(t\.me/|telegram\.me/|tg://)", html, re.I)),
        "email": len(re.findall(r"href=[\"']mailto:", html, re.I)),
    }
    return {k: v for k, v in out.items() if v}


def _field_label(soup, el) -> str:
    """Human name for a form field: <label for>, aria-label, placeholder or name."""
    fid = el.get("id")
    if fid:
        lab = soup.find("label", attrs={"for": fid})
        if lab and lab.get_text(strip=True):
            return lab.get_text(" ", strip=True)[:30]
    for attr in ("aria-label", "placeholder", "name"):
        val = (el.get(attr) or "").strip()
        if val:
            return re.sub(r"[_\-\[\]]+", " ", val).strip()[:30]
    return el.name
