"""Official-source adapters with bounded parallel fetches and explicit source failures."""
from __future__ import annotations

import csv
import json
import os
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta, timezone
from dataclasses import replace
from io import StringIO
from math import isfinite
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from .core import DIRECT_CODES, Observation, fresh
from .quality import late_source_dates

FRED_CODES = (
    "STLFSI4", "NFCI", "ANFCI", "BAMLH0A0HYM2",
    "VIXCLS", "SOFR", "TGCR", "DGS10", "DGS30",
)
NYFED_CODES = ("SOFR", "TGCR", "BGCR")
NYFED_BASE = "https://markets.newyorkfed.org/api/rates/secured/"
OFR_URL = "https://www.financialresearch.gov/financial-stress-index/data/fsi.csv"
FRED_GRAPH = "https://fred.stlouisfed.org/graph/fredgraph.csv"
FRED_API = "https://api.stlouisfed.org/fred/series/observations"
CBOE_VIX_URL = "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv"
# Official Cboe CDN host plus its observed 307 redirect target.
CBOE_VIX_HOSTS = frozenset({"cdn.cboe.com", "cdn-api.cboe.com"})
BYTES_LIMIT = 1_000_000


def _url_has_forbidden_characters(value: str) -> bool:
    return any(
        ord(ch) < 0x20 or 0x7f <= ord(ch) <= 0x9f or ch.isspace()
        for ch in value
    )


def _validate_final_endpoint(
        final_url: str, hosts: frozenset[str], expected_path: str | None = None) -> None:
    if not isinstance(final_url, str) or _url_has_forbidden_characters(final_url):
        raise ValueError("unexpected final redirect URL control character or whitespace")
    try:
        final = urlsplit(final_url)
        host = (final.hostname or "").lower()
    except ValueError as exc:
        raise ValueError("unexpected final redirect URL parse error") from exc
    if final.scheme != "https" or host not in hosts:
        raise ValueError("unexpected final redirect URL host: " + host)
    if final.username is not None or final.password is not None or "@" in final.netloc:
        raise ValueError("unexpected final redirect URL userinfo")
    netloc = final.netloc
    if ":" in netloc:
        authority_host, _, authority_port = netloc.rpartition(":")
        if authority_port != "443" or authority_host.lower() != host:
            raise ValueError("unexpected final redirect URL port/authority: " + netloc)
    elif netloc.lower() != host:
        raise ValueError("unexpected final redirect URL host: " + host)
    try:
        port = final.port
    except ValueError as exc:
        raise ValueError("unexpected final redirect URL port: " + netloc) from exc
    if port not in (None, 443):
        raise ValueError("unexpected final redirect URL port: " + netloc)
    if expected_path is not None:
        if final.path != expected_path:
            raise ValueError("unexpected final redirect URL path: " + final.path)
        if final.query or final.fragment:
            raise ValueError("unexpected final redirect URL query or fragment")


def read_url(url: str, timeout: float = 8.0,
             allowed_hosts: frozenset[str] | None = None) -> str:
    # OFR sometimes rejects script-specific User-Agent strings; use a browser-compatible
    # UA while retaining project identification in a separate header.
    ua = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
          "(KHTML, like Gecko) Chrome/123.0.0.0 Safari/537.36") if "financialresearch.gov" in url else (
          "FCEWS/0.3 (+https://github.com/lican1213/financial-crisis-early-warning)")
    request = Request(url, headers={
        "User-Agent": ua,
        "X-Project-Source": "FCEWS financial stability research (github.com/lican1213/financial-crisis-early-warning)",
        "Accept": "application/json,text/csv;q=0.9,*/*;q=0.5",
    })
    with urlopen(request, timeout=timeout) as response:
        hosts = allowed_hosts
        if hosts is None and (urlsplit(url).hostname or "").lower() in CBOE_VIX_HOSTS:
            hosts = CBOE_VIX_HOSTS
        if hosts is not None:
            expected_path = urlsplit(CBOE_VIX_URL).path if hosts == CBOE_VIX_HOSTS else None
            _validate_final_endpoint(response.geturl(), hosts, expected_path)
        result = response.read(BYTES_LIMIT + 1)
        if len(result) > BYTES_LIMIT:
            raise ValueError("response exceeds size limit")
        return result.decode("utf-8-sig")


def latest_with_recent(series: str, rows: list[Observation]) -> Observation:
    if not rows:
        raise ValueError("no numeric observation " + series)
    rows = [row for row in rows if isfinite(row.value)]
    if not rows:
        raise ValueError("no finite observation " + series)
    latest = max(rows, key=lambda row: date.fromisoformat(row.date))
    if series not in DIRECT_CODES:
        return latest
    day = date.fromisoformat(latest.date)
    recent = tuple(sorted((row for row in rows if fresh(row, day)), key=lambda row: row.date))
    return replace(latest, recent=recent)


def parse_fred_csv(series: str, content: str, retrieved_utc: str) -> Observation:
    reader = csv.DictReader(StringIO(content))
    if not reader.fieldnames or series not in reader.fieldnames:
        raise ValueError("missing FRED column " + series)
    rows = []
    for row in reader:
        value = (row.get(series) or "").strip()
        if value in ("", ".", "NaN"):
            continue
        day = row.get("DATE") or row.get("observation_date")
        if not day:
            raise ValueError("FRED csv missing date")
        rows.append(Observation(series, day, float(value),
                                "https://fred.stlouisfed.org/series/" + series, retrieved_utc))
    return latest_with_recent(series, rows)


def parse_fred_json(series: str, content: str, retrieved_utc: str) -> Observation:
    document = json.loads(content)
    if "observations" not in document:
        raise ValueError("missing FRED API observations")
    rows = [Observation(series, row["date"], float(row["value"]),
                        "https://fred.stlouisfed.org/series/" + series, retrieved_utc)
            for row in document["observations"] if row.get("value") not in (None, "", ".")]
    return latest_with_recent(series, rows)


def parse_nyfed_json(series: str, content: str, retrieved_utc: str) -> Observation:
    document = json.loads(content)
    rates = document.get("refRates")
    if not isinstance(rates, list) or not rates:
        raise ValueError("NY Fed API missing refRates")
    rows = [Observation(series, row["effectiveDate"], float(row["percentRate"]),
                        "https://www.newyorkfed.org/markets/reference-rates/" + series.lower(),
                        retrieved_utc)
            for row in rates if row.get("effectiveDate") and row.get("percentRate") not in (None, "")]
    return latest_with_recent(series, rows)


def fetch_nyfed(series: str, timeout: float = 8.0) -> Observation:
    retrieved = datetime.now(timezone.utc).isoformat()
    url = NYFED_BASE + series.lower() + ("/last/10.json" if series in DIRECT_CODES else "/last/1.json")
    return parse_nyfed_json(series, read_url(url, timeout), retrieved)


def parse_ofr_csv(content: str, retrieved_utc: str) -> Observation:
    reader = csv.DictReader(StringIO(content))
    if not reader.fieldnames:
        raise ValueError("empty OFR CSV")
    date_key = next((k for k in reader.fieldnames if k.strip().lower() in ("date", "observation date")), None)
    value_key = next((k for k in reader.fieldnames if k.strip().lower() in ("ofr fsi", "ofr_fsi", "financial stress index")), None)
    if not date_key or not value_key:
        raise ValueError("OFR FSI schema missing date or headline index")
    valid = []
    for row in reader:
        day, raw = row.get(date_key, ""), row.get(value_key, "")
        if day and raw not in ("", ".", None):
            valid.append((day, float(raw)))
    if not valid:
        raise ValueError("OFR FSI: no numeric rows")
    day, value = max(valid)
    return Observation("OFR_FSI", day, value, OFR_URL, retrieved_utc)


def fetch_ofr(timeout: float = 8.0) -> Observation:
    return parse_ofr_csv(read_url(OFR_URL, timeout), datetime.now(timezone.utc).isoformat())


def _easter_sunday(year: int) -> date:
    """Gregorian Easter Sunday (Meeus/Jones/Butcher), used for Good Friday."""
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    day = ((h + l - 7 * m + 114) % 31) + 1
    return date(year, month, day)


def _observed_fixed(day: date) -> date:
    if day.weekday() == 5:
        return day - timedelta(days=1)
    if day.weekday() == 6:
        return day + timedelta(days=1)
    return day


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    first = date(year, month, 1)
    return first + timedelta(days=(weekday - first.weekday()) % 7 + 7 * (n - 1))


def _last_weekday(year: int, month: int, weekday: int) -> date:
    last = date(year, month, 28) + timedelta(days=4)
    last = last - timedelta(days=last.day)
    return last - timedelta(days=(last.weekday() - weekday) % 7)


def us_market_holidays(year: int) -> frozenset[date]:
    """Scheduled full-day NYSE/Nasdaq/Cboe closures for a calendar year."""
    days = {
        _nth_weekday(year, 1, 0, 3),                   # Martin Luther King Jr. Day
        _nth_weekday(year, 2, 0, 3),                   # Washington's Birthday
        _easter_sunday(year) - timedelta(days=2),      # Good Friday
        _last_weekday(year, 5, 0),                     # Memorial Day
        _nth_weekday(year, 9, 0, 1),                   # Labor Day
        _nth_weekday(year, 11, 3, 4),                  # Thanksgiving Day
    }
    new_year = date(year, 1, 1)
    # NYSE does not observe a Saturday New Year's Day on the preceding Dec 31.
    if new_year.weekday() != 5:
        days.add(_observed_fixed(new_year))
    fixed = [(7, 4), (12, 25)]
    if year >= 2022:                                   # Juneteenth first observed by NYSE in 2022
        fixed.append((6, 19))
    for month, day_number in fixed:
        days.add(_observed_fixed(date(year, month, day_number)))
    return frozenset(days)


def latest_exchange_day(now: datetime) -> date:
    """Latest completed US exchange session under the project's 19:00 ET cutoff."""
    et = now.astimezone(ZoneInfo("America/New_York"))
    day = et.date() if et.hour >= 19 else et.date() - timedelta(days=1)
    while day.weekday() >= 5 or day in us_market_holidays(day.year):
        day -= timedelta(days=1)
    return day


def parse_cboe_vix_csv(content: str, retrieved_utc: str) -> Observation:
    """Official Cboe VIX daily close: same series and observation date as FRED VIXCLS."""
    reader = csv.DictReader(StringIO(content.lstrip("\ufeff")))
    columns = {(name or "").strip().upper() for name in (reader.fieldnames or [])}
    if "DATE" not in columns or "CLOSE" not in columns:
        raise ValueError("Cboe VIX CSV requires DATE and CLOSE columns")
    from .volatility import parse_index_history
    day, value = parse_index_history(content, "VIX")[-1]
    return Observation("VIXCLS", day, value, CBOE_VIX_URL, retrieved_utc)


def fetch_cboe_vix(timeout: float = 8.0, now: datetime | None = None) -> Observation:
    """Official Cboe backup for VIXCLS only; reject a stale or date-mismatched close."""
    retrieved = datetime.now(timezone.utc).isoformat()
    raw = read_url(CBOE_VIX_URL, timeout)
    observation = parse_cboe_vix_csv(raw, retrieved)
    expected = latest_exchange_day(now or datetime.now(timezone.utc)).isoformat()
    if observation.date != expected:
        raise ValueError("Cboe VIX date mismatch: " + observation.date + " != " + expected)
    return observation


def fetch_fred(series: str, timeout: float = 8.0) -> Observation:
    retrieved = datetime.now(timezone.utc).isoformat()
    key = os.getenv("FRED_API_KEY", "").strip()
    if key:
        url = FRED_API + "?" + urlencode({
            "series_id": series, "api_key": key, "file_type": "json",
            "sort_order": "desc", "limit": 10,
        })
        return parse_fred_json(series, read_url(url, timeout), retrieved)
    url = FRED_GRAPH + "?" + urlencode({"id": series, "cosd": "2026-01-01"})
    return parse_fred_csv(series, read_url(url, timeout), retrieved)


def collect_all(timeout: float = 8.0, now: datetime | None = None) -> tuple[dict[str, Observation], dict[str, str]]:
    """Collect in parallel; NYFed observations replace FRED duplicates when available."""
    now = now or datetime.now(timezone.utc)
    results: dict[str, Observation] = {}
    errors: dict[str, str] = {}
    # Dedicated NY Fed API can operate while FRED is unreachable.
    jobs = [("FRED:" + code, fetch_fred, code) for code in FRED_CODES]
    jobs += [("NYFED:" + code, fetch_nyfed, code) for code in NYFED_CODES]
    jobs.append(("OFR:OFR_FSI", lambda code, timeout: fetch_ofr(timeout), "OFR_FSI"))
    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = {pool.submit(fn, code, timeout): name for name, fn, code in jobs}
        collected: dict[str, Observation] = {}
        for future in as_completed(futures):
            name = futures[future]
            try:
                collected[name] = future.result()
            except (OSError, UnicodeError, ValueError, KeyError, TypeError) as error:
                # Never include API-key-bearing URLs or response bodies in errors.
                errors[name] = type(error).__name__ + ": " + str(error)[:120]
    for code in FRED_CODES:
        item = collected.get("FRED:" + code)
        if item:
            results[code] = item
    if collected.get("OFR:OFR_FSI"):
        results["OFR_FSI"] = collected["OFR:OFR_FSI"]
    for code in NYFED_CODES:
        item = collected.get("NYFED:" + code)
        if item and (code not in results or item.date >= results[code].date):
            results[code] = item
    # Primary FRED VIXCLS upper bound: a US daily close dated after the latest
    # completed exchange session cannot have closed yet. Reject it and let the
    # already-bounded official Cboe fallback try; normal older publication lag
    # remains accepted while fresh.
    vix = results.get("VIXCLS")
    if vix is not None:
        try:
            vix_date = date.fromisoformat(vix.date)
        except (TypeError, ValueError):
            errors["FRED:VIXCLS"] = "StaleObservation: invalid date " + str(vix.date)[:40]
            results.pop("VIXCLS", None)
            vix = None
        else:
            latest_completed = latest_exchange_day(now)
            if vix_date > latest_completed:
                errors["FRED:VIXCLS"] = (
                    "PrematureObservation: " + vix.date +
                    " after latest completed exchange day " + latest_completed.isoformat())
                results.pop("VIXCLS", None)
                vix = None
    # FRED HTTP success with a too-old latest VIXCLS is not usable coverage:
    # force Cboe verification. Credit has no fallback and is never substituted.
    if vix is not None and (
        not fresh(vix, now.date())
        or "VIXCLS" in late_source_dates({"VIXCLS": vix}, now.date())
    ):
        errors["FRED:VIXCLS"] = "StaleObservation: " + vix.date + " too old at " + now.date().isoformat()
        results.pop("VIXCLS", None)
    if "VIXCLS" not in results:
        try:
            results["VIXCLS"] = fetch_cboe_vix(timeout, now)
        except (OSError, UnicodeError, ValueError, KeyError, TypeError) as error:
            errors["CBOE:VIX"] = type(error).__name__ + ": " + str(error)[:120]
    return results, errors


def collect_fred(codes=FRED_CODES, timeout=8):
    """Compatibility wrapper for focused collector tests."""
    rows, errors = {}, {}
    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = {pool.submit(fetch_fred, code, timeout): code for code in codes}
        for future in as_completed(futures):
            code = futures[future]
            try:
                rows[code] = future.result()
            except (OSError, UnicodeError, ValueError, TypeError) as error:
                errors[code] = type(error).__name__ + ": " + str(error)[:120]
    return rows, errors
