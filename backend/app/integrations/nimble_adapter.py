"""Nimble live web data → pinned market context (verified live 2026-12-05, see docs/research/nimble.md).

Two official sources, fetched through Nimble ``POST /v2/extract`` and parsed locally (deterministic):

* SOFR — NY Fed Markets API ``/api/rates/secured/sofr/last/1.json`` (driver ``auto``; the ``vx6``/default
  drivers hang ~110 s on this URL), CSV fallback with driver ``vx6``.
* Federal Reserve holiday schedule — K.8 page (driver ``vx6``, markdown), parsed from the pipe table with the
  published Saturday/Sunday rules, cross-checked against the rule-computed calendar.

Auth: ``Authorization: Bearer <key>``.  If the key is rejected (401) the adapter uses Nimble's documented
keyless mode for Search/Extract and says so in every record and in health — it never hides the downgrade.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import threading
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any

import httpx

from app.integrations.market_data import MarketDataError, MarketDataProvider, fed_holidays_by_rule

BASE = "https://sdk.nimbleway.com/v2"
SOFR_JSON = "https://markets.newyorkfed.org/api/rates/secured/sofr/last/1.json"
SOFR_CSV = "https://markets.newyorkfed.org/api/rates/secured/sofr/last/1.csv"
K8 = "https://www.federalreserve.gov/aboutthefed/k8.htm"
MONTHS = {m: i for i, m in enumerate(
    "January February March April May June July August September October November December".split(), 1)}
OVERALL_DEADLINE_S = 75.0


def _sha(s: str) -> str:
    return "sha256:" + hashlib.sha256(s.encode()).hexdigest()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class NimbleMarketData(MarketDataProvider):
    name = "nimble"
    mode = "LIVE"

    def __init__(self, settings: Any):
        self.key = (getattr(settings, "nimble_api_key", "") or "").strip()
        self.base = ((getattr(settings, "nimble_base_url", "") or BASE).rstrip("/"))
        self.timeout = min(float(getattr(settings, "nimble_timeout_s", 45.0) or 45.0), 60.0)
        self.auth = "key" if self.key else "keyless"
        self._lock = threading.Lock()
        self._http = httpx.Client(timeout=self.timeout)
        self._last: dict[str, Any] = {"ok": None, "detail": "not called yet", "at": None}

    # ------------------------------------------------------------------ HTTP
    def _extract(self, payload: dict, deadline: float) -> dict:
        remaining = deadline - time.monotonic()
        if remaining <= 1:
            raise MarketDataError("overall Nimble deadline exceeded")
        h = {"Content-Type": "application/json"}
        with self._lock:
            auth = self.auth
        if auth == "key":
            h["Authorization"] = f"Bearer {self.key}"
        try:
            r = self._http.post(f"{self.base}/extract", json=payload, headers=h, timeout=min(self.timeout, remaining))
        except httpx.HTTPError as e:
            raise MarketDataError(f"Nimble extract transport error: {type(e).__name__}") from None
        if r.status_code == 401 and auth == "key":
            with self._lock:
                self.auth = "keyless (configured key rejected: HTTP 401)"
            return self._extract(payload, deadline)
        if r.status_code != 200:
            raise MarketDataError(f"Nimble extract HTTP {r.status_code}: {r.text[:160]}")
        b = r.json()
        if b.get("status") != "success" or b.get("status_code") not in (200, None):
            raise MarketDataError(f"Nimble extract status={b.get('status')} upstream={b.get('status_code')}")
        return b

    # ------------------------------------------------------------------ sources
    def _sofr(self, deadline: float) -> tuple[int, str, dict]:
        try:
            b = self._extract({"url": SOFR_JSON, "driver": "auto"}, deadline)
            raw = b["data"]["html"]
            row = json.loads(raw)["refRates"][0]
            pct, eff, url = float(row["percentRate"]), row["effectiveDate"], SOFR_JSON
        except (MarketDataError, KeyError, ValueError, IndexError, TypeError):
            b = self._extract({"url": SOFR_CSV, "driver": "vx6"}, deadline)
            raw = b["data"]["html"]
            row = next(csv.DictReader(io.StringIO(raw)))
            m, d, y = row["Effective Date"].split("/")
            pct, eff, url = float(row["Rate (%)"]), f"{y}-{int(m):02d}-{int(d):02d}", SOFR_CSV
        if not 0 <= pct <= 20:
            raise MarketDataError(f"implausible SOFR value {pct}")
        return int(round(pct * 100)), eff, {"kind": "sofr", "url": url, "via": "nimble /v2/extract", "fetched_at": _now(),
                                            "content_hash": _sha(raw), "value_pct": pct, "effective_date": eff,
                                            "nimble_task_id": b.get("task_id")}

    def _holidays(self, years: set[int], deadline: float) -> tuple[list[str], dict]:
        b = self._extract({"url": K8, "driver": "vx6", "formats": ["markdown"]}, deadline)
        rows = [ln.strip() for ln in b["data"]["markdown"].splitlines() if ln.strip().startswith("|")]
        header = next((ln for ln in rows if re.search(r"\b20\d\d\b", ln)), None)
        if header is None:
            raise MarketDataError("K.8 holiday table not found")
        yrs = [int(y) for y in re.findall(r"\b(20\d\d)\b", header)]
        hol: list[tuple[str, date]] = []
        for ln in rows:
            cells = [c.strip() for c in ln.strip("|").split("|")]
            if len(cells) != len(yrs) + 1 or not cells[0] or set(cells[0]) <= {"-", " "} or "20" in cells[1][:4]:
                continue
            for y, cell in zip(yrs, cells[1:]):
                m = re.match(r"([A-Za-z]+)\s+(\d{1,2})", cell)
                if m and m.group(1) in MONTHS:
                    hol.append((cells[0], date(y, MONTHS[m.group(1)], int(m.group(2)))))
        if len(hol) < 10 * len(yrs):
            raise MarketDataError("K.8 holiday table incomplete")
        closed = set()
        for _, d in hol:
            if d.weekday() == 5:          # Saturday: Reserve Banks open the preceding Friday (no closure)
                continue
            closed.add(d + timedelta(days=1) if d.weekday() == 6 else d)  # Sunday -> closed Monday
        out = sorted(x.isoformat() for x in closed if x.year in years)
        notes = []
        for y in sorted(years):
            if y not in yrs:  # K.8 publishes a 5-year window; fill gaps from the published rules, say so
                out += fed_holidays_by_rule(y)
                notes.append(f"{y} not in K.8 table — rule-computed")
            else:
                diff = set(fed_holidays_by_rule(y)) ^ {h for h in out if h.startswith(str(y))}
                if diff:
                    notes.append(f"{y} differs from rule calendar: {sorted(diff)}")
        canonical = json.dumps(sorted((n, d.isoformat()) for n, d in hol))  # raw markdown hash is unstable
        return sorted(set(out)), {"kind": "fed_holidays", "url": K8, "via": "nimble /v2/extract", "fetched_at": _now(),
                                  "content_hash": _sha(canonical), "nimble_task_id": b.get("task_id"),
                                  "notes": notes or ["matches rule-computed Federal Reserve calendar"]}

    # ------------------------------------------------------------------ contract
    def fetch(self, as_of: str) -> dict[str, Any]:
        y = int(as_of[:4])
        t0 = time.perf_counter()
        deadline = time.monotonic() + OVERALL_DEADLINE_S
        try:
            bps, eff, s1 = self._sofr(deadline)
            hol, s2 = self._holidays({y, y + 1}, deadline)
        except Exception as e:
            self._last = {"ok": False, "detail": f"{type(e).__name__}: {str(e)[:160]}", "at": _now()}
            raise
        with self._lock:
            auth = self.auth
        detail = f"Nimble /v2/extract ({auth}) · NY Fed SOFR + Fed K.8 · {time.perf_counter() - t0:.1f}s"
        self._last = {"ok": True, "detail": detail, "at": _now()}
        return {"sofr_bps": bps, "sofr_effective_date": eff, "fed_holidays": hol, "sources": [s1, s2],
                "provider": self.name, "mode": "LIVE", "auth": auth, "detail": detail}

    def health_check(self) -> dict:
        with self._lock:
            auth = self.auth
        last = self._last
        if last["ok"] is False:
            mode = "ERROR"
        else:
            mode = "LIVE"
        return {"name": self.name, "mode": mode, "target": f"{self.base} (auth: {auth})",
                "detail": (f"last fetch {'ok' if last['ok'] else ('FAILED' if last['ok'] is False else 'pending')}"
                           f" — {last['detail']}" + (f" at {last['at']}" if last.get("at") else ""))}
