"""Tests of Weather (Open-Meteo) and Maps (Nominatim, OSRM): the home place by name, units by locale, the 30-minute
cache, the rain verdict, the morning line in the news briefing, the one-request-a-second rule, the routes, what is
sent and what the trace keeps. No network: the services are tests/news_fake.py on 127.0.0.1 (NEWS_TEST_SERVER).

    python3 -m unittest discover -s tests -p test_weather_maps.py
"""
import json
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "reference", "python"))
sys.path.insert(0, os.path.join(ROOT, "apps", "news"))
sys.path.insert(0, os.path.join(ROOT, "apps", "weather"))
sys.path.insert(0, os.path.join(ROOT, "apps", "maps"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from falken import host  # noqa: E402
import maps_app  # noqa: E402
import news_fake  # noqa: E402
import weather_core  # noqa: E402
import weather_net as wn  # noqa: E402

GEO = "geocoding-api.open-meteo.com/v1/search"
FCST = "api.open-meteo.com/v1/forecast"
NOMI = "nominatim.openstreetmap.org/search"
MORNING = datetime(2026, 12, 8, 6, 0).timestamp()


def geo(*places):
    return json.dumps({"results": [dict(name=n, admin1=a, country=c, country_code=cc, latitude=lat, longitude=lon,
                                        timezone="Europe/Madrid") for n, a, c, cc, lat, lon in places]}).encode()


MADRID = ("Madrid", "Comunidad de Madrid", "España", "ES", 40.4165, -3.70256)
MADRID_CO = ("Madrid", "Cundinamarca", "Colombia", "CO", 4.7322, -74.2640)


def forecast(rain_chance=(0, 80, 40), amounts=(0.0, 6.2, 1.5), codes=(1, 63, 3), temp=7.4):
    days = ["2026-12-08", "2026-12-09", "2026-12-10"]
    return json.dumps({"current": {"time": "2026-12-08T07:00", "temperature_2m": temp, "apparent_temperature": 5.1,
                                   "precipitation": 0.0, "weather_code": 1, "wind_speed_10m": 11.0},
                       "daily": {"time": days, "weather_code": list(codes), "temperature_2m_max": [12.0, 10.5, 11.0],
                                 "temperature_2m_min": [2.0, 5.5, 4.0], "precipitation_sum": list(amounts),
                                 "precipitation_probability_max": list(rain_chance)}}).encode()


class Sandbox(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = self.tmp.name
        self.env = {"HOME": t, "FALKEN_APPS": os.path.join(ROOT, "apps"), "FALKEN_AUDIT": os.path.join(t, "audit"),
                    "FALKEN_STATE": os.path.join(t, "state"), "FALKEN_RUNTIME": os.path.join(t, "run"),
                    "FALKEN_VIEW_CMD": "none", "XDG_CACHE_HOME": os.path.join(t, "cache"), "NEWS_LOCALE": "es_ES",
                    "TZ": "Europe/Madrid"}
        keys = list(self.env) + ["NEWS_TEST_SERVER", "NEWS_NOW", "NEWS_LOCALE", "MAPS_TEST_GAP", "LANG", "LC_ALL", "LC_MESSAGES"]
        self.old = {k: os.environ.get(k) for k in keys}
        for k in ("NEWS_NOW", "LANG", "LC_ALL", "LC_MESSAGES"):
            os.environ.pop(k, None)
        os.environ.update(self.env)
        os.environ["NEWS_NOW"] = str(MORNING)
        time.tzset()
        self.srv = news_fake.NewsSites().start()
        os.environ["NEWS_TEST_SERVER"] = self.srv.url
        os.environ["MAPS_TEST_GAP"] = "0"     # (the apps run as processes of their own: the environment is what reaches them)

    def tearDown(self):
        os.environ.pop("MAPS_TEST_GAP", None)
        self.srv.stop()
        for k, v in self.old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        time.tzset()
        self.tmp.cleanup()

    def json(self, route, body, status=200):
        self.srv.raw("https://" + route, body, "application/json", status=status)

    def call(self, app, cap, args=None):
        return host.call(f"{app}." + cap, args or {}, views=False)

    def log(self, name):
        try:
            with open(os.path.join(self.env["FALKEN_STATE"], name + ".log")) as fh:
                return fh.read()
        except FileNotFoundError:
            return ""

    def hits(self, prefix):
        return [h for h in self.srv.hits if h.startswith(prefix)]


class Weather(Sandbox):
    def home(self, place="Madrid"):
        self.json(GEO, geo(MADRID, MADRID_CO))
        r = self.call("weather", "set_home", {"place": place})
        self.assertTrue(r.ok, host.as_dict(r))
        return r

    def test_no_home_and_no_guessing(self):
        r = self.call("weather", "forecast", {"when": "tomorrow"})
        self.assertEqual(r.code, "NO_HOME")
        self.assertEqual(self.srv.hits, [])        # nothing left the computer, no IP look-up

    def test_a_web_address_is_not_a_place(self):
        for place in ("127.0.0.1:41871", "http://bench.site/weather", "www.aemet.es", "tiempo.es/madrid"):
            r = self.call("weather", "now", {"place": place})
            self.assertEqual(r.code, "WEB_ADDRESS", place)
            self.assertIn("browser.open", r.hint)
        self.assertEqual(self.srv.hits, [])        # nothing was looked up

    def test_region_and_country_after_the_name_pick_the_place(self):
        salt = ("Salt", "Cataluña", "España", "ES", 41.9753, 2.7924)
        salta = ("Salta", "Salta", "Argentina", "AR", -24.7829, -65.4232)
        salt_x = ("Salt", "Cataluña", "España", "ES", 41.0, 2.0)
        for place in ("Salt, Girona, España", "Salt, Cataluña", "Salt, ES", "Salt, España"):
            self.json(GEO, geo(salta, salt))
            r = self.call("weather", "set_home", {"place": place})
            self.assertTrue(r.ok, host.as_dict(r))
            self.assertEqual(r.data["home"], "Salt, Cataluña, España", place)
            self.assertFalse(r.data.get("others"), (place, r.data))
        # "Girona" is the province (admin2) of a result: it picks between two Salts of Spain
        self.json(GEO, json.dumps({"results": [
            dict(name="Salt", admin1="Cataluña", admin2="Lleida", country="España", country_code="ES",
                 latitude=41.0, longitude=1.0, timezone="Europe/Madrid"),
            dict(name="Salt", admin1="Cataluña", admin2="Girona", country="España", country_code="ES",
                 latitude=41.9753, longitude=2.7924, timezone="Europe/Madrid")]}).encode())
        found = weather_core.geocode("Salt, Girona, España", "es")
        self.assertEqual([p["lat"] for p in found], [41.9753])
        # a hint nothing matches changes nothing; no hint, no change (Madrid and Madrid in Colombia both stay)
        self.json(GEO, geo(salta, salt_x))
        self.assertEqual(len(weather_core.geocode("Salt, Narnia", "es")), 2)
        self.json(GEO, geo(MADRID, MADRID_CO))
        self.assertEqual(len(weather_core.geocode("Madrid", "es")), 2)
        self.assertEqual([p["country_code"] for p in weather_core.geocode("Madrid, Colombia", "es")], ["CO"])

    def test_home_by_name_and_country(self):
        r = self.home()
        self.assertIn("Madrid, Comunidad de Madrid, España", r.data["home"])
        self.assertEqual(r.data["others"], ["Madrid, Cundinamarca, Colombia"])
        r = self.call("weather", "set_home", {"place": "Madrid", "country": "CO"})
        self.assertEqual(r.data["home"], "Madrid, Cundinamarca, Colombia")
        self.assertEqual(self.call("weather", "home").data["home"], "Madrid, Cundinamarca, Colombia")
        self.json(GEO, json.dumps({"results": []}).encode())
        self.assertEqual(self.call("weather", "set_home", {"place": "Qwzxv"}).code, "NOT_FOUND")
        self.assertEqual(self.call("weather", "set_home", {"off": True}).data["home"], None)
        self.assertEqual(self.call("weather", "home").data["home"], None)

    def test_will_it_rain_tomorrow(self):
        self.home()
        self.json(FCST, forecast())
        r = self.call("weather", "forecast", {"when": "tomorrow"})
        self.assertTrue(r.ok, host.as_dict(r))
        day = r.data["days"][0]
        self.assertEqual((day["date"], day["rain"], day["weekday"]), ("2026-12-09", "yes", "Wednesday"))
        self.assertEqual(r.data["units"]["temperature"], "°C")
        today = self.call("weather", "forecast", {"when": "today"}).data["days"][0]
        self.assertEqual(today["rain"], "no")
        week = self.call("weather", "forecast", {"when": "week", "place": ""}).data["days"]
        self.assertEqual([d["rain"] for d in week], ["no", "yes", "possible"])
        self.assertEqual(self.call("weather", "forecast", {"when": "2026-12-10"}).data["days"][0]["rain"], "possible")
        self.assertEqual(self.call("weather", "forecast", {"when": "2027-01-01"}).code, "OUT_OF_RANGE")
        self.assertEqual(self.call("weather", "forecast", {"when": "someday"}).code, "BAD_ARGS")

    def test_week_in_another_place_and_now(self):
        self.home()
        self.json(GEO, geo(("Valencia", "Valencian Community", "España", "ES", 39.4699, -0.3763)))
        self.json(FCST, forecast())
        r = self.call("weather", "forecast", {"when": "esta semana", "place": "Valencia"})
        self.assertTrue(r.ok)
        self.assertTrue(r.data["place"].startswith("Valencia"))
        self.assertEqual(len(r.data["days"]), 3)
        self.assertTrue(any("latitude=39.47" in h for h in self.hits(FCST)))
        r = self.call("weather", "now")                    # (the home place)
        self.assertEqual(r.data["temperature"], 7.4)
        self.assertEqual(r.data["weather"], "casi despejado")

    def test_units_follow_the_locale(self):
        self.home()
        self.json(FCST, forecast(temp=45.3))
        os.environ["NEWS_LOCALE"] = "en_US"
        r = self.call("weather", "now")
        self.assertEqual(r.data["units"], {"temperature": "°F", "wind": "mph", "rain": "in"})
        self.assertTrue(any("temperature_unit=fahrenheit" in h and "precipitation_unit=inch" in h
                            for h in self.hits(FCST)))
        os.environ["NEWS_LOCALE"] = "en_GB"
        self.assertEqual(self.call("weather", "now").data["units"]["wind"], "mph")
        os.environ["NEWS_LOCALE"] = "es_ES"
        self.assertEqual(self.call("weather", "now").data["units"], {"temperature": "°C", "wind": "km/h", "rain": "mm"})

    def test_cache_30_minutes(self):
        self.home()
        self.json(FCST, forecast())
        self.call("weather", "now")
        self.call("weather", "forecast", {"when": "tomorrow"})
        self.assertEqual(len(self.hits(FCST)), 1)
        os.environ["NEWS_NOW"] = str(MORNING + 29 * 60)
        self.call("weather", "now")
        self.assertEqual(len(self.hits(FCST)), 1)
        os.environ["NEWS_NOW"] = str(MORNING + 31 * 60)
        self.call("weather", "now")
        self.assertEqual(len(self.hits(FCST)), 2)
        self.assertIn('"cached": true', self.log("weather"))

    def test_only_rounded_coordinates_leave(self):
        self.home()
        self.json(FCST, forecast())
        self.call("weather", "now")
        q = self.hits(FCST)[0]
        self.assertIn("latitude=40.42", q)
        self.assertNotIn("Madrid", q)

    def test_service_down(self):
        self.home()
        self.json(FCST, b"{}", status=503)
        r = self.call("weather", "now")
        self.assertEqual(r.code, "SERVICE_ERROR")
        self.json(FCST, b"not json")
        self.assertEqual(self.call("weather", "now").code, "BAD_ANSWER")
        self.srv.routes.pop(FCST)  # (keys have no scheme)
        self.assertEqual(self.call("weather", "now").code, "SERVICE_ERROR")   # 404

    def test_trace_has_codes_and_timings_never_places(self):
        self.home("Madrid")
        self.json(FCST, forecast())
        self.call("weather", "forecast", {"when": "tomorrow"})
        self.call("weather", "forecast", {"when": "someday"})
        log = self.log("weather")
        self.assertIn('"step": "forecast"', log)
        self.assertIn('"s":', log)
        for word in ("Madrid", "madrid", "40.4", "3.70", "Colombia", "someday"):
            self.assertNotIn(word, log)
        for line in log.splitlines():
            json.loads(line)

    def test_trace_filters_what_is_not_a_code(self):
        wn.trace("weather", "ok", "geocode", n=2, place="Madrid", code="bad code", mode="Madrid is nice")
        entry = json.loads(self.log("weather").splitlines()[-1])
        self.assertEqual(set(entry) - {"t", "pid", "run", "event", "step", "n"}, set())


class MorningLine(Sandbox):
    def test_line_is_added_to_the_briefing_only_when_asked(self):
        self.json(GEO, geo(MADRID))
        self.json(FCST, forecast())
        self.call("weather", "set_home", {"place": "Madrid"})
        self.assertEqual(self.call("weather", "morning").code, "OK")
        self.assertEqual(weather_core.morning_line(),
                         "Tiempo en Madrid: casi despejado, 2.0°C a 12.0°C, sin lluvia.")
        os.environ["NEWS_LOCALE"] = "en_GB"
        self.assertEqual(weather_core.morning_line(), "Weather in Madrid: mostly clear, 2.0°C to 12.0°C, no rain.")
        self.call("weather", "morning", {"off": True})
        self.assertIsNone(weather_core.morning_line())

    def test_morning_needs_a_home_and_never_breaks_the_news(self):
        self.assertEqual(self.call("weather", "morning").code, "NO_HOME")
        self.json(GEO, geo(MADRID))
        self.call("weather", "set_home", {"place": "Madrid"})
        self.call("weather", "morning")
        self.json(FCST, b"x", status=500)
        self.assertIsNone(weather_core.morning_line())      # (the service is down: no line, no exception)
        self.assertIn('"event": "fail"', self.log("weather"))

    def test_news_brief_and_prepared_briefing_carry_the_line(self):
        import news_app as na
        self.json(GEO, geo(MADRID))
        self.json(FCST, forecast())
        self.call("weather", "set_home", {"place": "Madrid"})
        self.call("weather", "morning")
        self.srv.feed("https://feeds.example/es", [{"title": "El Gobierno aprueba los presupuestos", "hours_ago": 1,
                                                    "link": "https://example.es/p"}])
        r = self.call("news", "add", {"sources": "https://feeds.example/es"})
        self.assertTrue(r.ok, host.as_dict(r))
        r = self.call("news", "brief")
        self.assertIn("Tiempo en Madrid", r.data["weather"])
        s = na.load_settings()
        prepared = na.prepare(s, na.my_sources(s), MORNING)
        self.assertIn("Tiempo en Madrid", prepared["weather"])
        self.call("weather", "morning", {"off": True})
        self.assertNotIn("weather", self.call("news", "brief").data)
        self.assertIsNone(na.prepare(s, na.my_sources(s), MORNING)["weather"])


class Maps(Sandbox):
    SOL = [{"name": "Puerta del Sol", "display_name": "Puerta del Sol, Centro, Madrid, Comunidad de Madrid, España",
            "lat": "40.4168630", "lon": "-3.7038762", "type": "pedestrian", "category": "highway"}]
    ATOCHA = [{"name": "Estación de Madrid-Puerta de Atocha", "display_name": "Atocha, Madrid, España",
               "lat": "40.4065", "lon": "-3.6892", "type": "station", "category": "railway"}]

    def route_answer(self, dist=1138.0, dur=918.1):
        return json.dumps({"code": "Ok", "routes": [{"distance": dist, "duration": dur}]}).encode()

    def test_find_and_policy_headers(self):
        self.json(NOMI, json.dumps(self.SOL).encode())
        r = self.call("maps", "lookup", {"query": "Puerta del Sol, Madrid"})
        self.assertTrue(r.ok, host.as_dict(r))
        self.assertEqual(r.data["places"][0]["n"], 1)
        self.assertIn("Puerta del Sol", r.data["places"][0]["where"])
        q = self.hits(NOMI)[0]
        self.assertIn("format=jsonv2", q)
        self.assertIn("limit=5", q)

    def test_user_agent_is_osyr_1(self):
        self.json(NOMI, json.dumps(self.SOL).encode())
        self.call("maps", "lookup", {"query": "Sol"})
        self.assertEqual(self.srv.agents, ["OSYR/1"])      # (Nominatim's policy: the application's name, nothing else)

    def test_cached_for_a_day(self):
        self.json(NOMI, json.dumps(self.SOL).encode())
        self.call("maps", "lookup", {"query": "Sol"})
        self.call("maps", "lookup", {"query": "sol"})
        self.assertEqual(len(self.hits(NOMI)), 1)
        os.environ["NEWS_NOW"] = str(MORNING + 25 * 3600)
        self.call("maps", "lookup", {"query": "Sol"})
        self.assertEqual(len(self.hits(NOMI)), 2)

    def test_not_found(self):
        self.json(NOMI, b"[]")
        self.assertEqual(self.call("maps", "lookup", {"query": "asdfgh"}).code, "NOT_FOUND")

    def test_one_request_a_second(self):
        path = os.path.join(self.tmp.name, "gap")
        t = [100.0]
        slept = []

        def sleep(s):
            slept.append(s)
            t[0] += s
        self.assertEqual(wn.rate_wait(path, 1.0, lambda: t[0], sleep), 0.0)
        t[0] += 0.4
        self.assertAlmostEqual(wn.rate_wait(path, 1.0, lambda: t[0], sleep), 0.6)
        self.assertAlmostEqual(slept[0], 0.6)
        t[0] += 3
        self.assertEqual(wn.rate_wait(path, 1.0, lambda: t[0], sleep), 0.0)

    def test_two_searches_of_a_route_are_a_second_apart_for_real(self):
        os.environ.pop("MAPS_TEST_GAP")
        self.json(NOMI, json.dumps(self.SOL).encode())
        t0 = time.time()
        self.call("maps", "lookup", {"query": "Sol"})
        self.call("maps", "lookup", {"query": "Atocha"})
        self.assertGreaterEqual(time.time() - t0, 1.0)

    def test_route_by_mode_with_link(self):
        self.json(NOMI, json.dumps(self.SOL).encode())
        for mode, prof in (("walk", "foot"), ("bike", "bike"), ("car", "car")):
            self.json(f"routing.openstreetmap.de/routed-{prof}/route/v1/driving/-3.703876,40.416863;-3.703876,40.416863",
                      self.route_answer(1809.3 if mode == "car" else 1138.0, 273.6 if mode == "car" else 3900.0))
            r = self.call("maps", "route", {"origin": "Sol", "destination": "Sol", "mode": mode})
            self.assertTrue(r.ok, host.as_dict(r))
            self.assertIn(f"fossgis_osrm_{prof}", r.data["link"])
            self.assertTrue(r.data["link"].startswith("https://www.openstreetmap.org/directions?"))
        self.assertEqual((r.data["distance"], r.data["time"]), ("1.8 km", "5 min"))
        self.assertEqual(self.call("maps", "route", {"origin": "Sol", "destination": "Sol", "mode": "walk"}).data["time"],
                         "1 h 5 min")
        self.assertEqual(self.call("maps", "route", {"origin": "Sol", "destination": "Sol", "mode": "plane"}).code,
                         "BAD_ARGS")
        self.assertEqual(self.call("maps", "route", {"origin": "Sol"}).code, "BAD_ARGS")

    def test_no_route_and_miles_in_the_us(self):
        self.json(NOMI, json.dumps(self.SOL).encode())
        base = "routing.openstreetmap.de/routed-foot/route/v1/driving/-3.703876,40.416863;-3.703876,40.416863"
        self.json(base, json.dumps({"code": "NoRoute", "routes": []}).encode())
        self.assertEqual(self.call("maps", "route", {"origin": "A", "destination": "B"}).code, "NO_ROUTE")
        self.json(base, self.route_answer(16093.44, 7200))
        os.environ["NEWS_LOCALE"] = "en_US"
        r = self.call("maps", "route", {"origin": "A", "destination": "B"})
        self.assertEqual((r.data["distance"], r.data["time"]), ("10 mi", "2 h"))

    def test_home_is_sent_only_for_a_route_asked_from_home(self):
        self.json(NOMI, json.dumps(self.SOL).encode())
        self.assertEqual(self.call("maps", "route", {"from_home": True, "destination": "Sol"}).code, "NO_HOME")
        self.call("maps", "set_home", {"address": "Calle Secreta 7, Madrid"})
        self.assertEqual(self.hits(NOMI), [])               # keeping it sends nothing
        self.json("routing.openstreetmap.de/routed-foot/route/v1/driving/-3.703876,40.416863;-3.703876,40.416863",
                  self.route_answer())
        self.call("maps", "lookup", {"query": "Sol"})
        self.call("maps", "route", {"origin": "Sol", "destination": "Sol"})
        self.assertFalse(any("Secreta" in h for h in self.srv.hits))
        r = self.call("maps", "route", {"from_home": True, "destination": "Sol"})
        self.assertTrue(r.ok, host.as_dict(r))
        self.assertEqual(r.data["from"], "home")           # (the address is not in the answer either)
        self.assertTrue(any("Secreta" in h for h in self.hits(NOMI)))
        self.assertFalse(any("Secreta" in h for h in self.srv.hits if not h.startswith(NOMI)))
        self.call("maps", "set_home", {"off": True})
        self.assertEqual(self.call("maps", "route", {"to_home": True, "origin": "Sol"}).code, "NO_HOME")

    def test_show_opens_on_openstreetmap(self):
        self.json(NOMI, json.dumps(self.SOL + self.ATOCHA).encode())
        self.call("maps", "lookup", {"query": "Sol"})
        p = maps_app.preview_open(number=2)
        self.assertTrue(p.ok)
        self.assertTrue(p.data["url"].startswith("https://www.openstreetmap.org/?mlat=40.40650"))
        self.assertTrue(p.data["same_site"])
        self.assertEqual(maps_app.preview_open(number=9).code, "NO_SUCH_PLACE")
        self.assertEqual(maps_app.preview_open(route=True).code, "NO_ROUTE")
        self.assertTrue(maps_app.preview_open(query="Sol").ok)
        r = self.call("maps", "open", {"number": 1})       # (no screen here: the browser says so)
        self.assertFalse(r.ok)
        self.assertIn("openstreetmap.org", r.data["url"])
        tool = next(t for t in host.describe_app("maps")["tools"] if t["name"] == "open")
        self.assertTrue(tool["_meta"]["falken/address"])

    def test_trace_never_has_places_or_coordinates(self):
        self.json(NOMI, json.dumps(self.SOL).encode())
        self.json("routing.openstreetmap.de/routed-foot/route/v1/driving/-3.703876,40.416863;-3.703876,40.416863",
                  self.route_answer())
        self.call("maps", "lookup", {"query": "Puerta del Sol"})
        self.call("maps", "route", {"origin": "Puerta del Sol", "destination": "Atocha"})
        log = self.log("maps")
        self.assertIn('"step": "route"', log)
        self.assertIn('"mode": "walk"', log)
        for word in ("Sol", "Atocha", "40.4", "3.70", "Madrid"):
            self.assertNotIn(word, log)


class Limits(Sandbox):
    """A service that is slow or says odd things never holds up or breaks the caller."""

    def home(self):
        self.json(GEO, geo(MADRID))
        self.assertTrue(self.call("weather", "set_home", {"place": "Madrid"}).ok)

    def test_a_slow_forecast_ends_at_the_call_budget(self):
        self.home()
        self.srv.slow("https://" + FCST, 4, forecast())
        old = weather_core.BUDGET
        weather_core.BUDGET = 0.8
        try:
            t = time.monotonic()
            with self.assertRaises(wn.ServiceError) as c:
                weather_core.now_data()
            self.assertEqual(c.exception.code, "TIMEOUT")
            self.assertLess(time.monotonic() - t, 2.5)
        finally:
            weather_core.BUDGET = old

    def test_a_slow_weather_line_does_not_hold_up_the_news(self):
        import news_app as na
        self.home()
        self.call("weather", "morning")
        self.srv.slow("https://" + FCST, 5, forecast())
        self.srv.feed("https://feeds.example/es", [{"title": "El Gobierno aprueba los presupuestos", "hours_ago": 1,
                                                    "link": "https://example.es/p"}])
        self.assertTrue(self.call("news", "add", {"sources": "https://feeds.example/es"}).ok)
        old = weather_core.LINE_BUDGET
        weather_core.LINE_BUDGET = 0.7
        try:
            t = time.monotonic()
            r = na.brief()
            took = time.monotonic() - t
        finally:
            weather_core.LINE_BUDGET = old
        self.assertTrue(r.ok)
        self.assertNotIn("weather", r.data)
        self.assertLess(took, 3.0)

    def test_the_prepared_briefing_is_not_asked_again(self):
        import news_app as na
        self.home()
        self.call("weather", "morning")
        self.json(FCST, forecast())
        self.srv.feed("https://feeds.example/es", [{"title": "El Gobierno aprueba los presupuestos", "hours_ago": 1,
                                                    "link": "https://example.es/p"}])
        self.call("news", "add", {"sources": "https://feeds.example/es"})
        s = na.load_settings()
        na.write_json(na.state("ready.json"), dict(na.prepare(s, na.my_sources(s), MORNING), at=time.time(),
                                                   day=na.today()))
        before = len(self.hits(FCST))
        r = na.brief()
        self.assertIn("Tiempo en Madrid", r.data["weather"])
        self.assertEqual(len(self.hits(FCST)), before)

    def test_the_line_speaks_the_language_of_the_news_settings(self):
        self.home()
        self.call("weather", "morning")
        self.json(FCST, forecast())
        os.environ["NEWS_LOCALE"] = "es_ES"
        self.assertTrue(weather_core.morning_line("en").startswith("Weather in Madrid"))
        self.assertTrue(weather_core.morning_line("es").startswith("Tiempo en Madrid"))

    def test_a_service_that_says_odd_things(self):
        for body in (b'{"results": "x"}', b'{"results": [1, "a", null, {"name": null}]}',
                     b'{"results": [{"name": "Rota", "latitude": 36.6, "longitude": -6.3, "country_code": null, '
                     b'"admin1": null, "country": null, "timezone": null}]}'):
            self.json(GEO, body)
            r = self.call("weather", "set_home", {"place": "Rota"})
            self.assertIn(r.code, ("OK", "NOT_FOUND"), host.as_dict(r))
            self.assertNotIn("None", json.dumps(r.data))
        self.assertEqual(self.call("weather", "home").data["home"], "Rota")
        for body in (b'{"current": {}, "daily": {"time": "x"}}', b'{"current": {}, "daily": {"time": ["no"]}}',
                     b"[1]"):
            self.srv.hits.clear()
            os.environ["NEWS_NOW"] = str(float(os.environ["NEWS_NOW"]) + 3600)
            self.json(FCST, body)
            self.assertEqual(self.call("weather", "now").code, "BAD_ANSWER")
        self.json(FCST, json.dumps({"current": {"temperature_2m": None, "weather_code": [1]}, "daily": {
            "time": ["2026-12-08"], "weather_code": [None], "temperature_2m_max": [None], "temperature_2m_min": [3],
            "precipitation_sum": ["x"], "precipitation_probability_max": [None]}}).encode())
        os.environ["NEWS_NOW"] = str(float(os.environ["NEWS_NOW"]) + 7200)
        r = self.call("weather", "forecast", {"when": "today"})
        self.assertTrue(r.ok, host.as_dict(r))
        self.assertNotIn("None", r.say)
        self.assertNotIn("None", self.call("weather", "now").say)
        self.json(NOMI, json.dumps([None, 4, {"lat": "1", "lon": "2", "display_name": None, "name": None}]).encode())
        r = self.call("maps", "lookup", {"query": "Odd"})
        self.assertTrue(r.ok, host.as_dict(r))
        self.assertNotIn("None", json.dumps(r.data))
        self.json("routing.openstreetmap.de/routed-foot/route/v1/driving/2.0,1.0;2.0,1.0",
                  json.dumps({"code": "Ok", "routes": [5]}).encode())
        self.assertEqual(self.call("maps", "route", {"origin": "Odd", "destination": "Odd"}).code, "NO_ROUTE")

    def test_the_rate_wait_and_its_lock_end_at_the_deadline(self):
        path = os.path.join(self.tmp.name, "gap")
        wn.rate_wait(path, 5.0)
        t = time.monotonic()
        with self.assertRaises(wn.ServiceError):
            wn.rate_wait(path, 5.0, deadline=time.monotonic() + 0.5)
        self.assertLess(time.monotonic() - t, 1.5)

    def test_only_openstreetmap_is_opened(self):
        for url in ("http://www.openstreetmap.org/?mlat=1", "https://evil.example/?mlat=1",
                    "https://www.openstreetmap.org.evil.example/", "https://user@www.openstreetmap.org/",
                    "https://www.openstreetmap.org:8443/"):
            with self.assertRaises(wn.ServiceError):
                maps_app.only_openstreetmap(url)
        maps_app.only_openstreetmap("https://www.openstreetmap.org/directions?engine=fossgis_osrm_foot")
        wn.write_json(maps_app.state("route.json"), {"url": "https://evil.example/x"})
        self.assertEqual(maps_app.preview_open(route=True).code, "BAD_ADDRESS")


class Forecast(Sandbox):
    def test_weekday_and_weekend_names(self):
        self.json(GEO, geo(MADRID))
        self.call("weather", "set_home", {"place": "Madrid"})
        days = ["2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11", "2026-12-12", "2026-12-13", "2026-12-14"]
        self.json(FCST, json.dumps({"current": {}, "daily": {
            "time": days, "weather_code": [1] * 7, "temperature_2m_max": [10] * 7, "temperature_2m_min": [2] * 7,
            "precipitation_sum": [0] * 7, "precipitation_probability_max": [0] * 7}}).encode())
        for said, want in (("friday", ["2026-12-11"]), ("el viernes", ["2026-12-11"]), ("lunes", ["2026-12-14"]),
                           ("Tuesday", ["2026-12-08"]), ("weekend", ["2026-12-12", "2026-12-13"]),
                           ("este fin de semana", ["2026-12-12", "2026-12-13"]), ("finde", ["2026-12-12", "2026-12-13"])):
            r = self.call("weather", "forecast", {"when": said})
            self.assertTrue(r.ok, (said, host.as_dict(r)))
            self.assertEqual([d["date"] for d in r.data["days"]], want, said)

    def test_the_united_states_from_the_time_zone(self):
        self.json(GEO, geo(MADRID))
        self.call("weather", "set_home", {"place": "Madrid"})
        self.json(FCST, forecast())
        for k in ("NEWS_LOCALE", "LANG", "LC_ALL", "LC_MESSAGES"):
            os.environ.pop(k, None)
        os.environ["TZ"] = "America/New_York"
        r = self.call("weather", "now")
        self.assertEqual(r.data["units"]["temperature"], "°F")
        self.assertTrue(any("temperature_unit=fahrenheit" in h for h in self.hits(FCST)))
        os.environ["TZ"] = "Europe/Madrid"
        os.environ["NEWS_NOW"] = str(MORNING + 3600)
        self.assertEqual(self.call("weather", "now").data["units"]["temperature"], "°C")

    def test_british_distances_are_in_miles(self):
        self.assertEqual(maps_app.distance_text(1609.344, "GB"), "1.0 mi")
        self.assertEqual(maps_app.distance_text(1609.344, "ES"), "1.6 km")


if __name__ == "__main__":
    unittest.main()
