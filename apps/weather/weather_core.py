"""Weather's logic: the home place, Open-Meteo's geocoding and forecast, units by locale, the 30-minute cache and
the morning line News can add to its briefing. weather_app.py makes capabilities of it; news_app.py calls
morning_line().

Services (free, no key; Open-Meteo asks for non-commercial use and under 10,000 requests a day):
  geocoding-api.open-meteo.com/v1/search   a place's name -> coordinates (the person's words leave only here)
  api.open-meteo.com/v1/forecast           coordinates -> now and seven days
Only the coordinates (rounded to two decimals, about a kilometre) and the unit names go to the forecast service: no
name, no address. Nothing is looked up by IP address.
"""
import os
import re
import sys
import threading
import time
import unicodedata
import urllib.parse
from datetime import date, datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import weather_net as wn  # noqa: E402

LOG = "weather"
GEOCODE = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST = "https://api.open-meteo.com/v1/forecast"
FORECAST_CACHE = 30 * 60        # seconds a forecast is used again instead of fetched
GEOCODE_CACHE = 24 * 3600
MAX_CACHE = 40
BUDGET = 12.0                   # seconds one call may take in all (the host waits 30)
LINE_BUDGET = 5.0               # seconds the morning line may take inside a briefing

# WMO weather codes (Open-Meteo): (English, Spanish)
WMO = {0: ("clear sky", "cielo despejado"), 1: ("mostly clear", "casi despejado"),
       2: ("partly cloudy", "parcialmente nublado"), 3: ("overcast", "cubierto"),
       45: ("fog", "niebla"), 48: ("freezing fog", "niebla engelante"),
       51: ("light drizzle", "llovizna débil"), 53: ("drizzle", "llovizna"), 55: ("heavy drizzle", "llovizna intensa"),
       56: ("freezing drizzle", "llovizna helada"), 57: ("heavy freezing drizzle", "llovizna helada intensa"),
       61: ("light rain", "lluvia débil"), 63: ("rain", "lluvia"), 65: ("heavy rain", "lluvia fuerte"),
       66: ("freezing rain", "lluvia helada"), 67: ("heavy freezing rain", "lluvia helada fuerte"),
       71: ("light snow", "nieve débil"), 73: ("snow", "nieve"), 75: ("heavy snow", "nieve fuerte"),
       77: ("snow grains", "granizo fino"), 80: ("light showers", "chubascos débiles"),
       81: ("showers", "chubascos"), 82: ("violent showers", "chubascos violentos"),
       85: ("snow showers", "chubascos de nieve"), 86: ("heavy snow showers", "chubascos de nieve fuertes"),
       95: ("thunderstorm", "tormenta"), 96: ("thunderstorm with hail", "tormenta con granizo"),
       99: ("thunderstorm with heavy hail", "tormenta con granizo fuerte")}
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def fold(text):
    t = unicodedata.normalize("NFKD", str(text).lower())
    return "".join(c for c in t if not unicodedata.combining(c))


def words(code, lang):
    en, es = WMO.get(code, ("unknown weather", "tiempo desconocido")) if isinstance(code, int) else \
        ("unknown weather", "tiempo desconocido")
    return es if lang == "es" else en


def units(region):
    """Temperature, wind and rain units for a region: Fahrenheit, mph and inches in the United States; Celsius and
    mm everywhere else, with mph in the United Kingdom and km/h elsewhere."""
    if region == "US":
        return {"temperature": "fahrenheit", "wind": "mph", "rain": "inch", "t": "°F", "w": "mph", "r": "in"}
    return {"temperature": "celsius", "wind": "mph" if region == "GB" else "kmh", "rain": "mm", "t": "°C",
            "w": "mph" if region == "GB" else "km/h", "r": "mm"}


def settings_path():
    return os.path.join(wn.state_dir("weather"), "settings.json")


def cache_path():
    return os.path.join(wn.state_dir("weather"), "cache.json")


def load():
    s = wn.read_json(settings_path(), {})
    return {"home": s.get("home") if isinstance(s.get("home"), dict) else None, "morning": bool(s.get("morning"))}


def save(s):
    wn.write_json(settings_path(), {"home": s["home"], "morning": bool(s["morning"])})


def cached(key, ttl):
    c = wn.read_json(cache_path(), {}).get(key)
    if isinstance(c, dict) and wn.now() - c.get("at", 0) < ttl and "data" in c:
        return c["data"]
    return None


def remember(key, data):
    c = wn.read_json(cache_path(), {})
    c[key] = {"at": wn.now(), "data": data}
    if len(c) > MAX_CACHE:
        for k in sorted(c, key=lambda k: c[k].get("at", 0))[:len(c) - MAX_CACHE]:
            del c[k]
    wn.write_json(cache_path(), c)


def clean_name(place):
    t = wn.nn.one_line(place)[:100]
    if not t or not re.search(r"\w", t):
        raise wn.ServiceError("BAD_ARGS", "Say a place: a town, a city.")
    return t


def geocode(name, lang, country=None, deadline=None):
    """Places named like `name` (best first): [{name, admin1, country, country_code, lat, lon, tz}]. A comma
    ("Salt, Girona, España") is not understood by the service: the part before it is the name, and the rest
    (province, region, country) ranks the answers: only those that match the most of it are kept."""
    whole = clean_name(name)
    name = whole.split(",")[0].strip() or whole
    hints = [h for h in (fold(x).strip() for x in whole.split(",")[1:]) if h]
    code = (country or "").upper()[:2] or None
    key = f"g:{fold(name)}:{lang}:{code or '-'}" + (":" + "|".join(hints) if hints else "")
    got = cached(key, GEOCODE_CACHE)
    if got is not None:
        wn.trace(LOG, "ok", "geocode", n=len(got), cached=True)
        return got
    started = time.monotonic()
    q = urllib.parse.urlencode({"name": name, "count": 10, "language": lang if lang in ("es", "en", "fr", "de", "it",
                                                                                          "pt") else "en",
                                "format": "json"})
    try:
        data = wn.get_json(f"{GEOCODE}?{q}", deadline)
    except wn.ServiceError as e:
        wn.trace(LOG, "fail", "geocode", time.monotonic() - started, error=e, status=getattr(e, "status", 0))
        raise
    out = []
    results = data.get("results") if isinstance(data, dict) else None
    for r in results if isinstance(results, list) else []:
        try:
            if not isinstance(r, dict) or not r.get("name"):
                continue
            cc = str(r.get("country_code") or "")
            if code and cc.upper() != code:
                continue
            out.append({"name": wn.nn.cut(r["name"], 60), "admin1": wn.nn.cut(r.get("admin1") or "", 60),
                        "admin2": wn.nn.cut(r.get("admin2") or "", 60),
                        "country": wn.nn.cut(r.get("country") or "", 60), "country_code": cc,
                        "lat": round(float(r["latitude"]), 4), "lon": round(float(r["longitude"]), 4),
                        "tz": str(r.get("timezone") or "")})
        except (KeyError, TypeError, ValueError):
            continue
    if hints and out:
        out = rank_by_hints(out, hints)
    wn.trace(LOG, "ok", "geocode", time.monotonic() - started, n=len(out), cached=False, hints=len(hints))
    if out:
        remember(key, out)
    return out


def hint_score(p, hints):
    """How many of the words written after the place's name (folded) name its province, region or country
    (or its two-letter country code)."""
    places = [fold(p.get(k) or "") for k in ("admin1", "admin2", "country")]
    places = [x for x in places if x]
    cc = fold(p.get("country_code") or "")
    return sum(1 for h in hints if h in places or (len(h) == 2 and h == cc)
               or any(len(h) >= 4 and (h in x or x in h) for x in places))


def rank_by_hints(found, hints):
    """The places that match the most of the hints, in the service's order; all of them when none matches."""
    scored = [(hint_score(p, hints), p) for p in found]
    top = max(s for s, _ in scored)
    return [p for s, p in scored if s == top]


def label(p):
    parts = [p["name"]]
    for x in (p.get("admin1"), p.get("country")):
        if x and x not in parts:
            parts.append(x)
    return ", ".join(parts)


def check_forecast(data):
    """ServiceError BAD_ANSWER unless this is a forecast: dicts for now and the days, the days' dates a list of dates."""
    try:
        if not isinstance(data, dict) or not isinstance(data.get("daily"), dict) or \
                not isinstance(data.get("current"), dict):
            raise ValueError
        days = data["daily"].get("time")
        if not isinstance(days, list) or not days:
            raise ValueError
        for d in days:
            date.fromisoformat(d)
    except (ValueError, TypeError):
        raise wn.ServiceError("BAD_ANSWER", "The weather service sent something that is not a forecast.") from None


def forecast_raw(p, u, deadline=None):
    """Open-Meteo's answer for a place in these units, from the cache when it is under 30 minutes old."""
    key = f"f:{p['lat']:.2f},{p['lon']:.2f},{u['temperature']},{u['wind']},{u['rain']}"
    got = cached(key, FORECAST_CACHE)
    if got is not None:
        try:
            check_forecast(got)
            wn.trace(LOG, "ok", "forecast", n=len(got["daily"]["time"]), cached=True)
            return got
        except wn.ServiceError:
            pass
    started = time.monotonic()
    q = urllib.parse.urlencode({
        "latitude": f"{p['lat']:.2f}", "longitude": f"{p['lon']:.2f}",
        "current": "temperature_2m,apparent_temperature,precipitation,weather_code,wind_speed_10m",
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_sum,precipitation_probability_max",
        "timezone": "auto", "forecast_days": 7, "temperature_unit": u["temperature"], "wind_speed_unit": u["wind"],
        "precipitation_unit": u["rain"]}, safe=",")
    try:
        data = wn.get_json(f"{FORECAST}?{q}", deadline)
        check_forecast(data)
    except wn.ServiceError as e:
        wn.trace(LOG, "fail", "forecast", time.monotonic() - started, error=e, status=getattr(e, "status", 0))
        raise
    wn.trace(LOG, "ok", "forecast", time.monotonic() - started, n=len(data["daily"]["time"]), cached=False)
    remember(key, data)
    return data


def place_for(place, lang, deadline=None):
    """(place, note): the one named, or the home. WeatherError NO_HOME / NOT_FOUND / WEB_ADDRESS."""
    if place and re.match(r"(?i)\s*(https?://|www\.|(\d{1,3}\.){3}\d{1,3}(:\d+)?(/|\s*$)|[\w.-]+\.[a-z]{2,}/)", str(place)):
        # (a web page the person asked about is the browser's to read: 11 Dec 2026, the 4B called weather.now with
        # place "127.0.0.1:41871" for "what does http://127.0.0.1:41871/weather say", and answered "no network")
        raise wn.ServiceError("WEB_ADDRESS", "That is a web address, not a place: browser.open reads that page.")
    if place and wn.nn.one_line(place):
        found = geocode(place, lang, deadline=deadline)
        if not found:
            raise wn.ServiceError("NOT_FOUND", "No place with that name: ask for the town and, if it helps, the country.")
        return found[0]
    home = load()["home"]
    if not home:
        raise wn.ServiceError("NO_HOME", "No home place is set: ask the person which town or city is home and use "
                                         "weather.set_home, or ask them for the place to look up.")
    return home


def rain_verdict(chance, amount, u):
    """"yes", "possible" or "no" for a day, from the chance of rain and the amount (in the unit asked)."""
    mm = (amount if isinstance(amount, (int, float)) else 0) * (25.4 if u["rain"] == "inch" else 1)
    chance = chance if chance is not None else 0
    if chance >= 60 or mm >= 5:
        return "yes"
    if chance >= 30 or mm >= 1:
        return "possible"
    return "no"


def day_row(d, i, u, lang):
    day = date.fromisoformat(d["time"][i])

    def at(k):
        v = d.get(k)
        v = v[i] if isinstance(v, list) and i < len(v) else None
        return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None
    chance, amount = at("precipitation_probability_max"), at("precipitation_sum")
    return {"date": day.isoformat(), "weekday": WEEKDAYS[day.weekday()], "weather": words(at("weather_code"), lang),
            "max": at("temperature_2m_max"), "min": at("temperature_2m_min"), "rain": rain_verdict(chance, amount, u),
            "rain_chance": chance, "rain_amount": amount}


def num(v, unit=""):
    return None if v is None or isinstance(v, (dict, list, str, bool)) else f"{v}{unit}"


def day_text(r, u):
    rain = {"yes": "rain likely", "possible": "rain possible", "no": "no rain"}[r["rain"]]
    temps = " to ".join(x for x in (num(r["min"], u["t"]), num(r["max"], u["t"])) if x)
    bits = [x for x in (r["weather"], temps, rain,
                        num(r["rain_chance"], "% chance"), num(r["rain_amount"], " " + u["r"])) if x]
    return f"{r['weekday']} {r['date']}: " + ", ".join(bits)


DAYNAMES = {"monday": 0, "lunes": 0, "tuesday": 1, "martes": 1, "wednesday": 2, "miercoles": 2, "thursday": 3,
            "jueves": 3, "friday": 4, "viernes": 4, "saturday": 5, "sabado": 5, "sunday": 6, "domingo": 6}


def parse_when(when):
    """(kind, index): ("now", 0), ("day", 0 today .. 6) or ("week", 0)."""
    w = fold(wn.nn.one_line(when or "now"))
    if w in ("", "now", "ahora", "ya", "current", "ahora mismo", "right now"):
        return "now", 0
    if w in ("today", "hoy", "tonight", "esta noche", "this evening", "esta tarde"):
        return "day", 0
    if w in ("tomorrow", "manana"):
        return "day", 1
    if w in ("day after tomorrow", "pasado manana"):
        return "day", 2
    if w in ("week", "this week", "semana", "esta semana", "next days", "proximos dias", "7 days", "7 dias"):
        return "week", 0
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", w):
        return "date", w
    if w in ("weekend", "this weekend", "el fin de semana", "fin de semana", "este fin de semana", "finde",
             "este finde"):
        return "weekend", 0
    w = re.sub(r"^(this |on |next |el |este |proximo |el proximo )+", "", w)
    if w in DAYNAMES:
        return "weekday", DAYNAMES[w]
    raise wn.ServiceError("BAD_ARGS", "Say when: now, today, tomorrow, a weekday, the weekend, week, or a date as "
                                      "YYYY-MM-DD (within seven days).")


def deadline_for():
    return time.monotonic() + BUDGET


def now_data(place=None, deadline=None):
    deadline = deadline or deadline_for()
    lang, region = wn.locale()
    u = units(region)
    p = place_for(place, lang, deadline)
    raw = forecast_raw(p, u, deadline)
    c = raw["current"]
    data = {"place": label(p), "units": {"temperature": u["t"], "wind": u["w"], "rain": u["r"]},
            "temperature": c.get("temperature_2m"), "feels_like": c.get("apparent_temperature"),
            "weather": words(c.get("weather_code"), lang), "wind": c.get("wind_speed_10m"),
            "rain_now": c.get("precipitation"), "time": c.get("time")}
    bits = [x for x in (num(data["temperature"], u["t"]),
                        f"feels like {num(data['feels_like'], u['t'])}" if num(data["feels_like"]) else None,
                        data["weather"], f"wind {num(data['wind'], ' ' + u['w'])}" if num(data["wind"]) else None) if x]
    return data, f"Now in {data['place']}: " + ", ".join(bits) + "."


def forecast_data(when=None, place=None, deadline=None):
    deadline = deadline or deadline_for()
    lang, region = wn.locale()
    u = units(region)
    kind, which = parse_when(when)
    if kind == "now":
        return now_data(place, deadline)
    p = place_for(place, lang, deadline)
    raw = forecast_raw(p, u, deadline)
    d = raw["daily"]
    n = len(d["time"])
    weekday = [date.fromisoformat(x).weekday() for x in d["time"]]
    if kind == "date":
        if which not in d["time"]:
            raise wn.ServiceError("OUT_OF_RANGE", "The forecast covers today and the next six days only.")
        idx = [d["time"].index(which)]
    elif kind == "day":
        if which >= n:
            raise wn.ServiceError("OUT_OF_RANGE", "The forecast has no such day.")
        idx = [which]
    elif kind == "weekday":
        idx = [i for i in range(n) if weekday[i] == which][:1]
    elif kind == "weekend":
        idx = [i for i in range(n) if weekday[i] >= 5]
        if not idx:
            raise wn.ServiceError("OUT_OF_RANGE", "The forecast has no weekend day.")
    else:
        idx = list(range(n))
    if not idx:
        raise wn.ServiceError("OUT_OF_RANGE", "The forecast has no such day.")
    rows = [day_row(d, i, u, lang) for i in idx]
    data = {"place": label(p), "units": {"temperature": u["t"], "wind": u["w"], "rain": u["r"]}, "days": rows}
    say = f"Weather in {data['place']}:\n" + "\n".join(day_text(r, u) for r in rows)
    wn.trace(LOG, "ok", "forecast", n=len(rows), code="ANSWERED")
    return data, say


# --- The morning line of the news briefing -------------------------------------------------------------------------

def morning_line(lang=None):
    """One line for the top of the news briefing, in `lang` (the news settings' language; the system's when None), or
    None (not asked for, no home place, or the service did not answer: the briefing goes on without it). Never
    raises, and ends after LINE_BUDGET seconds, the name look-up included."""
    try:
        s = load()
        if not s["morning"] or not s["home"]:
            return None
        lang = lang or wn.locale()[0]
        u = units(wn.locale()[1])
        raw = forecast_raw(s["home"], u, time.monotonic() + LINE_BUDGET)
        r = day_row(raw["daily"], 0, u, lang)
        rain = {"es": {"yes": "lluvia probable", "possible": "puede llover", "no": "sin lluvia"},
                "en": {"yes": "rain likely", "possible": "rain possible", "no": "no rain"}}["es" if lang == "es" else "en"]
        head = "Tiempo en" if lang == "es" else "Weather in"
        temps = (f"{num(r['min'], u['t'])} {'a' if lang == 'es' else 'to'} {num(r['max'], u['t'])}"
                 if num(r["min"]) and num(r["max"]) else "")
        line = f"{head} {s['home']['name']}: " + ", ".join(x for x in (r["weather"], temps, rain[r["rain"]]) if x) + "."
        wn.trace(LOG, "ok", "line", code="ADDED")
        return line
    except Exception as e:  # (the news come anyway; the trace has the kind)
        wn.trace(LOG, "fail", "line", error=e)
        return None


def morning_line_later(lang=None):
    """Starts morning_line in a thread of its own, so that it runs while the news are fetched; returns get(): the line
    when it is ready, or None once LINE_BUDGET seconds have passed since the start (the thread is left behind)."""
    box = []
    end = time.monotonic() + LINE_BUDGET
    t = threading.Thread(target=lambda: box.append(morning_line(lang)), daemon=True)
    t.start()

    def get():
        t.join(max(0.0, end - time.monotonic()))
        return box[0] if box else None
    return get
