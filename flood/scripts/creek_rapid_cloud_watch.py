#!/usr/bin/env python3
"""
24/7 Cloud Watchdog for Marin County Creek Surges & Torrential Runoff.
Runs via GitHub Actions every 15 minutes so ntfy alerts fire even if the home PC or power is down.
Zero external dependencies (uses Python stdlib only).
"""

import datetime
import json
import sys
import urllib.request

NTFY_TOPIC = "cwc-flood-sparky-94939"
USGS_URL = "https://waterservices.usgs.gov/nwis/iv/?format=json&sites=11460000&period=PT3H&parameterCd=00065,00060"
NWS_URL = "https://api.weather.gov/alerts/active?point=37.94,-122.53"
LOCATIONS = [
    ("Larkspur", 37.94, -122.53),
    ("San Rafael Lincoln Ave", 37.969343, -122.532672),
]


def fetch_json(url, headers=None, timeout=15):
    req_headers = {"User-Agent": "CWC-Marin-FloodWatch-Cloud/1.0"}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def recent_ntfy_alert_exists():
    """Check ntfy.sh for any Marin Creek alert sent in the last 90 minutes (deduplicates PC + Cloud)."""
    try:
        req = urllib.request.Request(
            f"https://ntfy.sh/{NTFY_TOPIC}/json?poll=1&since=90m",
            headers={"User-Agent": "CWC-Marin-FloodWatch-Cloud/1.0"},
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            for line in resp.read().decode("utf-8").splitlines():
                line = line.strip()
                if not line:
                    continue
                ev = json.loads(line)
                if ev.get("event") == "message" and "Marin Creek & Runoff Alert" in (ev.get("title") or ""):
                    return True
    except Exception as e:
        print(f"ntfy poll warning: {e}")
    return False


def send_ntfy(title, message, priority=5, tags="rotating_light,rain"):
    req = urllib.request.Request(
        f"https://ntfy.sh/{NTFY_TOPIC}",
        data=message.encode("utf-8"),
        method="POST",
        headers={
            "Title": title,
            "Priority": str(priority),
            "Tags": tags,
            "Click": "https://cloudwatchcomputing.com/flood/",
        },
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        print(f"[ntfy Sent] HTTP {resp.status} -> {NTFY_TOPIC}")


def main():
    dry_run = "--dry-run" in sys.argv
    reasons = []
    stage_ft = None
    cfs_val = None
    rise_ft_hr = 0.0

    # 1. USGS 11460000 (Corte Madera Creek at Ross)
    try:
        data = fetch_json(USGS_URL)
        for ts in data.get("value", {}).get("timeSeries", []):
            pcode = ts.get("variable", {}).get("variableCode", [{}])[0].get("value")
            vals = (ts.get("values") or [{}])[0].get("value", [])
            valid = [v for v in vals if v.get("value") not in (None, "-999999")]
            if not valid:
                continue
            latest = valid[-1]
            latest_val = float(latest["value"])
            if pcode == "00065":
                stage_ft = latest_val
                latest_dt = datetime.datetime.fromisoformat(latest["dateTime"])
                best_prev = None
                best_diff = 999999
                for v in valid[:-1]:
                    dt = datetime.datetime.fromisoformat(v["dateTime"])
                    mins_ago = (latest_dt - dt).total_seconds() / 60.0
                    if 30 <= mins_ago <= 120 and abs(mins_ago - 60.0) < best_diff:
                        best_diff = abs(mins_ago - 60.0)
                        best_prev = (float(v["value"]), mins_ago)
                if best_prev:
                    prev_val, mins_ago = best_prev
                    rise_ft_hr = (stage_ft - prev_val) * (60.0 / mins_ago)
            elif pcode == "00060":
                cfs_val = latest_val
    except Exception as e:
        print(f"USGS error: {e}")

    if stage_ft is not None:
        if stage_ft >= 17.0:
            reasons.append(f"Ross Creek Minor Flood Stage ({stage_ft:.2f} ft >= 17.0 ft)")
        elif stage_ft >= 15.0:
            reasons.append(f"Ross Creek Action Stage ({stage_ft:.2f} ft >= 15.0 ft)")
        elif stage_ft >= 12.0:
            reasons.append(f"Ross Creek Elevated Stage ({stage_ft:.2f} ft >= 12.0 ft)")
        elif stage_ft >= 10.0:
            reasons.append(f"Ross Creek Rising ({stage_ft:.2f} ft >= 10.0 ft)")
        if rise_ft_hr >= 1.5:
            reasons.append(f"Ross Creek Rapid Surge (+{rise_ft_hr:.2f} ft/hr)")

    # 2. Open-Meteo Rainfall (Larkspur + San Rafael / Lincoln Ave)
    rain_summary = []
    for name, lat, lon in LOCATIONS:
        try:
            url = (
                f"https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}"
                "&current=precipitation&hourly=precipitation&past_hours=6&forecast_hours=1"
                "&precipitation_unit=inch&timezone=America/Los_Angeles"
            )
            jd = fetch_json(url)
            cur_rate = float(jd.get("current", {}).get("precipitation") or 0.0)
            hourly_vals = [float(x or 0.0) for x in (jd.get("hourly", {}).get("precipitation") or [])[-6:]]
            rain_6h = sum(hourly_vals)
            rain_summary.append(f"{name}: {cur_rate:.2f} in/hr, {rain_6h:.2f} in/6h")
            if cur_rate >= 0.50:
                reasons.append(f"{name} Torrential Rain ({cur_rate:.2f} in/hr >= 0.50)")
            elif rain_6h >= 0.75:
                reasons.append(f"{name} Heavy 6h Runoff ({rain_6h:.2f} in >= 0.75)")
        except Exception as e:
            print(f"Open-Meteo error ({name}): {e}")

    # 3. NWS Flood / Flash Flood Warnings
    try:
        nd = fetch_json(NWS_URL, headers={"Accept": "application/geo+json"})
        for feat in nd.get("features", []):
            ev = (feat.get("properties") or {}).get("event", "")
            if any(k in ev.lower() for k in ("flash flood warning", "flood warning")):
                reasons.append(f"NWS {ev}")
    except Exception as e:
        print(f"NWS error: {e}")

    stage_str = f"{stage_ft:.2f} ft" if stage_ft is not None else "N/A"
    cfs_str = f"{int(round(cfs_val))} cfs" if cfs_val is not None else "N/A"
    print(f"Ross USGS 11460000: {stage_str} ({cfs_str}), Rise: {rise_ft_hr:+.2f} ft/hr")
    for rs in rain_summary:
        print(f"Rain: {rs}")

    if not reasons:
        print("OK: No upstream creek surge or torrential runoff detected.")
        return

    print("TRIGGERED:", " | ".join(reasons))
    if dry_run:
        print("[DRY RUN] Skipping ntfy send.")
        return

    if recent_ntfy_alert_exists():
        print("Cooldown: Marin Creek & Runoff Alert already sent within 90m. Skipping duplicate.")
        return

    msg = (
        f"Trigger: {' | '.join(reasons)}\n"
        f"Ross USGS 11460000: {stage_str} ({cfs_str}, {rise_ft_hr:+.2f} ft/hr)\n"
        + ("\n".join(rain_summary) if rain_summary else "")
    )
    send_ntfy("Marin Creek & Runoff Alert (24/7 Cloud)", msg, priority=5, tags="rotating_light,rain")


if __name__ == "__main__":
    main()
