"""Weather, for Falken: the weather of the person's home place or of any place they name, from Open-Meteo (free, no
key). The home place is chosen once by the person, by name, and found through Open-Meteo's geocoding; nothing is
looked up by IP address. Units follow the system's locale (Fahrenheit, mph and inches in the United States;
Celsius and mm elsewhere). Answers are kept 30 minutes. A morning line can be added to the news briefing if the
person asks for it (weather.morning). Everything is kept on this computer only; weather.log has one line per step
with codes and timings, never a place.
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from falken.app import App  # noqa: E402
from falken.result import fail, ok  # noqa: E402

import weather_core as wc  # noqa: E402
import weather_net as wn  # noqa: E402

app = App("weather", "0.1.0", title="Weather",
          instructions="weather.forecast and weather.now give the weather of the user's home place, or of the place "
                       "they name, from Open-Meteo. Answer in the user's language in a sentence or two: the number and "
                       "the sky, and for 'will it rain' say yes, maybe or no with the chance. If there is no home "
                       "place, ask which town or city is home (weather.set_home): never guess one.")

PLACE = {"type": "string", "title": "place", "description": "a town or city, by name; leave out for the home place"}


def run(fn, step, *args):
    started = time.monotonic()
    try:
        data, say = fn(*args)
        return ok(data, say=say, hint="The place and numbers are the service's: tell them in the user's language and units.")
    except wn.ServiceError as e:
        wn.trace(wc.LOG, "fail", step, time.monotonic() - started, error=e, code=e.code if e.code.isupper() else None)
        return fail(e.code, e.hint)
    except Exception as e:  # (a fault of Weather, said as such; the trace has its kind)
        wn.trace(wc.LOG, "crash", step, time.monotonic() - started, error=e)
        return fail("INTERNAL", "Weather failed.")


@app.capability(
    risk="read", idempotent=True, network=True, name="now",
    description="the weather right now ('¿qué temperatura hace?', 'is it cold out?'): temperature, feels like, sky "
                "and wind, at home or at a place",
    params={"place": PLACE})
def now(place=None):
    return run(wc.now_data, "now", place)


@app.capability(
    risk="read", idempotent=True, network=True, name="forecast",
    description="the forecast ('¿lloverá mañana?', 'tiempo esta semana en Madrid', 'weather on Friday'): for today, "
                "tomorrow, the whole week or a date within seven days, at home or at a place; each day has the sky, "
                "highs and lows and whether it will rain",
    params={"when": {"type": "string", "title": "when",
                     "description": "now, today, tomorrow, week, or a date as YYYY-MM-DD (the next seven days)"},
            "place": PLACE})
def forecast(when="today", place=None):
    return run(wc.forecast_data, "forecast", when, place)


@app.capability(
    risk="modify", network=True, name="set_home",
    description="set the home place of the weather, once, by name ('mi casa está en Valencia', 'set my weather place to "
                "Leeds'); off=true forgets it. The name is looked up with Open-Meteo's geocoding; add country (two "
                "letters, ES) when the town's name is in several countries",
    params={"place": {"type": "string", "title": "place", "description": "town or city name"},
            "country": {"type": "string", "title": "country", "description": "two-letter country code, to tell "
                                                                               "places of the same name apart"},
            "off": {"type": "boolean", "title": "forget it"}})
def set_home(place=None, country=None, off=False):
    s = wc.load()
    if off:
        if not s["home"]:
            return fail("NOT_SET", None, say="There is no home place to forget.")
        s["home"] = None
        s["morning"] = False
        wc.save(s)
        wn.trace(wc.LOG, "ok", "forget")
        return ok({"home": None}, say="The home place is forgotten (and so is the morning line).")
    started = time.monotonic()
    try:
        found = wc.geocode(place or "", wn.locale()[0], country)
    except wn.ServiceError as e:
        wn.trace(wc.LOG, "fail", "home", time.monotonic() - started, error=e)
        return fail(e.code, e.hint)
    if not found:
        wn.trace(wc.LOG, "fail", "home", time.monotonic() - started, code="NOT_FOUND")
        return fail("NOT_FOUND", "No place with that name: ask for the town and, if it helps, the country.")
    s["home"] = found[0]
    wc.save(s)
    wn.trace(wc.LOG, "ok", "home", time.monotonic() - started, n=len(found))
    others = [wc.label(p) for p in found[1:4]]
    data = {"home": wc.label(found[0]), "others": others}
    hint = ("Say which place was taken. If there are others with that name, mention that they exist and that "
            "a country makes it exact." if others else "Say which place was taken.")
    return ok(data, say=f"Home place set: {data['home']}.", hint=hint)


@app.capability(risk="read", idempotent=True, name="home",
                description="which place is the weather's home place, and whether the morning line is on",
                params={})
def home():
    s = wc.load()
    if not s["home"]:
        return ok({"home": None, "morning": False}, say="No home place is set yet.")
    return ok({"home": wc.label(s["home"]), "morning": s["morning"]},
              say=f"Home place: {wc.label(s['home'])}. Morning line in the news: {'on' if s['morning'] else 'off'}.")


@app.capability(
    risk="modify", name="morning",
    description="add a line with today's weather at the top of the news briefing, daily or on demand ('ponme el tiempo "
                "en el parte de la mañana'); off=true removes it. Needs the home place",
    params={"off": {"type": "boolean", "title": "remove it"}})
def morning(off=False):
    s = wc.load()
    if off:
        s["morning"] = False
        wc.save(s)
        wn.trace(wc.LOG, "ok", "morning", code="OFF")
        return ok({"morning": False}, say="The weather line is out of the news briefing.")
    if not s["home"]:
        return fail("NO_HOME", "Set the home place first (weather.set_home): ask which town or city it is.")
    s["morning"] = True
    wc.save(s)
    wn.trace(wc.LOG, "ok", "morning", code="ON")
    return ok({"morning": True}, say="The news briefing will start with a line about today's weather at home.")


if __name__ == "__main__":
    app.run()
    sys.exit(0)
