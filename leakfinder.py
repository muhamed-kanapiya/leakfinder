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
from page_fetcher import extract_urls, fetch_snapshot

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

# (check(page) -> bool, weight, problem, fix(page) -> str)
RULES = [
    (lambda p: not p["ctas_above_fold"], 25, "No clear call-to-action on the first screen",
     lambda p: f"Put one obvious button in the first screen, e.g. {CTA_EXAMPLE[p['page_type']]}."),
    (lambda p: not p["h1"], 20, "No main headline (H1)",
     lambda p: "Add one H1 that states the result the visitor gets."),
    (lambda p: bool(re.match(r"\s*(welcome|about|home)\b", p["h1"], re.I)), 15,
     "Headline talks about you, not the visitor's result",
     lambda p: "Rewrite the H1 as an outcome: '[Result] in [time] without [pain]'."),
    (lambda p: not p["social_proof"], 15, "No visible social proof",
     lambda p: ("Show usage numbers or 2-3 user quotes near the first button."
                if p["page_type"] == "free_tool"
                else "Add 3 short reviews or client logos near the first button.")),
    (lambda p: p["form_fields"] > 4, 10, "Lead form is too long",
     lambda p: "Cut the form to name + phone or email; ask the rest later."),
    (lambda p: p["server_ms"] > 1500, 10, "Page responds slowly",
     lambda p: f"Server took {p['server_ms']} ms. Add caching or a CDN and compress images; aim for under 1s."),
    (lambda p: not p["mobile_viewport"], 10, "Not set up for mobile",
     lambda p: "Add a responsive viewport tag and test on a phone."),
    (lambda p: not p["has_price"] and p["page_type"] in ("saas", "ecommerce", "local_service"), 5,
     "No price or starting price",
     lambda p: "Show a 'from $X' price so ad clicks pre-qualify themselves."),
    (lambda p: not p["has_phone"] and p["page_type"] == "local_service", 8,
     "No phone number for a local service",
     lambda p: "Put a click-to-call number in the header; many ad clicks are on mobile."),
    (lambda p: not p["meta_description"], 5, "Missing meta description",
     lambda p: "Write a 150-character meta description with the main offer."),
    # Lower-priority quick wins, so the reply always has 3 findings.
    (lambda p: p["h1_len"] > 70, 3, "Headline is too long to scan",
     lambda p: f"H1 is {p['h1_len']} characters; cut it to under 60 so it reads in one glance."),
    (lambda p: p["distinct_ctas"] > 6, 3, "Too many competing buttons",
     lambda p: f"{p['distinct_ctas']} different calls to action; keep one primary action per screen."),
    (lambda p: p["page_kb"] > 800, 3, "Heavy page",
     lambda p: f"HTML alone is {p['page_kb']} KB; trim scripts and lazy-load below-the-fold media."),
    (lambda p: len(p["meta_description"]) > 160, 2, "Meta description gets cut off",
     lambda p: "Keep it under 155 characters so the offer shows fully in search and ad previews."),
    (lambda p: not p["has_video"] and p["page_type"] in ("saas", "free_tool"), 2,
     "No product demo on the page",
     lambda p: "Add a 20-30s demo GIF or video near the first button to show the result."),
]

QUICK_WINS = [
    ("Test a sharper headline", "A/B test an outcome-first H1 against the current one; headline tests often move conversion most."),
    ("Repeat the main button lower on the page", "Add the same primary CTA after the main benefits so scrollers can act."),
    ("Match the page to the ad", "Use the exact words from your ad headline in the H1 so the click feels continuous."),
]

SYSTEM_PROMPT = (
    "You are LeakFinder, a senior performance marketer auditing a landing page that receives paid ad traffic. "
    "You get a JSON snapshot of the page, its page_type, and rule-based findings. Tailor advice to the page_type "
    "(never suggest adding a price to a free tool). Return ONLY JSON: "
    '{"score": 0-100, "verdict": "<=18 words", "leaks": [{"problem": "<=12 words", "fix": "<=22 words, concrete, '
    'quote or rewrite actual page text when possible"}]} with exactly 3 leaks, most costly first. '
    "Be specific to this page. No generic advice."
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
                         ("has_video", False), ("has_phone", False), ("page_kb", 0)):
        page.setdefault(key, default)
    hits = sorted(((w, prob, fix(page)) for chk, w, prob, fix in RULES if chk(page)), key=lambda h: -h[0])
    score = max(5, 100 - sum(w for w, _, _ in hits))
    leaks = [{"problem": p, "fix": f} for _, p, f in hits]
    for problem, fix in QUICK_WINS:
        if len(leaks) >= 3:
            break
        leaks.append({"problem": problem, "fix": fix, "quick_win": True})
    return {"score": score, "leaks": leaks}


def _parse_json(text: str) -> dict | None:
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except json.JSONDecodeError:
        return None


def _llm_ready() -> bool:
    cfg = resolve_llm_config()
    return bool(cfg["api_key"] and cfg["model_id"])


def _page_for_llm(page: dict) -> dict:
    return {k: v for k, v in page.items() if k not in ("url",)}


def _audit_one(page: dict, use_llm: bool) -> dict:
    rules = rule_checks(page)
    result = {"score": rules["score"], "verdict": "", "leaks": rules["leaks"][:3], "model": "rules-only"}
    if use_llm:
        try:
            llm = complete_sync(json.dumps({"page": _page_for_llm(page), "rule_findings": rules["leaks"][:5]},
                                           ensure_ascii=False), system_prompt=SYSTEM_PROMPT)
            data = _parse_json(llm["text"]) or {}
            leaks = [l for l in data.get("leaks", []) if isinstance(l, dict) and l.get("problem")]
            if leaks:
                # top up from rules if the model returned fewer than 3
                for extra in rules["leaks"]:
                    if len(leaks) >= 3:
                        break
                    if extra["problem"] not in {l["problem"] for l in leaks}:
                        leaks.append(extra)
                result = {"score": int(data.get("score", rules["score"])), "verdict": str(data.get("verdict", "")),
                          "leaks": leaks[:3], "model": llm["model"]}
        except Exception:
            result["fallback"] = True
    return result


def _fail(url: str, exc: Exception, started: float) -> dict:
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


def run_audit(user_text: str) -> dict:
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

    override = _type_override(re.sub(r"https?://\S+", " ", user_text))
    pages = _fetch_all(urls)
    for url, page in zip(urls, pages):
        if isinstance(page, Exception):
            return _fail(url, page, started)
        if override:
            page["page_type"] = override

    use_llm = _llm_ready()
    if len(pages) == 1:
        return _single_reply(pages[0], _audit_one(pages[0], use_llm), started)
    return _compare_reply(pages, use_llm, started)


def _single_reply(page: dict, result: dict, started: float) -> dict:
    lines = [f"**Score: {result['score']}/100** for {page['url']}",
             f"Page type: {PAGE_TYPE_LABEL[page['page_type']]} (tell me if it's different, e.g. \"it's a free tool\")"]
    if result.get("verdict"):
        lines.append(result["verdict"])
    lines.append("")
    for i, leak in enumerate(result["leaks"], 1):
        tag = " (quick win)" if leak.get("quick_win") else ""
        lines.append(f"{i}. **{leak['problem']}**{tag}: {leak.get('fix', '')}")
    return {
        "title": "LeakFinder: where this page loses ad money",
        "summary": "\n".join(lines),
        "actions": ["Compare with a competitor: `Compare <your URL> vs <their URL>`"],
        "model": result["model"],
        "latency_ms": int((time.perf_counter() - started) * 1000),
        "status": "completed_rules_fallback" if result.get("fallback") else "completed",
        "audits": [{"url": page["url"], "page_type": page["page_type"], **result}],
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

    if use_llm:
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
        except Exception:
            pass

    def row(label: str, page: dict, res: dict) -> str:
        top = res["leaks"][0]["problem"] if res["leaks"] else "none"
        return f"| {label} | {res['score']}/100 | {PAGE_TYPE_LABEL[page['page_type']]} | {page['server_ms']} ms | {top} |"

    lines = [
        f"**Winner: {'tie' if winner == 'tie' else 'Page ' + winner}**. {verdict}",
        "",
        "| Page | Score | Type | Server | Biggest leak |",
        "| --- | --- | --- | --- | --- |",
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
        "audits": [{"url": a["url"], "page_type": a["page_type"], **a_res},
                   {"url": b["url"], "page_type": b["page_type"], **b_res}],
    }
