# LeakFinder

![tag:innovationlab](https://img.shields.io/badge/innovationlab-3D8BD3)
![tag:hackathon](https://img.shields.io/badge/hackathon-5F43F1)

**Find where your landing page loses ad money.** Paste the page your ads send people to. In about 10 seconds LeakFinder scores it, names the 3 spots where visitors drop off with a fix for each, and checks whether your analytics, ad pixels and conversion events are set up.

- **Web app (no sign-up):** https://muhamed-kanapiya.github.io/leakfinder/
- **AI agent on ASI:One:** https://asi1.ai/ai/agent1qwygf2y7ryk2hj40y7gl23sus0eatdcc0ukshu7uuwsg40kc758yw6psl40
- **Agentverse address:** `agent1qwygf2y7ryk2hj40y7gl23sus0eatdcc0ukshu7uuwsg40kc758yw6psl40`

Try in ASI:One:

```
Audit https://yoursite.com
Compare https://yoursite.com vs https://competitor.com
Audit https://yoursite.com, it's a free tool
```

Built for the [Merry Shipmas](https://merryshipmas.com) hackathon (Fetch.ai challenge, Nebius and Shelled power-ups).

## What it checks

| Area | What LeakFinder looks for |
| --- | --- |
| Call to action | A clear button on the first screen, and whether too many buttons compete (it quotes their labels) |
| Headline | Missing H1, a headline about the company instead of the visitor's result, a headline too long to scan |
| Trust | Reviews, client logos or usage numbers |
| Lead form | Number of fields, listed by name; cart and search forms are ignored |
| Speed | Server response time, measured live; number of scripts loading with the page |
| Mobile | Responsive viewport |
| Price and phone | A starting price for stores and software, a phone number for local businesses; never a price tip for a free tool |
| Tracking | Google Analytics 4, Google Tag Manager, Google Ads tag, Meta Pixel, Yandex Metrica, TikTok, LinkedIn Insight |
| Conversions | Lead/Purchase pixel events, Google Ads conversions, Yandex Metrica goals, GA4 lead events |
| Competitor | Side-by-side score, biggest leak, tracking, and what the weaker page should change |

Tips adapt to the detected page type (free tool, software, online store, local service, general landing page). The user can correct it in the message, e.g. "it's a free tool".

When tags load through Google Tag Manager, from app bundles or only after the cookie banner is accepted, LeakFinder says they **can't be confirmed from outside** instead of reporting them missing, and points to Google Tag Assistant, Meta Pixel Helper or GTM Preview.

## How it works

```
ASI:One chat ──► uAgent (Chat Protocol, mailbox) ──┐
                                                    ├──► run_audit()
Web page (GitHub Pages) ──► POST /api/audit ───────┘        │
                                                             ├─ fetch the live page (≤ 6 s, real tool call)
                                                             ├─ rule checks for the page type + tracking scan
                                                             └─ open model on Nebius Token Factory ranks leaks
                                                                and writes fixes as JSON (≤ 8 s, falls back to rules)
```

- Every reply acknowledges immediately and finishes under the 15 s guard (the challenge limit is 20 s).
- Every reply shows which model wrote it and how long it took.
- User telemetry is hashed client-side (HMAC-SHA256) before it is sent to Merry Shipmas.
- The web API is rate-limited (20 checks per IP per 10 minutes) and doesn't log the addresses checked.

| File | Role |
| --- | --- |
| `agent.py` | uAgent with Chat Protocol, SLA guard, telemetry, starts the web API |
| `leakfinder.py` | Audit and compare logic, scoring, prompts |
| `page_fetcher.py` | Live page fetch and snapshot (headline, buttons, forms, speed, page type) |
| `tracking.py` | Analytics, pixel and conversion event detection |
| `web_api.py` | Public `POST /api/audit` endpoint with CORS and rate limit |
| `llm_client.py` | Nebius Token Factory (OpenAI-compatible) client |
| `docs/index.html` | The web app on GitHub Pages |

## Changelog

| Version | Date | What changed | Why |
| --- | --- | --- | --- |
| v5 | 19 Dec 2026 | Ad-click test: opens the page with a gclid and UTM tags and flags redirects that drop them. Optional ad headline or keyword for a message-match check. More pixels (Microsoft Ads, VK, X, Pinterest, Snap, Reddit), Clarity, Hotjar, Consent Mode v2, enhanced conversions, server-side tagging. CRM and form detection (HubSpot, amoCRM/Kommo, Bitrix24, Pipedrive, Salesforce, Zoho, Calendly, Typeform...) and untracked call/WhatsApp clicks. Report animation and a tester-feedback section on the page. | Ad budgets also leak after the page: in redirects, untracked calls and leads that never reach a CRM. |
| v4 | 19 Dec 2026 | Fixes are written by DeepSeek V4.1 Flash on Nebius Token Factory (open model), checked against the rule findings, about 4 s per audit; falls back to rules if the model is slow. Abuse protection: only public pages can be checked (private and internal addresses blocked, redirects too), 30-minute result cache, per-IP and daily model-call limits, hidden form trap for bots. Contact by Telegram, WhatsApp or email and paid services on the page. | Testers wanted fixes that read like a person wrote them, not a checklist. A public API that opens any URL needs limits before more people find it. |
| v3 | 18 Dec 2026 | Tracking audit (GA4, GTM, Google Ads, Meta Pixel, Yandex Metrica, TikTok, LinkedIn, conversion events). Leaks name the exact element: button labels, form field names, headline text. Only real lead forms count. Script count replaces the HTML-size "heavy page" check. Quick wins quote the page's own headline and button. Example report on the web page. | Peer feedback: generic quick win took a real leak's slot, "form too long" didn't say which form, HTML-only size was misleading; a tester couldn't try the agent behind the ASI:One login. |
| v2 | 17 Dec 2026 | Always 3 findings. Real side-by-side compare with winner and score table. Tips tailored to the page type, no price tip for free tools. Public web app without sign-up, backed by a new HTTP API. | Peer feedback: got 2 leaks instead of 3, compare didn't compare, price tip didn't fit a free tool. |
| v1 | 17 Dec 2026 | Fetch.ai agent on ASI:One: live page fetch, rule checks, score and top leaks with fixes. | First version. |

A first prototype of the web page was built with Shelled AI; the current page was redesigned by hand.

## Run it yourself

```bash
cp .env.example .env   # set AGENT_SEED, NEBIUS_API_KEY, NEBIUS_MODEL_ID, MS_PROJECT_ID, MS_INGEST_KEY
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python3 agent.py --local-test "Audit https://stripe.com"
python3 test_leakfinder.py && python3 test_tracking.py && python3 test_smoke.py
python3 agent.py        # runs the agent; set PORT to also serve the web API
```

Without `NEBIUS_API_KEY` the agent still works on rule checks alone.

## Author

Muhamed-Kanapiya, performance marketer (Google Ads) and web developer, [kanapiya.tech](https://kanapiya.tech).
