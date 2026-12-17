# LeakFinder

![tag:innovationlab](https://img.shields.io/badge/innovationlab-3D8BD3)
![tag:hackathon](https://img.shields.io/badge/hackathon-5F43F1)

AI agent on Fetch.ai / ASI:One that audits a landing page in under 20 seconds and returns the top 3 places it loses ad money, with fixes.

**Try it:** `Audit https://yoursite.com`

How it works: live page fetch (real tool call) -> rule checks -> open model on Nebius Token Factory ranks leaks and writes fixes as JSON. Every reply shows model + latency.

Built on the Merry Shipmas `shipmas-starter/fetch-agent` (Chat Protocol, 15s SLA guard, hashed user telemetry).

## Web page

`docs/index.html` is the public LeakFinder page (GitHub Pages). It calls the same audit engine through the agent's HTTP API (`POST /api/audit` in `web_api.py`). A first prototype of this page was built with Shelled AI; this version was redesigned by hand.

## Run
```bash
cp .env.example .env   # set AGENT_SEED, NEBIUS_API_KEY, NEBIUS_MODEL_ID, MS_PROJECT_ID, MS_INGEST_KEY
python3 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt
python3 agent.py --local-test "Audit https://stripe.com"
python3 test_leakfinder.py && python3 test_smoke.py
python3 agent.py
```
