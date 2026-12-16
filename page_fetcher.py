"""Fetch a live landing page and extract a compact conversion snapshot.

Kept small and fast: one HTTP GET with a hard timeout, no browser.
"""

from __future__ import annotations

import re
import time
import urllib.request
from urllib.parse import urlparse

from bs4 import BeautifulSoup

URL_RE = re.compile(r"(https?://[^\s<>\"']+|(?:www\.)?[a-z0-9-]+(?:\.[a-z0-9-]+)+(?:/[^\s<>\"']*)?)", re.I)
CTA_WORDS = re.compile(
    r"\b(get|start|try|book|buy|order|sign ?up|join|request|claim|download|contact|call|"
    r"schedule|subscribe|quote|demo|free|shop|add to cart)\b",
    re.I,
)
PRICE_RE = re.compile(r"(\$|€|£|₸|usd|eur|kzt)\s?\d|\d+\s?(\$|€|£|₸)|/mo\b|per month", re.I)
PROOF_RE = re.compile(r"testimonial|review|rated|stars?\b|customers|clients|trusted by|case stud", re.I)
UA = "Mozilla/5.0 (compatible; LeakFinderBot/0.1; +https://app.merryshipmas.com)"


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


def fetch_snapshot(url: str, timeout: float = 6.0, max_bytes: int = 1_500_000) -> dict:
    started = time.perf_counter()
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/html"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read(max_bytes)
        final_url = resp.geturl()
        charset = resp.headers.get_content_charset() or "utf-8"
    server_ms = int((time.perf_counter() - started) * 1000)
    html = raw.decode(charset, errors="replace")
    soup = BeautifulSoup(html, "html.parser")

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
    for f in forms:
        n = len([i for i in f.find_all(["input", "select", "textarea"])
                 if (i.get("type") or "").lower() not in ("hidden", "submit", "button")])
        max_fields = max(max_fields, n)

    return {
        "url": final_url,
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
    }
