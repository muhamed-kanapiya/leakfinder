"""LeakFinder specialist task: live page -> rule checks -> open-model audit.

Flow (budget ~12s total, under the 15s SLA guard):
1. fetch_snapshot(): real tool call, live HTTP fetch of the landing page (<=6s).
2. rule_checks(): deterministic leak signals, always available.
3. Nebius open model ranks the top 3 leaks and writes concrete fixes as JSON.
   Without a key, the rule results are returned so the agent never hangs.
"""

from __future__ import annotations

import json
import re
import time

from llm_client import complete_sync, resolve_llm_config
from page_fetcher import extract_url, fetch_snapshot

# (check, weight, problem, fix)
RULES = [
    (lambda p: not p["ctas_above_fold"], 25, "No clear call-to-action on the first screen",
     "Put one obvious button in the first screen, e.g. 'Get a free quote'."),
    (lambda p: not p["h1"], 20, "No main headline (H1)",
     "Add one H1 that states the result the visitor gets."),
    (lambda p: bool(re.match(r"\s*(welcome|about|home)\b", p["h1"], re.I)), 15,
     "Headline talks about you, not the visitor's result",
     "Rewrite the H1 as an outcome: '[Result] in [time] without [pain]'."),
    (lambda p: not p["social_proof"], 15, "No visible social proof",
     "Add 3 short reviews or client logos near the first button."),
    (lambda p: p["form_fields"] > 4, 10, "Lead form is too long",
     "Cut the form to name + phone or email; ask the rest later."),
    (lambda p: p["server_ms"] > 1500, 10, "Page responds slowly",
     "Add caching or a CDN and compress images; aim for under 1s."),
    (lambda p: not p["meta_description"], 5, "Missing meta description",
     "Write a 150-character meta description with the main offer."),
    (lambda p: not p["mobile_viewport"], 10, "Not set up for mobile",
     "Add a responsive viewport tag and test on a phone."),
    (lambda p: not p["has_price"], 5, "No price or starting price",
     "Show a 'from $X' price so ad clicks pre-qualify themselves."),
]

SYSTEM_PROMPT = (
    "You are LeakFinder, a senior performance marketer auditing a landing page that receives paid ad traffic. "
    "You get a JSON snapshot of the page and rule-based findings. Return ONLY JSON: "
    '{"score": 0-100, "verdict": "<=18 words", "leaks": [{"problem": "<=12 words", "fix": "<=22 words, concrete, '
    'quote or rewrite actual page text when possible"}]} with exactly 3 leaks, most costly first. '
    "Be specific to this page. No generic advice."
)


def rule_checks(page: dict) -> dict:
    hits = sorted(((w, prob, fix) for chk, w, prob, fix in RULES if chk(page)), key=lambda h: -h[0])
    score = max(5, 100 - sum(w for w, _, _ in hits))
    return {"score": score, "leaks": [{"problem": p, "fix": f} for _, p, f in hits]}


def _parse_json(text: str) -> dict | None:
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except json.JSONDecodeError:
        return None
    leaks = [l for l in data.get("leaks", []) if isinstance(l, dict) and l.get("problem")]
    if not leaks:
        return None
    return {"score": int(data.get("score", 50)), "verdict": str(data.get("verdict", "")), "leaks": leaks[:3]}


def run_audit(user_text: str) -> dict:
    """Returns {title, summary, actions, model, latency_ms, status}."""
    started = time.perf_counter()
    url = extract_url(user_text)
    if not url:
        return {
            "title": "LeakFinder",
            "summary": "Send me a landing page URL and I'll find where it loses ad money.\n"
                       "Example: `Audit https://yoursite.com`",
            "actions": [],
            "model": "n/a",
            "latency_ms": int((time.perf_counter() - started) * 1000),
            "status": "need_url",
        }

    try:
        page = fetch_snapshot(url, timeout=6.0)
    except Exception as exc:
        return {
            "title": "LeakFinder: the page did not load",
            "summary": f"I could not load {url} within 6 seconds ({type(exc).__name__}).\n"
                       "If ad visitors see the same, that is your biggest leak: most people leave "
                       "before a slow page finishes loading. Check the URL and try again.",
            "actions": ["Send the exact URL your ads point to."],
            "model": "n/a",
            "latency_ms": int((time.perf_counter() - started) * 1000),
            "status": "fetch_failed",
        }
    rules = rule_checks(page)
    model = "rules-only"
    result = {"score": rules["score"], "verdict": "", "leaks": rules["leaks"][:3]}
    status = "completed"

    cfg = resolve_llm_config()
    if cfg["api_key"] and cfg["model_id"]:
        prompt = json.dumps({"page": {k: v for k, v in page.items() if k != "url"},
                             "rule_findings": rules["leaks"][:5]}, ensure_ascii=False)
        try:
            llm = complete_sync(prompt, system_prompt=SYSTEM_PROMPT)
            parsed = _parse_json(llm["text"])
            if parsed:
                result = parsed
                model = llm["model"]
            else:
                status = "completed_rules_fallback"
        except Exception:
            status = "completed_rules_fallback"

    lines = [f"**Score: {result['score']}/100** for {page['url']}"]
    if result.get("verdict"):
        lines.append(result["verdict"])
    lines.append("")
    if not result["leaks"]:
        lines.append("No major leaks found. Nice page.")
    for i, leak in enumerate(result["leaks"], 1):
        lines.append(f"{i}. **{leak['problem']}**: {leak.get('fix', '')}")

    return {
        "title": "LeakFinder: where this page loses ad money",
        "summary": "\n".join(lines),
        "actions": ["Send another URL to audit, or a competitor's page to compare."],
        "model": model,
        "latency_ms": int((time.perf_counter() - started) * 1000),
        "status": status,
    }
