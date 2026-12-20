#!/usr/bin/env python3
"""Refresh data.json inside GitHub Actions: no Muse approval, no tokens.

Weather: Open-Meteo forecast + air quality (keyless).
News: Google News RSS search per category (headlines; summary left empty
      unless the feed provides a usable description).
Races: preserved from the existing data.json; only the red-banner window
      (registration opening within 3 days) is recomputed by date, and
      past races are dropped. Race list itself is curated occasionally
      by Muse, because cancellation checks need judgement.
On any fetch failure the previous section is kept, never blanked.
"""
import json, re, sys, time, urllib.parse, urllib.request
from email.utils import parsedate_to_datetime
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

KST = timezone(timedelta(hours=9))
ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data.json"

DONGS = [
    {"id": "banghwa", "name": "방화동", "district": "강서구", "lat": 37.574, "lon": 126.812},
    {"id": "huam", "name": "후암동", "district": "용산구", "lat": 37.549, "lon": 126.976},
]
# (id, label, query, hl, gl) — when:2d keeps Google News from surfacing
# weeks-old items; WWE uses the English feed because the Korean feed
# misses show news (e.g. it had nothing on the Dec 12-14 Perth shows).
NEWS_QUERIES = [
    ("economy", "경제", "한국 경제 when:2d", "ko", "KR"),
    ("society", "사회", "한국 사회 when:2d", "ko", "KR"),
    ("it", "IT", "IT 인공지능 when:2d", "ko", "KR"),
    ("appliances", "가전업계", "삼성전자 LG전자 가전 when:2d", "ko", "KR"),
    ("wwe", "WWE", "WWE Raw SmackDown when:2d", "en", "US"),
]
WMO = {0:"맑음",1:"대체로 맑음",2:"부분적 흐림",3:"흐림",45:"안개",48:"안개",
       51:"이슬비",53:"이슬비",55:"이슬비",61:"비",63:"비",65:"비",
       71:"눈",73:"눈",75:"눈",80:"소나기",81:"소나기",82:"소나기",
       85:"눈 소나기",86:"눈 소나기",95:"뇌우",96:"뇌우",99:"뇌우"}
WEEKDAYS = "월화수목금토일"

def fetch_bytes(url):
    # 2026-12-15: one transient Open-Meteo failure left yesterday's
    # weather on the dashboard all day. Retry before giving up.
    last = None
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "morning-dashboard/1.0"})
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.read()
        except Exception as e:
            last = e
            if attempt < 2:
                time.sleep(5 * (attempt + 1))
    raise last

def get_json(url):
    return json.loads(fetch_bytes(url))

def grade_pm25(v):
    return "좋음" if v <= 15 else "보통" if v <= 35 else "나쁨" if v <= 75 else "매우나쁨"

def grade_pm10(v):
    return "좋음" if v <= 30 else "보통" if v <= 80 else "나쁨" if v <= 150 else "매우나쁨"

def weather():
    dongs, week = [], None
    for d in DONGS:
        q = urllib.parse.urlencode({
            "latitude": d["lat"], "longitude": d["lon"], "timezone": "Asia/Seoul",
            "current": "temperature_2m,relative_humidity_2m,apparent_temperature,weather_code",
            "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
            "forecast_days": 8})
        f = get_json(f"https://api.open-meteo.com/v1/forecast?{q}")
        aq = get_json("https://air-quality-api.open-meteo.com/v1/air-quality?" +
                      urllib.parse.urlencode({"latitude": d["lat"], "longitude": d["lon"],
                      "current": "pm10,pm2_5", "timezone": "Asia/Seoul"}))
        cur, daily = f["current"], f["daily"]
        def day(i):
            return {"date": daily["time"][i],
                    "high": round(daily["temperature_2m_max"][i]),
                    "low": round(daily["temperature_2m_min"][i]),
                    "precipChance": daily["precipitation_probability_max"][i] or 0,
                    "summary": WMO.get(daily["weather_code"][i], "흐림")}
        pm25 = aq["current"]["pm2_5"]
        dongs.append({**{k: d[k] for k in ("id", "name", "district")},
            "condition": WMO.get(cur["weather_code"], "흐림"),
            "currentTemp": round(cur["temperature_2m"]),
            "feelsLike": round(cur["apparent_temperature"]),
            "humidity": cur["relative_humidity_2m"],
            "precipChance": day(0)["precipChance"],
            "pm10": {"grade": grade_pm10(aq["current"]["pm10"]), "value": aq["current"]["pm10"]},
            "pm25": {"grade": grade_pm25(pm25), "value": pm25},
            "today": day(0), "tomorrow": day(1)})
        if week is None:
            week = [{**day(i), "weekday": WEEKDAYS[date.fromisoformat(day(i)["date"]).weekday()]}
                    for i in range(1, 8)]
    return {"dongs": dongs, "week": week, "sourceLabel": "Open-Meteo",
            "notes": ["미세먼지는 CAMS 모델값이야."]}

def pub_date(s):
    try:
        return parsedate_to_datetime(s).astimezone(KST).strftime("%Y-%m-%d")
    except Exception:
        return ""

def translate_ko(text):
    """Best-effort EN->KO for WWE headlines (Jung asked for Korean).
    Unofficial Google Translate endpoint; on any failure keep English."""
    try:
        q = urllib.parse.urlencode({"client": "gtx", "sl": "en", "tl": "ko",
                                    "dt": "t", "q": text})
        req = urllib.request.Request(
            "https://translate.googleapis.com/translate_a/single?" + q,
            headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=20) as r:
            data = json.loads(r.read())
        out = "".join(seg[0] for seg in data[0] if seg and seg[0]).strip()
        return out or text
    except Exception:
        return text

def news():
    cats = []
    for cid, label, query, hl, gl in NEWS_QUERIES:
        url = ("https://news.google.com/rss/search?q=" +
               urllib.parse.quote(query) + f"&hl={hl}&gl={gl}&ceid={gl}:{hl}")
        root = ET.fromstring(fetch_bytes(url))
        items = []
        for it in root.iter("item"):
            title = re.sub(r"\s*-\s*[^-]+$", "", it.findtext("title", "")).strip()
            if cid == "wwe":
                title = translate_ko(title)
            src = it.find("source")
            items.append({"title": title, "summary": "",
                          "source": src.text if src is not None else "",
                          "url": it.findtext("link", ""),
                          "publishedAt": pub_date(it.findtext("pubDate", ""))})
            if len(items) >= 3:
                break
        cats.append({"id": cid, "label": label, "items": items})
    return {"categories": cats}

def main():
    data = json.loads(DATA.read_text(encoding="utf-8"))
    now = datetime.now(KST)
    today = now.date()
    for key, fn in (("weather", weather), ("news", news)):
        try:
            data[key] = fn()
            data.setdefault("updatedAtBySection", {})[key] = now.isoformat()
        except Exception as e:  # keep yesterday's section rather than blank it
            print(f"{key} refresh failed, keeping previous: {e}", file=sys.stderr)
    races = [r for r in data.get("races", {}).get("races", [])
             if r.get("date", "") >= today.isoformat()]
    data.setdefault("races", {})["races"] = races
    data["races"]["cancelled"] = [c for c in data["races"].get("cancelled", [])
                                  if c.get("date", "") >= today.isoformat()]
    soon = [r for r in races if r.get("regStart") and
            today <= date.fromisoformat(r["regStart"]) <= today + timedelta(days=3)]
    data["redBanner"] = {"show": bool(soon), "races": soon,
        "rule": "토요일 대회 중 접수 시작일이 오늘부터 3일 이내인 경우 표시"}
    data["todayKst"] = today.isoformat()
    data["updatedAt"] = now.isoformat()
    data["updatedAtKst"] = now.strftime("%Y-%m-%d %H:%M KST")
    DATA.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    print("updated", data["updatedAtKst"], "redBanner:", bool(soon))

if __name__ == "__main__":
    main()
