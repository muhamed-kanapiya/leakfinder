"""Abuse protection shared by the web API and the agent.

- is_public_url(): blocks private, loopback, link-local and reserved addresses (SSRF),
  checked again on every redirect.
- llm_budget_ok(): caps paid LLM calls per day; after the cap, audits fall back to rules.
- Cache: identical requests within 30 minutes reuse the last result (no new fetch, no tokens).
"""

from __future__ import annotations

import ipaddress
import os
import socket
import threading
import time
import urllib.parse
import urllib.request
from collections import OrderedDict

_lock = threading.Lock()


def _host_is_public(host: str) -> bool:
    if not host:
        return False
    host = host.strip("[]").lower()
    if host in ("localhost",) or host.endswith((".local", ".internal", ".localhost")):
        return False
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror:
        return True  # let the fetch fail normally; nothing to reach
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        if (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved
                or ip.is_multicast or ip.is_unspecified):
            return False
    return True


def is_public_url(url: str) -> bool:
    try:
        p = urllib.parse.urlsplit(url)
    except ValueError:
        return False
    if p.scheme not in ("http", "https"):
        return False
    if p.port not in (None, 80, 443):
        return False
    return _host_is_public(p.hostname or "")


class BlockedURL(Exception):
    pass


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not is_public_url(newurl):
            raise BlockedURL("redirect to a non-public address")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


SAFE_OPENER = urllib.request.build_opener(_SafeRedirect)

# ---- daily LLM budget -------------------------------------------------------
_LLM_DAY = {"day": "", "count": 0}


def llm_budget_ok() -> bool:
    cap = int(os.getenv("LLM_DAILY_CAP", "400") or 400)
    today = time.strftime("%Y-%m-%d", time.gmtime())
    with _lock:
        if _LLM_DAY["day"] != today:
            _LLM_DAY.update(day=today, count=0)
        if _LLM_DAY["count"] >= cap:
            return False
        _LLM_DAY["count"] += 1
        return True


def llm_used_today() -> int:
    return _LLM_DAY["count"] if _LLM_DAY["day"] == time.strftime("%Y-%m-%d", time.gmtime()) else 0


# ---- result cache -----------------------------------------------------------
_CACHE: "OrderedDict[str, tuple[float, dict]]" = OrderedDict()
CACHE_TTL = 1800
CACHE_MAX = 300


def cache_get(key: str) -> dict | None:
    with _lock:
        hit = _CACHE.get(key)
        if not hit:
            return None
        if time.time() - hit[0] > CACHE_TTL:
            _CACHE.pop(key, None)
            return None
        _CACHE.move_to_end(key)
        return hit[1]


def cache_put(key: str, value: dict) -> None:
    with _lock:
        _CACHE[key] = (time.time(), value)
        _CACHE.move_to_end(key)
        while len(_CACHE) > CACHE_MAX:
            _CACHE.popitem(last=False)


LAST_LLM = {"error": None, "at": None, "ok_at": None}


def note_llm(error: str | None) -> None:
    now = time.strftime("%H:%M:%S", time.gmtime())
    if error:
        LAST_LLM.update(error=error[:200], at=now)
    else:
        LAST_LLM.update(ok_at=now)
