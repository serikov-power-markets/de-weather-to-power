"""A second portfolio: Danish wind and solar (bidding zones DK1 and DK2) from the same weather-to-power chain.

Actual generation and the day-ahead forecast of the Danish TSO from the ENTSO-E Transparency Platform (token in
ENTSOE_TOKEN or ~/.entsoe_token, never written to disk), weather forecasts from Open-Meteo at points on land and
at the offshore wind farms. Installed capacity is not read from a register: the capacity factor is taken against
the highest generation of the preceding 90 days, so growth of the fleet is followed with a delay.
"""

from __future__ import annotations

import os
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import pandas as pd
import requests

URL = "https://web-api.tp.entsoe.eu/api"
ZONES = {"DK1": "10YDK-1--------W", "DK2": "10YDK-2--------M"}
PSR = {"B16": "solar", "B18": "offshore", "B19": "onshore"}
ONSHORE = {"dk_thy": (56.95, 8.50), "dk_vendsyssel": (57.30, 10.00), "dk_west": (56.15, 8.35),
           "dk_mid": (56.30, 9.40), "dk_south": (55.20, 9.00), "dk_east_jut": (56.45, 10.40),
           "dk_funen": (55.30, 10.40), "dk_zealand": (55.55, 11.80), "dk_lolland": (54.80, 11.40)}
OFFSHORE = {"dk_horns_rev": (55.55, 7.75), "dk_anholt": (56.60, 11.20), "dk_rodsand": (54.55, 11.55),
            "dk_kriegers": (55.05, 12.90), "dk_vesterhav": (56.40, 7.95)}


def _token() -> str:
    return os.environ.get("ENTSOE_TOKEN") or (Path.home() / ".entsoe_token").read_text().strip()


def parse(xml: bytes) -> pd.DataFrame:
    """Generation documents to rows (ts_utc, tech, value, step_min); consumption series are left out."""
    root = ET.fromstring(xml)
    ns = {"n": root.tag.split("}")[0].strip("{")}
    rows = []
    for ts in root.findall("n:TimeSeries", ns):
        psr = ts.find(".//n:MktPSRType/n:psrType", ns)
        tech = PSR.get(psr.text) if psr is not None else None
        if tech is None or ts.find("n:outBiddingZone_Domain.mRID", ns) is not None:
            continue
        curve = ts.find("n:curveType", ns)
        for p in ts.findall("n:Period", ns):
            start = pd.Timestamp(p.find("n:timeInterval/n:start", ns).text)
            end = pd.Timestamp(p.find("n:timeInterval/n:end", ns).text)
            step = {"PT15M": 15, "PT30M": 30, "PT60M": 60}[p.find("n:resolution", ns).text]
            index = pd.date_range(start, end, freq=f"{step}min", inclusive="left")
            values = pd.Series(index=range(1, len(index) + 1), dtype=float)
            for pt in p.findall("n:Point", ns):
                values[int(pt.find("n:position", ns).text)] = float(pt.find("n:quantity", ns).text)
            if curve is not None and curve.text == "A03":          # omitted positions repeat the previous value
                values = values.ffill()
            rows.append(pd.DataFrame({"ts_utc": index, "tech": tech, "value": values.iloc[:len(index)].to_numpy()}))
    return pd.concat(rows, ignore_index=True) if rows else pd.DataFrame(columns=["ts_utc", "tech", "value"])


def _get(params: dict, retries: int = 6) -> bytes | None:
    for attempt in range(retries):
        try:
            r = requests.get(URL, params={**params, "securityToken": _token()}, timeout=120)
            if r.status_code == 200:
                return r.content
            if r.status_code == 400 and b"No matching data" in r.content:
                return None
        except requests.RequestException:                       # message not printed: it would contain the token
            pass
        time.sleep(min(60, 3 * 2 ** attempt))
    raise RuntimeError(f"ENTSO-E request failed for document {params.get('documentType')}")


def generation(cache: Path, start: str, end: str) -> pd.DataFrame:
    """Hourly DK1 + DK2 generation (<tech>) and TSO day-ahead forecast (<tech>_tso), MW, monthly requests cached."""
    columns = {}
    for kind, doc, process, suffix in (("actual", "A75", "A16", ""), ("forecast", "A69", "A01", "_tso")):
        zones = []
        for zone, code in ZONES.items():
            months = []
            for m in pd.date_range(start, end, freq="MS"):
                path = cache / "entsoe_dk" / f"{kind}_{zone}_{m:%Y-%m}.parquet"
                if not path.exists():
                    nxt = m + pd.offsets.MonthBegin(1)
                    xml = _get({"documentType": doc, "processType": process, "in_Domain": code,
                                "periodStart": f"{m:%Y%m%d}0000", "periodEnd": f"{nxt:%Y%m%d}0000"})
                    df = parse(xml) if xml is not None else pd.DataFrame(columns=["ts_utc", "tech", "value"])
                    path.parent.mkdir(parents=True, exist_ok=True)
                    df.to_parquet(path)
                months.append(pd.read_parquet(path))
            df = pd.concat(months, ignore_index=True)
            df["ts_utc"] = pd.to_datetime(df["ts_utc"], utc=True)
            wide = df.pivot_table(index="ts_utc", columns="tech", values="value", aggfunc="mean")
            zones.append(wide.resample("h").mean())
        total = zones[0].add(zones[1], fill_value=None)
        for tech in total:
            columns[f"{tech}{suffix}"] = total[tech]
    return pd.DataFrame(columns).sort_index()


def sites() -> pd.DataFrame:
    rows = [{"name": n, "lat": la, "lon": lo, "kind": "onshore"} for n, (la, lo) in ONSHORE.items()]
    rows += [{"name": n, "lat": la, "lon": lo, "kind": "offshore"} for n, (la, lo) in OFFSHORE.items()]
    return pd.DataFrame(rows)


def capacity_proxy(actual: pd.Series, days: int = 90) -> pd.Series:
    """The highest generation of the previous `days`, known two days ahead; at least the first window's maximum."""
    daily = actual.resample("D").max()
    proxy = daily.rolling(days, min_periods=20).max().shift(2).bfill()
    return proxy.reindex(actual.index.floor("D")).set_axis(actual.index)
