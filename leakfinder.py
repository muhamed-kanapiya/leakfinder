"""LeakFinder specialist task: live page -> rule checks -> open-model audit.

Flow (budget ~12s total, under the 15s SLA guard):
1. fetch_snapshot(): real tool call, live HTTP fetch of the landing page (<=6s).
   Two URLs in one message are fetched in parallel and compared side by side.
2. rule_checks(): deterministic leak signals tailored to the page type
   (free tool, SaaS, e-commerce, local service, general). Always returns 3 findings.
3. Nebius open model ranks the top 3 leaks and writes concrete fixes as JSON.
   Without a key, the rule results are returned so the agent never hangs.

v2 (feedback from Merry Shipmas peer review):
- always exactly 3 leaks (lower-priority quick wins fill the list)
- "compare A vs B" returns a real side-by-side verdict
- tips are tailored to the detected page type (no price tip for free tools);
  the user can override it, e.g. "it's a free tool".
"""

from __future__ import annotations

import json
import re
import time
from concurrent.futures import ThreadPoolExecutor

from llm_client import complete_sync, resolve_llm_config
from guard import cache_get, cache_put, llm_budget_ok, note_llm
from page_fetcher import extract_urls, fetch_snapshot
from tracking import summary_line as tracking_line

PAGE_TYPE_LABEL = {
    "free_tool": "free tool",
    "saas": "SaaS / software",
    "ecommerce": "online store",
    "local_service": "local service",
    "general": "landing page",
}

CTA_EXAMPLE = {
    "free_tool": "'Try it free, no sign-up'",
    "saas": "'Start free trial'",
    "ecommerce": "'Shop the bestseller'",
    "local_service": "'Get a free quote'",
    "general": "'Get started'",
}

def _names(items: list, n: int = 4) -> str:
    items = [f"'{i}'" for i in items if i][:n]
    return ", ".join(items)


def _form_fix(p: dict) -> str:
    names = _names(p.get("form_field_names", []), 6)
    listed = f" ({names})" if names else ""
    return f"The form asks for {p['form_fields']} fields{listed}. Keep a name and one contact; ask the rest after they reply."


def _buttons_fix(p: dict) -> str:
    names = _names(p.get("button_labels", []), 4)
    return (f"{p['distinct_ctas']} different calls to action compete, e.g. {names}. "
            "Pick one primary action per screen and make the rest plain links.")


STOP = set("the and for with you your our from that this are was get now best free top new how what why buy online near".split()
           + "для как что это все вас наш ваш или при без под над".split())


def _words(text: str) -> list[str]:
    return [w for w in re.findall(r"[a-zA-Zа-яА-ЯёЁәғқңөұүһіӘҒҚҢӨҰҮҺІ0-9]{3,}", (text or "").lower()) if w not in STOP]


def ad_match(page: dict) -> dict | None:
    """How much of the ad's wording the first screen repeats (message match)."""
    ad = (page.get("ad") or "").strip()
    words = list(dict.fromkeys(_words(ad)))
    if not words:
        return None
    target = " ".join([page.get("h1", ""), page.get("title", ""), page.get("above_fold_text", "")[:400]]).lower()
    hit = [w for w in words if w[:5] in target]
    missing = [w for w in words if w not in hit]
    return {"ad": ad[:120], "ratio": round(len(hit) / len(words), 2), "missing": missing[:5]}


def _ad_fix(p: dict) -> str:
    m = ad_match(p)
    miss = ", ".join(f"'{w}'" for w in m["missing"][:4])
    head = p.get("h1") or p.get("title") or "your page"
    return (f"Your ad says '{m['ad'][:60]}', but the first screen says '{head[:60]}'. "
            f"Missing: {miss}. Repeat these words in the headline so the click feels like the right place; it also lifts Quality Score.")


def _contacts(p: dict) -> str:
    names = {"phone": "phone", "whatsapp": "WhatsApp", "telegram": "Telegram", "email": "email"}
    return ", ".join(names[k] for k in (p.get("contact_links") or {}))


def _tr(p: dict) -> dict:
    return p.get("tracking") or {"tools": {}, "conversions": [], "has_analytics": True, "has_ad_tag": True, "gtm": False, "uncertain": True}


# (check(page) -> bool, weight, problem, fix(page) -> str)
RULES = [
    (lambda p: (ad_match(p) or {}).get("ratio", 1) < 0.5, 14, "Headline doesn't match your ad", _ad_fix),
    (lambda p: bool(p.get("redirected_to")) and not p.get("click_ids_kept", True), 14,
     "Redirect drops the gclid and UTM tags",
     lambda p: (f"An ad click lands, gets redirected to {p['redirected_to'][:60]} and loses ?gclid= and utm_ tags, "
                "so Google Ads and analytics can't credit the sale. Keep the query string in the redirect, or point ads at the final URL.")),
    (lambda p: bool(p.get("contact_links")) and _tr(p)["has_analytics"] and not _tr(p)["conversions"] and not _tr(p)["gtm"], 6,
     "Calls and messenger clicks aren't counted",
     lambda p: (f"The page has {_contacts(p)} links but no conversion events. Track clicks on them as leads in "
                "GA4 or Metrica and import them into your ad account, or ads optimize blind.")),
    (lambda p: _tr(p).get("consent_manager") and ("google_ads" in _tr(p)["tools"] or "ga4" in _tr(p)["tools"])
     and _tr(p).get("consent_mode") != "v2" and not _tr(p)["gtm"], 4,
     "Consent Mode v2 not set",
     lambda p: ("There's a cookie banner, but Google Consent Mode v2 isn't configured, so conversions from EU visitors go missing. "
                "Set consent defaults with ad_user_data and ad_personalization.")),
    (lambda p: p.get("form_fields", 0) > 0 and not _tr(p).get("crm") and not _tr(p).get("chat"), 2,
     "Can't see where form leads go",
     lambda p: ("No CRM or form tool shows in the page code (HubSpot, amoCRM, Bitrix24, Pipedrive...). "
                "Make sure every lead lands in a CRM with its UTM source, not just an inbox.")),
    (lambda p: not p["ctas_above_fold"], 25, "No clear call-to-action on the first screen",
     lambda p: f"Put one obvious button in the first screen, e.g. {CTA_EXAMPLE[p['page_type']]}."),
    (lambda p: not p["h1"], 20, "No main headline (H1)",
     lambda p: "Add one H1 that states the result the visitor gets."),
    (lambda p: bool(re.match(r"\s*(welcome|about|home)\b", p["h1"], re.I)), 15,
     "Headline talks about you, not the visitor's result",
     lambda p: f"Your H1 reads '{p['h1'][:60]}'. Rewrite it as an outcome: '[Result] in [time] without [pain]'."),
    (lambda p: not _tr(p)["has_analytics"] and not _tr(p)["has_ad_tag"] and not _tr(p).get("uncertain"), 15,
     "No analytics or ad tags in the page code",
     lambda p: "Without them you can't see which ad clicks become leads. Add Google Analytics 4 or Yandex Metrica, plus the pixel of the ad platform you use."),
    (lambda p: not p["social_proof"], 15, "No visible social proof",
     lambda p: ("Show usage numbers or 2-3 user quotes near the first button."
                if p["page_type"] == "free_tool"
                else "Add 3 short reviews or client logos near the first button.")),
    (lambda p: p["form_fields"] > 4, 10, "Lead form is too long", _form_fix),
    (lambda p: p["server_ms"] > 1500, 10, "Page responds slowly",
     lambda p: f"Server took {p['server_ms']} ms to answer. Add caching or a CDN; aim for under 1 s."),
    (lambda p: not p["mobile_viewport"], 10, "Not set up for mobile",
     lambda p: "Add a responsive viewport tag and test on a phone."),
    (lambda p: _tr(p)["has_analytics"] and not _tr(p)["has_ad_tag"] and not _tr(p)["gtm"], 8,
     "Analytics but no ad pixel",
     lambda p: "Ad platforms can't learn who converts. Add the Google Ads tag or Meta Pixel for the platform you advertise on."),
    (lambda p: _tr(p)["has_ad_tag"] and not _tr(p)["conversions"] and not _tr(p)["gtm"], 8,
     "Pixel counts visits, not conversions",
     lambda p: ("Found " + ", ".join(v["label"] for v in _tr(p)["tools"].values())
                + " but no conversion event. Fire a Lead or Purchase event on the thank-you step so ads optimize for buyers.")),
    (lambda p: not p["has_price"] and p["page_type"] in ("saas", "ecommerce", "local_service"), 5,
     "No price or starting price",
     lambda p: "Show a 'from $X' price so ad clicks pre-qualify themselves."),
    (lambda p: not p["has_phone"] and p["page_type"] == "local_service", 8,
     "No phone number for a local service",
     lambda p: "Put a click-to-call number in the header; many ad clicks are on mobile."),
    (lambda p: p.get("script_count", 0) > 25, 5, "Too many scripts load",
     lambda p: f"{p['script_count']} script files load with the page. Defer chat widgets and unused trackers so the offer appears sooner."),
    (lambda p: not p["meta_description"], 5, "Missing meta description",
     lambda p: "Write a 150-character meta description with the main offer."),
    # lower-priority, always page-specific
    (lambda p: p["h1_len"] > 70, 3, "Headline is too long to scan",
     lambda p: f"Your H1 is {p['h1_len']} characters ('{p['h1'][:50]}...'). Cut it under 60 so it reads at a glance."),
    (lambda p: p["distinct_ctas"] > 6, 3, "Too many competing buttons", _buttons_fix),
    (lambda p: len(p["meta_description"]) > 160, 2, "Meta description gets cut off",
     lambda p: f"It is {len(p['meta_description'])} characters; keep it under 155 so the offer shows fully in search previews."),
    (lambda p: not p["has_video"] and p["page_type"] in ("saas", "free_tool"), 2,
     "No product demo on the page",
     lambda p: "Add a 20-30 s demo GIF or video near the first button to show the result."),
    (lambda p: _tr(p)["gtm"] and not _tr(p)["conversions"], 2, "Conversion tracking can't be confirmed",
     lambda p: "Tags run through Google Tag Manager, so they're invisible from outside. In GTM Preview, check a Lead or Purchase event fires on submit."),
]


def _quick_wins(p: dict) -> list[tuple[str, str]]:
    """Page-specific smaller improvements, used only to fill the list to 3."""
    wins = []
    if p.get("ctas_above_fold"):
        wins.append(("Repeat your main button lower down",
                     f"Show '{p['ctas_above_fold'][0]}' again after the benefits, so people who scroll can act."))
    if p.get("h1"):
        wins.append(("Test a second headline",
                     f"A/B test '{p['h1'][:55]}' against one that uses the exact words of your best ad."))
    if p.get("title") and p.get("h1") and p["title"].split("|")[0].strip().lower() != p["h1"].strip().lower():
        wins.append(("Align page title and headline",
                     f"The browser title says '{p['title'][:50]}', the headline says something else. Use one message."))
    return wins

SYSTEM_PROMPT = (
    "You are LeakFinder, a senior performance marketer auditing a landing page that receives paid ad traffic. "
    "You get a JSON snapshot of the page, its page_type, and rule-based findings. Tailor advice to the page_type "
    "(never suggest adding a price to a free tool). Return ONLY JSON: "
    '{"score": 0-100, "verdict": "<=18 words", "leaks": [{"problem": "<=12 words", "fix": "<=22 words, concrete, '
    'quote or rewrite actual page text when possible"}]} with exactly 3 leaks, most costly first. '
    "Name the exact element (quote button labels, form field names, the headline text). Include tracking gaps "
    "(analytics, ad pixels, conversion events) when the snapshot shows them. If tracking.uncertain or tracking.gtm is true, pixels and events may load "
    "after consent or from app bundles: never say tracking is missing, say it can't be confirmed from outside. "
    "If page.ad is set, it is the user's ad headline or keyword: check message match with the H1 and first screen. "
    "If click_ids_kept is false, a redirect drops gclid/UTM tags: that is a top leak. "
    "Be specific to this page. No generic advice. No trailing period in problem."
)

COMPARE_PROMPT = (
    "You are LeakFinder, a senior performance marketer. Compare two landing pages (A and B) that compete for the same "
    "ad clicks. You get both snapshots with rule findings. Return ONLY JSON: "
    '{"winner": "A" | "B" | "tie", "verdict": "<=25 words", "copy_from_winner": ["<=18 words", "<=18 words"]}.'
)

TYPE_OVERRIDES = [
    (r"free tool|it'?s free|free app|open[- ]source", "free_tool"),
    (r"\bsaas\b|software|trial", "saas"),
    (r"e-?commerce|online store|shop\b", "ecommerce"),
    (r"local (service|business)|clinic|salon|plumb|repair", "local_service"),
]


def _type_override(text: str) -> str | None:
    for pattern, page_type in TYPE_OVERRIDES:
        if re.search(pattern, text or "", re.I):
            return page_type
    return None


def rule_checks(page: dict) -> dict:
    page.setdefault("page_type", "general")
    for key, default in (("h1_len", len(page.get("h1", ""))), ("distinct_ctas", 0),
                         ("has_video", False), ("has_phone", False), ("page_kb", 0),
                         ("script_count", 0), ("form_field_names", []), ("button_labels", []),
                         ("title", "")):
        page.setdefault(key, default)
    hits = sorted(((w, prob, fix(page)) for chk, w, prob, fix in RULES if chk(page)), key=lambda h: -h[0])
    score = max(5, 100 - sum(w for w, _, _ in hits))
    leaks = [{"problem": p, "fix": f} for _, p, f in hits]
    for problem, fix in _quick_wins(page):
        if len(leaks) >= 3:
            break
        leaks.append({"problem": problem, "fix": fix, "quick_win": True})
    return {"score": score, "leaks": leaks}


def _parse_json(text: str) -> dict | None:
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S)
    m = re.search(r"\{.*\}", text, re.S)
    if m:
        try:
            return json.loads(m.group(0))
        except json.JSONDecodeError:
            pass
    # salvage a cut-off or slightly broken reply: take every complete problem/fix pair
    pairs = re.findall(r'"problem"\s*:\s*"((?:[^"\\]|\\.)*)"\s*,\s*"fix"\s*:\s*"((?:[^"\\]|\\.)*)"', text)
    if not pairs:
        return None
    out = {"leaks": [{"problem": json.loads(f'"{p}"'), "fix": json.loads(f'"{f}"')} for p, f in pairs]}
    sc = re.search(r'"score"\s*:\s*(\d+)', text)
    vd = re.search(r'"verdict"\s*:\s*"((?:[^"\\]|\\.)*)"', text)
    if sc:
        out["score"] = int(sc.group(1))
    if vd:
        out["verdict"] = json.loads(f'"{vd.group(1)}"')
    return out


def _llm_ready() -> bool:
    cfg = resolve_llm_config()
    return bool(cfg["api_key"] and cfg["model_id"])


def _page_for_llm(page: dict) -> dict:
    return {k: v for k, v in page.items() if k not in ("url",)}


def _audit_one(page: dict, use_llm: bool) -> dict:
    rules = rule_checks(page)
    result = {"score": rules["score"], "verdict": "", "leaks": rules["leaks"][:3], "model": "rules-only"}
    if use_llm and llm_budget_ok():
        try:
            llm = complete_sync(json.dumps({"page": _page_for_llm(page), "rule_findings": rules["leaks"][:5]},
                                           ensure_ascii=False), system_prompt=SYSTEM_PROMPT)
            data = _parse_json(llm["text"]) or {}
            leaks = [{**l, "problem": str(l["problem"]).strip().rstrip(".:")} for l in data.get("leaks", [])
                     if isinstance(l, dict) and l.get("problem")]
            note_llm(None if leaks else f"no leaks parsed; {len(llm['text'])} chars, ends: {llm['text'][-120:]!r}")
            if leaks:
                # top up from rules if the model returned fewer than 3
                for extra in rules["leaks"]:
                    if len(leaks) >= 3:
                        break
                    if extra["problem"] not in {l["problem"] for l in leaks}:
                        leaks.append(extra)
                result = {"score": int(data.get("score", rules["score"])), "verdict": str(data.get("verdict", "")),
                          "leaks": leaks[:3], "model": llm["model"]}
        except Exception as exc:
            result["fallback"] = True
            print(f"LLM fallback: {type(exc).__name__}: {str(exc)[:160]}", flush=True)
            note_llm(f"{type(exc).__name__}: {str(exc)[:160]}")
    return result


def _fail(url: str, exc: Exception, started: float) -> dict:
    if type(exc).__name__ == "BlockedURL":
        return {
            "title": "LeakFinder: this address can't be checked",
            "summary": "I only check public web pages (http or https on a normal domain). "
                       "Private, local and internal addresses are blocked.",
            "actions": ["Send the public URL your ads point to."],
            "model": "n/a", "latency_ms": int((time.perf_counter() - started) * 1000),
            "status": "blocked", "audits": [],
        }
    return {
        "title": "LeakFinder: the page did not load",
        "summary": f"I could not load {url} within 6 seconds ({type(exc).__name__}).\n"
                   "If ad visitors see the same, that is your biggest leak: most people leave "
                   "before a slow page finishes loading. Check the URL and try again.",
        "actions": ["Send the exact URL your ads point to."],
        "model": "n/a",
        "latency_ms": int((time.perf_counter() - started) * 1000),
        "status": "fetch_failed",
        "audits": [],
    }


def _fetch_all(urls: list[str]) -> list:
    with ThreadPoolExecutor(max_workers=len(urls)) as pool:
        futures = [pool.submit(fetch_snapshot, u, 6.0) for u in urls]
        out = []
        for f in futures:
            try:
                out.append(f.result())
            except Exception as exc:  # keep position, report later
                out.append(exc)
        return out


AD_RE = re.compile(r"\b(?:ad|ad text|ad headline|keyword)\s*[:=]\s*[\"“']?([^\"”'\n]{3,120})", re.I)


def run_audit(user_text: str, ad: str | None = None) -> dict:
    """Returns {title, summary, actions, model, latency_ms, status, audits}."""
    started = time.perf_counter()
    urls = extract_urls(user_text, limit=2)
    if not urls:
        return {
            "title": "LeakFinder",
            "summary": "Send me a landing page URL and I'll find where it loses ad money.\n"
                       "Example: `Audit https://yoursite.com`\n"
                       "Compare two pages: `Compare https://a.com vs https://b.com`",
            "actions": [],
            "model": "n/a",
            "latency_ms": int((time.perf_counter() - started) * 1000),
            "status": "need_url",
            "audits": [],
        }

    if not ad:
        m = AD_RE.search(user_text)
        ad = m.group(1).strip() if m else None
    ad = (ad or "").strip()[:120] or None
    rest = AD_RE.sub(" ", re.sub(r"https?://\S+", " ", user_text))
    override = _type_override(rest)
    key = "|".join(u.lower().rstrip("/") for u in urls) + "|" + (override or "") + "|" + (ad or "").lower()
    cached = cache_get(key)
    if cached:
        return {**cached, "cached": True, "latency_ms": int((time.perf_counter() - started) * 1000)}
    result = _run_uncached(urls, override, started, ad)
    if result.get("status") == "completed":
        cache_put(key, result)
    return result


def _run_uncached(urls: list[str], override: str | None, started: float, ad: str | None = None) -> dict:
    pages = _fetch_all(urls)
    for url, page in zip(urls, pages):
        if isinstance(page, Exception):
            return _fail(url, page, started)
        if override:
            page["page_type"] = override
        if ad:
            page["ad"] = ad

    use_llm = _llm_ready()
    if len(pages) == 1:
        return _single_reply(pages[0], _audit_one(pages[0], use_llm), started)
    return _compare_reply(pages, use_llm, started)


def _checks(page: dict) -> dict:
    return {"redirected_to": page.get("redirected_to"), "click_ids_kept": page.get("click_ids_kept"),
            "contact_links": page.get("contact_links") or {}, "ad_match": ad_match(page)}


def _single_reply(page: dict, result: dict, started: float) -> dict:
    lines = [f"**Score: {result['score']}/100** for {page['url']}",
             f"Page type: {PAGE_TYPE_LABEL[page['page_type']]} (tell me if it's different, e.g. \"it's a free tool\")"]
    if result.get("verdict"):
        lines.append(result["verdict"])
    lines.append("")
    for i, leak in enumerate(result["leaks"], 1):
        tag = " (quick win)" if leak.get("quick_win") else ""
        lines.append(f"{i}. **{leak['problem']}**{tag}: {leak.get('fix', '')}")
    if page.get("tracking"):
        lines += ["", tracking_line(page["tracking"])]
    if page.get("redirected_to"):
        lines.append("Ad click test: redirects to " + page["redirected_to"] + ", "
                     + ("gclid and UTM tags kept." if page.get("click_ids_kept") else "gclid and UTM tags LOST."))
    else:
        lines.append("Ad click test: gclid and UTM tags arrive intact.")
    if not page.get("ad"):
        lines.append('Tip: add your ad text to check message match, e.g. `Audit site.com ad: "Same-day plumber in Austin"`')
    return {
        "title": "LeakFinder: where this page loses ad money",
        "summary": "\n".join(lines),
        "actions": ["Compare with a competitor: `Compare <your URL> vs <their URL>`"],
        "model": result["model"],
        "latency_ms": int((time.perf_counter() - started) * 1000),
        "status": "completed_rules_fallback" if result.get("fallback") else "completed",
        "audits": [{"url": page["url"], "page_type": page["page_type"], "tracking": page.get("tracking"),
                    "checks": _checks(page), **result}],
    }


def _compare_reply(pages: list[dict], use_llm: bool, started: float) -> dict:
    with ThreadPoolExecutor(max_workers=2) as pool:
        a_res, b_res = pool.map(lambda p: _audit_one(p, False), pages)
    a, b = pages
    gap = a_res["score"] - b_res["score"]
    winner = "A" if gap > 5 else "B" if gap < -5 else "tie"
    loser_res, winner_res = (b_res, a_res) if winner == "A" else (a_res, b_res)
    loser_problems = {l["problem"] for l in loser_res["leaks"]}
    winner_problems = {l["problem"] for l in winner_res["leaks"]}
    copy = [f"{l['problem']}: {l['fix']}"
            for l in loser_res["leaks"] if l["problem"] not in winner_problems and not l.get("quick_win")][:2]
    verdict = ("Both pages are close; the leaks below decide it." if winner == "tie"
               else f"Page {winner} should convert ad clicks better ({max(a_res['score'], b_res['score'])} vs "
                    f"{min(a_res['score'], b_res['score'])}).")
    model = "rules-only"

    if use_llm and llm_budget_ok():
        try:
            llm = complete_sync(json.dumps({
                "A": {"page": _page_for_llm(a), "findings": a_res["leaks"]},
                "B": {"page": _page_for_llm(b), "findings": b_res["leaks"]},
            }, ensure_ascii=False), system_prompt=COMPARE_PROMPT)
            data = _parse_json(llm["text"]) or {}
            if data.get("verdict"):
                verdict = str(data["verdict"])
                winner = data.get("winner", winner) if data.get("winner") in ("A", "B", "tie") else winner
                copy = [str(c) for c in data.get("copy_from_winner", [])][:2] or copy
                model = llm["model"]
        except Exception as exc:
            print(f"LLM fallback (compare): {type(exc).__name__}: {str(exc)[:160]}", flush=True)

    def row(label: str, page: dict, res: dict) -> str:
        top = res["leaks"][0]["problem"] if res["leaks"] else "none"
        tools = ", ".join(v["label"] for v in (page.get("tracking") or {}).get("tools", {}).values()) or "none found"
        return f"| {label} | {res['score']}/100 | {PAGE_TYPE_LABEL[page['page_type']]} | {page['server_ms']} ms | {top} | {tools} |"

    lines = [
        f"**Winner: {'tie' if winner == 'tie' else 'Page ' + winner}**. {verdict}",
        "",
        "| Page | Score | Type | Server | Biggest leak | Tracking |",
        "| --- | --- | --- | --- | --- | --- |",
        row(f"A {a['url']}", a, a_res),
        row(f"B {b['url']}", b, b_res),
    ]
    if copy:
        lines += ["", "**What to change on the weaker page:**"] + [f"- {c}" for c in copy]
    return {
        "title": "LeakFinder: side-by-side comparison",
        "summary": "\n".join(lines),
        "actions": ["Send one URL to get its full top-3 leak list."],
        "model": model,
        "latency_ms": int((time.perf_counter() - started) * 1000),
        "status": "completed",
        "audits": [{"url": a["url"], "page_type": a["page_type"], "tracking": a.get("tracking"), **a_res},
                   {"url": b["url"], "page_type": b["page_type"], "tracking": b.get("tracking"), **b_res}],
    }
