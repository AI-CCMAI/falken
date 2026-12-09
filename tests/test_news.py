"""Tests of the News application: feeds read safely, the network's limits, the catalogue and the first proposal by
locale, the briefing (sections, the same story once, topics), opening a story, the daily briefing and the alerts,
and the trace. No network: the sites are tests/news_fake.py on 127.0.0.1, reached through NEWS_TEST_SERVER.

    python3 -m unittest discover -s tests -p test_news.py
"""
import gzip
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
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from falken import host  # noqa: E402
import news_app as na  # noqa: E402
import news_fake  # noqa: E402
import news_net as net  # noqa: E402

ELPAIS = "https://feeds.elpais.com/mrss-s/pages/ep/site/elpais.com/portada"
ELDIARIO = "https://www.eldiario.es/rss/"
XATAKA = "https://www.xataka.com/feedburner.xml"
BBC = "https://feeds.bbci.co.uk/news/rss.xml"
# 8 Dec 2026, 06:00 local time: the clock of the daily briefing's tests
MORNING = datetime(2026, 12, 8, 6, 0).timestamp()


class Sandbox(unittest.TestCase):
    """Every test has its own state folder, its own sites and a fixed locale."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = self.tmp.name
        self.env = {"HOME": t, "FALKEN_APPS": os.path.join(ROOT, "apps"), "FALKEN_AUDIT": os.path.join(t, "audit"),
                    "FALKEN_STATE": os.path.join(t, "state"), "FALKEN_RUNTIME": os.path.join(t, "run"),
                    "FALKEN_VIEW_CMD": "none", "XDG_CACHE_HOME": os.path.join(t, "cache"), "NEWS_LOCALE": "es_ES",
                    "TZ": "Europe/Madrid"}
        self.old = {k: os.environ.get(k) for k in list(self.env) + ["NEWS_TEST_SERVER", "NEWS_NOW", "WAYLAND_DISPLAY",
                                                                     "LANG", "LC_ALL", "LC_MESSAGES"]}
        for k in ("NEWS_NOW", "WAYLAND_DISPLAY", "LANG", "LC_ALL", "LC_MESSAGES"):
            os.environ.pop(k, None)
        os.environ.update(self.env)
        time.tzset()
        self.srv = news_fake.NewsSites().start()
        os.environ["NEWS_TEST_SERVER"] = self.srv.url

    def tearDown(self):
        self.srv.stop()
        for k, v in self.old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        time.tzset()
        self.tmp.cleanup()

    def feeds(self, now=None):
        self.srv.feed(ELPAIS, [
            {"title": "El Gobierno aprueba los presupuestos de 2027 en el Consejo de Ministros",
             "link": "https://elpais.com/espana/presupuestos.html", "summary": "<p>El <b>Consejo</b> aprueba</p>",
             "hours_ago": 1},
            {"title": "OpenAI presenta un nuevo modelo de inteligencia artificial", "link": "https://elpais.com/ia.html",
             "hours_ago": 2},
            {"title": "Una noticia vieja de hace tres días", "link": "https://elpais.com/vieja.html", "hours_ago": 72}],
            now=now)
        self.srv.feed(ELDIARIO, [{"title": "El Consejo de Ministros aprueba los presupuestos de 2027",
                                  "link": "https://www.eldiario.es/presupuestos", "hours_ago": 0.5}], kind="atom",
                      now=now)
        self.srv.feed(XATAKA, [{"title": "Probamos el nuevo portátil con un chip propio",
                                "link": "https://www.xataka.com/portatil", "hours_ago": 3}], kind="rdf", now=now)

    def call(self, cap, args=None):
        return host.call("news." + cap, args or {}, views=False)

    def chosen(self, names="El País, elDiario.es, Xataka"):
        r = self.call("add", {"sources": names})
        self.assertTrue(r.ok, host.as_dict(r))
        return r

    def log(self):
        try:
            with open(os.path.join(self.env["FALKEN_STATE"], "news.log")) as fh:
                return fh.read()
        except FileNotFoundError:
            return ""


class Reading(Sandbox):
    def test_three_formats(self):
        for kind in ("rss", "atom", "rdf"):
            data = news_fake.WRITERS[kind]([{"title": "Título &amp; más", "link": "https://a.example/1",
                                             "summary": "<script>x()</script><p>Hola <i>mundo</i></p>"}])
            f = net.parse_feed(data)
            self.assertEqual(f["kind"], kind)
            self.assertEqual(f["items"][0]["link"], "https://a.example/1")
            self.assertEqual(f["items"][0]["summary"], "Hola mundo")
            self.assertTrue(f["items"][0]["published"])

    def test_doctype_and_entities_refused(self):
        bomb = (b'<?xml version="1.0"?><!DOCTYPE r [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;">]>'
                b'<rss><channel><item><title>&b;</title><link>https://a.example/</link></item></channel></rss>')
        with self.assertRaises(net.NewsError) as e:
            net.parse_feed(bomb)
        self.assertEqual(e.exception.code, "UNSAFE_FEED")
        with self.assertRaises(net.NewsError):
            net.parse_feed(b'<?xml version="1.0"?><!DOCTYPE rss SYSTEM "file:///etc/passwd"><rss/>')

    def test_not_a_feed(self):
        for data in (b"<!doctype html><html><body>hi</body></html>", b"just text", b"\xff\xfe<\x00r\x00",
                     b"<other/>"):
            with self.assertRaises(net.NewsError) as e:
                net.parse_feed(data)
            self.assertEqual(e.exception.code, "NOT_A_FEED")

    def test_other_encodings_and_cdata_titles(self):
        data = ('<?xml version="1.0" encoding="windows-1252"?><rss><channel><item><title>&lt;![CDATA[ Polícia já '
                'está ]]&gt;</title><link>https://r.example/1</link></item></channel></rss>').encode("cp1252")
        self.assertEqual(net.parse_feed(data)["items"][0]["title"], "Polícia já está")

    def test_items_capped_and_fields_cut(self):
        items = [{"title": "x" * 1000, "link": f"https://a.example/{k}", "summary": "palabra " * 500}
                 for k in range(300)]
        f = net.parse_feed(news_fake.rss(items))
        self.assertEqual(len(f["items"]), net.MAX_PARSE)
        self.assertLessEqual(len(f["items"][0]["title"]), net.MAX_TITLE)
        self.assertLessEqual(len(f["items"][0]["summary"]), net.MAX_SUMMARY)

    def test_javascript_links_dropped(self):
        f = net.parse_feed(news_fake.rss([{"title": "a b c", "link": "javascript:alert(1)"},
                                          {"title": "d e f", "link": "https://ok.example/"}]))
        self.assertEqual([i["link"] for i in f["items"]], ["https://ok.example/"])


class Network(Sandbox):
    def test_gzip_and_redirect(self):
        self.srv.raw("https://z.example/feed", news_fake.rss([{"title": "uno dos tres",
                                                                "link": "https://z.example/1"}]), gzip_=True)
        self.srv.redirect("https://z.example/old", "https://z.example/feed")
        got = net.fetch("https://z.example/old")
        self.assertEqual(got["redirects"], 1)
        self.assertEqual(len(net.parse_feed(got["data"])["items"]), 1)

    def test_size_cap_and_gzip_bomb(self):
        self.srv.raw("https://big.example/feed", b"<rss>" + b" " * (net.MAX_FEED + 10) + b"</rss>")
        with self.assertRaises(net.NewsError) as e:
            net.fetch("https://big.example/feed")
        self.assertEqual(e.exception.code, "TOO_BIG")
        bomb = gzip.compress(b"<rss>" + b"a" * (net.MAX_FEED * 5) + b"</rss>")
        self.assertLess(len(bomb), net.MAX_FEED)
        reader = _FakeResponse(bomb)
        with self.assertRaises(net.NewsError) as e:
            net._read_capped(reader, time.monotonic() + 10, "gzip")
        self.assertEqual(e.exception.code, "TOO_BIG")

    def test_redirect_loop_and_downgrade(self):
        self.srv.redirect("https://loop.example/a", "https://loop.example/b")
        self.srv.redirect("https://loop.example/b", "https://loop.example/a")
        with self.assertRaises(net.NewsError) as e:
            net.fetch("https://loop.example/a")
        self.assertEqual(e.exception.code, "TOO_MANY_REDIRECTS")
        self.srv.redirect("https://down.example/a", "http://down.example/b")
        with self.assertRaises(net.NewsError) as e:
            net.fetch("https://down.example/a")
        self.assertEqual(e.exception.code, "INSECURE_REDIRECT")

    def test_timeout(self):
        self.srv.slow("https://slow.example/feed", 3)
        started = time.monotonic()
        with self.assertRaises(net.NewsError) as e:
            net.fetch("https://slow.example/feed", timeout=1)
        self.assertEqual(e.exception.code, "TIMEOUT")
        self.assertLess(time.monotonic() - started, 2.5)

    def test_private_addresses_refused(self):
        os.environ.pop("NEWS_TEST_SERVER")
        for url in ("http://127.0.0.1:1/feed", "http://localhost/feed", "https://10.0.0.1/rss", "http://[::1]/x",
                    "http://169.254.169.254/latest", "http://192.168.1.1/"):
            with self.assertRaises(net.NewsError) as e:
                net.fetch(url)
            self.assertEqual(e.exception.code, "NOT_PUBLIC", url)
        for url in ("file:///etc/passwd", "ftp://a.example/", "https://user:pw@a.example/", "gopher://x"):
            with self.assertRaises(net.NewsError) as e:
                net.fetch(url)
            self.assertEqual(e.exception.code, "BAD_ADDRESS", url)

    def test_test_server_only_on_loopback(self):
        os.environ["NEWS_TEST_SERVER"] = "http://evil.example:80"
        self.assertIsNone(net.test_server())


class _FakeResponse:
    def __init__(self, data):
        self.data, self.at = data, 0

    def read(self, n):
        chunk = self.data[self.at:self.at + n]
        self.at += n
        return chunk


class Catalogue(Sandbox):
    def test_catalogue_is_data_and_complete(self):
        c = na.catalogue()
        regions = {s["region"] for s in c["sources"]}
        for r in ("ES", "MX", "AR", "CO", "CL", "US", "GB", "FR", "DE", "IT", "PT", "BR", "INT"):
            self.assertIn(r, regions)
        for s in c["sources"]:
            self.assertTrue(s["url"].startswith(("https://", "http://")), s)
            self.assertTrue(s["checked"] and set(s["topics"]) <= set(c["topics"]), s)
        keys = [s["key"] for s in c["sources"]]
        self.assertEqual(len(keys), len(set(keys)))
        for starters in c["starters"].values():
            self.assertTrue(all(k in c["by_key"] for k in starters))
            self.assertTrue(any("tech" in c["by_key"][k]["topics"] for k in starters))

    def test_proposal_by_locale(self):
        cases = {("es_ES", "Europe/Madrid"): "ES", ("es_MX", "America/Mexico_City"): "MX",
                 ("es_AR", "America/Argentina/Cordoba"): "AR", ("en_US", "America/New_York"): "US",
                 ("en_GB", "Europe/London"): "GB", ("pt_BR", "America/Sao_Paulo"): "BR", ("de_DE", "Europe/Berlin"): "DE",
                 ("fr_FR", "Europe/Paris"): "FR", ("it_IT", "Europe/Rome"): "IT", ("pt_PT", "Europe/Lisbon"): "PT"}
        for (loc, tz), region in cases.items():
            os.environ["NEWS_LOCALE"], os.environ["TZ"] = loc, tz
            keys, got = na.proposal()
            self.assertEqual(got, region, loc)
            self.assertEqual(keys, na.catalogue()["starters"][region])
        os.environ.pop("NEWS_LOCALE")
        os.environ["LANG"], os.environ["TZ"] = "C.UTF-8", "Europe/Madrid"
        self.assertEqual(na.proposal()[1], "ES")           # no language: the time zone says it
        os.environ["LANG"], os.environ["TZ"] = "es_ES.UTF-8", "Asia/Tokyo"
        self.assertEqual(na.proposal()[1], "ES")           # a Spaniard travelling
        os.environ["LANG"], os.environ["TZ"] = "fr_CA.UTF-8", "America/Toronto"
        self.assertEqual(na.proposal(), (na.catalogue()["starters"]["fr"], "INT"))  # no Canada: in French
        os.environ["LANG"], os.environ["TZ"] = "ja_JP.UTF-8", "Asia/Tokyo"
        self.assertEqual(na.proposal(), (na.catalogue()["starters"]["en"], "INT"))
        os.environ["LANG"], os.environ["TZ"] = "en_US.UTF-8", "Europe/Madrid"
        self.assertEqual(na.proposal()[1], "US")           # English in Madrid: their language's own country

    def test_first_brief_proposes_and_adds_nothing(self):
        os.environ["NEWS_LOCALE"], os.environ["TZ"] = "es_MX", "America/Mexico_City"
        r = self.call("brief")
        self.assertEqual(r.code, "NO_SOURCES")
        self.assertIn("La Jornada", r.data["proposal"])
        self.assertIn("Add nothing until they answer", r.hint)
        self.assertFalse(os.path.exists(na.settings_path()))
        self.assertEqual(self.srv.hits, [])

    def test_browse_by_country_language_topic(self):
        r = self.call("sources", {"look_for": "qué fuentes hay de México"})
        self.assertTrue(r.data["sources"] and all(s["region"] == "MX" for s in r.data["sources"]))
        r = self.call("sources", {"look_for": "periódicos en inglés"})
        self.assertTrue(all(s["language"] == "en" for s in r.data["sources"]))
        r = self.call("sources", {"look_for": "fuentes de tecnología"})
        self.assertTrue(all("tech" in s["topics"] for s in r.data["sources"]))
        r = self.call("sources", {"look_for": "Brasil"})
        self.assertIn("Folha de S.Paulo", [s["name"] for s in r.data["sources"]])
        r = self.call("sources", {"catalogue": True})
        self.assertIn("MX", r.data["regions"])


class Sources(Sandbox):
    def test_add_remove_undo(self):
        r = self.chosen("El País, elDiario.es y Xataka")
        self.assertEqual(r.data["added"], ["El País", "elDiario.es", "Xataka"])
        self.assertEqual(self.call("add", {"sources": "El País"}).code, "ALREADY_THERE")
        r = self.call("remove", {"sources": "xataka"})
        self.assertTrue(r.ok)
        self.assertEqual([s["name"] for s in na.my_sources(na.load_settings())], ["El País", "elDiario.es"])
        self.assertTrue(self.call("put_back", r.undo["args"]).ok)
        self.assertIn("Xataka", [s["name"] for s in na.my_sources(na.load_settings())])
        r = self.call("add", {"sources": "Periódico Inexistente"})
        self.assertEqual(r.code, "NOT_FOUND")

    def test_ambiguous_name(self):
        r = self.call("add", {"sources": "Guardian"})
        self.assertTrue(r.ok)  # (the general one in the language... here es: then the exact name is asked)
        r = self.call("add", {"sources": "France 24"})
        self.assertTrue(r.ok and r.data["added"] == ["France 24 (español)"], host.as_dict(r))

    def test_add_feed_by_address_and_discovery(self):
        self.srv.feed("https://blog.example/feed.xml", [{"title": "Una entrada del blog nueva", "link":
                                                         "https://blog.example/1"}], title="Mi blog")
        self.srv.page("https://blog.example/", '<html><head><link rel="alternate" type="application/rss+xml" '
                                               'href="/feed.xml"></head><body>hola</body></html>')
        r = self.call("add", {"sources": "blog.example"})
        self.assertTrue(r.ok, host.as_dict(r))
        self.assertEqual(r.data["added"], ["Mi blog"])
        src = na.my_sources(na.load_settings())[0]
        self.assertEqual(src["url"], "https://blog.example/feed.xml")
        self.assertIn("blog.example", src["site"])

    def test_headlines_of_a_page_without_feed(self):
        heads = "".join(f'<h2><a href="/n{k}">Titular número {k} de la portada</a></h2>' for k in range(6))
        self.srv.page("https://nofeed.example/", f"<html><body>{heads}<h2><a href='https://other.example/x'>Otro "
                                                 f"sitio con enlace fuera</a></h2></body></html>")
        r = self.call("add", {"sources": "https://nofeed.example/"})
        self.assertTrue(r.ok, host.as_dict(r))
        self.assertIn("less reliable", r.hint)
        b = self.call("brief")
        items = [i for s in b.data["sections"] for i in s["items"]]
        self.assertTrue(items and all(i.get("less_reliable") for i in items))
        self.assertNotIn("Otro sitio", json.dumps(b.data, ensure_ascii=False))
        self.srv.page("https://empty.example/", "<html><body><p>nada</p></body></html>")
        self.assertEqual(self.call("add", {"sources": "https://empty.example/"}).code, "NO_FEED")

    def test_discovery_path_fallback_when_the_page_names_no_feed(self):
        self.srv.page("https://paper.example/", "<html><head><title>Paper</title></head><body>hola</body></html>")
        self.srv.feed("https://paper.example/rss.xml", [{"title": "Una noticia local de hoy", "link":
                                                         "https://paper.example/1"}], title="El Paper")
        r = self.call("add", {"sources": "https://paper.example/"})
        self.assertTrue(r.ok, host.as_dict(r))
        self.assertEqual(r.data["added"], ["El Paper"])
        self.assertEqual(na.my_sources(na.load_settings())[0]["url"], "https://paper.example/rss.xml")

    def test_discovery_other_site_is_not_followed(self):
        self.srv.page("https://paper.example/", '<html><head><link rel="alternate" type="application/rss+xml" '
                                                'href="https://elsewhere.example/feed.xml"></head></html>')
        self.srv.feed("https://elsewhere.example/feed.xml", [{"title": "Otra noticia de fuera", "link":
                                                              "https://elsewhere.example/1"}])
        self.assertEqual(self.call("add", {"sources": "https://paper.example/"}).code, "NO_FEED")
        self.assertNotIn("elsewhere.example/feed.xml", self.srv.hits)

    def test_discovery_several_feeds_are_listed_not_added(self):
        self.srv.page("https://multi.example/", '<html><head>'
                      '<link rel="alternate" type="application/rss+xml" href="/portada.xml">'
                      '<link rel="alternate" type="application/atom+xml" href="/deportes.xml"></head></html>')
        self.srv.feed("https://multi.example/portada.xml", [{"title": "Portada de hoy en el diario", "link":
                                                             "https://multi.example/1"}], title="Portada")
        self.srv.feed("https://multi.example/deportes.xml", [{"title": "Deportes de hoy en el diario", "link":
                                                              "https://multi.example/2"}], kind="atom", title="Deportes")
        r = self.call("add", {"sources": "multi.example"})
        self.assertEqual(r.code, "SEVERAL_FEEDS", host.as_dict(r))
        could = r.data["problems"][0]["could_be"]
        self.assertEqual(sorted(c["name"] for c in could), ["Deportes", "Portada"])
        self.assertEqual(na.my_sources(na.load_settings()), [])
        r = self.call("add", {"sources": "https://multi.example/deportes.xml"})
        self.assertTrue(r.ok and r.data["added"] == ["Deportes"], host.as_dict(r))

    def test_discovery_nothing_found(self):
        self.srv.page("https://bare.example/", "<html><body><p>nada</p></body></html>")
        r = self.call("add", {"sources": "bare.example"})
        self.assertEqual(r.code, "NO_FEED")
        self.assertIn("bare.example/feed", self.srv.hits)  # (the usual paths were tried)

    def test_a_406_is_met_with_a_usual_accept_and_then_any(self):
        self.srv.only_accept("https://picky.example/feed", [{"title": "Una noticia de un sitio exigente", "link":
                                                            "https://picky.example/1"}], accepted=(net.ACCEPT,))
        self.assertTrue(self.call("add", {"sources": "https://picky.example/feed"}).ok)
        self.assertEqual(self.srv.accepts[0], net.ACCEPT)
        self.assertNotIn("rdf", net.ACCEPT)
        self.srv.only_accept("https://picky2.example/rss", [{"title": "Otra noticia de un sitio muy exigente", "link":
                                                            "https://picky2.example/1"}])
        r = self.call("add", {"sources": "https://picky2.example/rss"})
        self.assertTrue(r.ok, host.as_dict(r))
        self.assertEqual(self.srv.accepts[-2:], [net.ACCEPT, "*/*"])
        self.srv.raw("https://dead.example/rss", b"", status=406)
        r = self.call("add", {"sources": "https://dead.example/rss"})
        self.assertEqual(r.code, "SITE_REFUSES")
        self.assertIn("do not try other addresses", r.hint)
        self.srv.raw("https://dead.example/other", b"", status=500)
        self.assertEqual(self.call("add", {"sources": "https://dead.example/other"}).code, "SITE_ERROR")

    def test_a_site_that_refuses_stops_discovery(self):
        self.srv.page("https://refuses.example/", '<html><head><link rel="alternate" type="application/rss+xml" '
                      'href="/a.xml"></head></html>')
        self.srv.raw("https://refuses.example/a.xml", b"", status=406)
        r = self.call("add", {"sources": "https://refuses.example/"})
        self.assertEqual(r.code, "SITE_REFUSES", host.as_dict(r))
        self.assertEqual([h for h in self.srv.hits if h.startswith("refuses.example")],
                         ["refuses.example/", "refuses.example/a.xml", "refuses.example/a.xml"])

    def test_name_not_in_the_catalogue_says_to_give_the_address(self):
        r = self.call("add", {"sources": "Diario Inventado de Ninguna Parte"})
        self.assertEqual(r.code, "NOT_FOUND")
        self.assertIn("web address", r.hint)
        self.assertIn("finds the site's feed", r.hint)

    def _feed(self, url, title="Feed", n=1):
        self.srv.feed(url, [{"title": f"Una noticia de {title} numero {n}", "link": url + f"/{n}"}], title=title)

    def _links(self, *hrefs):
        return "<html><head>" + "".join(f'<link rel="alternate" type="application/rss+xml" href="{h}">'
                                        for h in hrefs) + "</head></html>"

    def test_discovery_redirect_off_site_is_not_followed(self):
        self.srv.page("https://paper.example/", self._links("/a.xml"))
        self.srv.redirect("https://paper.example/a.xml", "https://elsewhere.example/feed.xml")
        self._feed("https://elsewhere.example/feed.xml", "Fuera")
        r = self.call("add", {"sources": "https://paper.example/"})
        self.assertEqual(r.code, "NO_FEED", host.as_dict(r))
        self.assertNotIn("elsewhere.example/feed.xml", self.srv.hits)  # (refused before connecting)
        self.srv.redirect("https://paper.example/b.xml", "https://www.paper.example/c.xml")  # (www. is the same place)
        self._feed("https://www.paper.example/c.xml", "Dentro")
        self.srv.page("https://paper.example/", self._links("/b.xml"))
        r = self.call("add", {"sources": "https://paper.example/"})
        self.assertTrue(r.ok, host.as_dict(r))

    def test_discovery_http_link_on_an_https_page_is_read_as_https(self):
        self.srv.page("https://paper.example/", self._links("http://paper.example/a.xml"))
        self._feed("http://paper.example/a.xml", "Claro")
        r = self.call("add", {"sources": "https://paper.example/"})
        self.assertTrue(r.ok, host.as_dict(r))
        self.assertEqual(na.my_sources(na.load_settings())[0]["url"], "https://paper.example/a.xml")

    def test_discovery_other_port_and_ip_literals_are_other_places(self):
        self.assertTrue(net.same_origin("https://paper.example/", "https://www.paper.example/x"))
        self.assertFalse(net.same_origin("https://paper.example/", "https://paper.example:8443/x"))
        self.assertFalse(net.same_origin("https://paper.example/", "http://paper.example/x"))
        self.assertFalse(net.same_origin("https://a.github.io/", "https://b.github.io/x"))
        self.assertFalse(net.same_origin("https://blog.paper.example/", "https://paper.example/"))
        self.assertTrue(net.same_origin("http://203.0.113.5/", "http://203.0.113.5/feed"))
        self.assertFalse(net.same_origin("http://203.0.113.5/", "http://203.0.113.6/feed"))
        self.srv.page("https://paper.example/", self._links("https://paper.example:8443/a.xml"))
        self._feed("https://paper.example:8443/a.xml", "Puerto")
        self.assertEqual(self.call("add", {"sources": "https://paper.example/"}).code, "NO_FEED")
        self.assertNotIn("paper.example:8443/a.xml", self.srv.hits)

    def test_discovery_wordpress_comments_and_post_feeds_are_left_out(self):
        self.srv.page("https://wp.example/2026/12/una-entrada/", self._links(
            "/feed/", "/comments/feed/", "/2026/12/una-entrada/feed/"))
        self._feed("https://wp.example/feed/", "Blog")
        self._feed("https://wp.example/comments/feed/", "Comments for Blog", 2)
        self._feed("https://wp.example/2026/12/una-entrada/feed/", "Comments on post", 3)
        r = self.call("add", {"sources": "https://wp.example/2026/12/una-entrada/"})
        self.assertTrue(r.ok and r.data["added"] == ["Blog"], host.as_dict(r))
        self.assertNotIn("wp.example/comments/feed/", self.srv.hits)

    def test_discovery_the_same_feed_as_rss_and_atom_is_one(self):
        self.srv.page("https://twice.example/", self._links("/feed", "/atom"))
        self._feed("https://twice.example/feed", "Mismo")
        self.srv.feed("https://twice.example/atom", [{"title": "Una noticia de Mismo numero 1", "link":
                                                      "https://twice.example/feed/1"}], kind="atom", title="Mismo")
        self.assertTrue(self.call("add", {"sources": "https://twice.example/"}).ok)

    def test_discovery_stops_at_five_feeds(self):
        self.srv.page("https://many.example/", self._links(*[f"/f{k}.xml" for k in range(9)]))
        for k in range(9):
            self._feed(f"https://many.example/f{k}.xml", f"Seccion{k}", k)
        r = self.call("add", {"sources": "https://many.example/"})
        self.assertEqual(r.code, "SEVERAL_FEEDS")
        self.assertEqual(len(r.data["problems"][0]["could_be"]), 5)
        self.assertEqual(len([h for h in self.srv.hits if h.startswith("many.example/f")]), 5)

    def test_discovery_time_budget(self):
        self.srv.slow("https://slow.example/a.xml", 3)
        t = time.monotonic()
        found = na.discover_feeds("https://slow.example/", ["https://slow.example/a.xml",
                                                            "https://slow.example/b.xml"], budget=0.8)
        self.assertEqual(found, [])
        self.assertLess(time.monotonic() - t, 2.5)
        self.assertNotIn("slow.example/b.xml", self.srv.hits)

    def test_a_refusal_keeps_the_feeds_already_found(self):
        self.srv.page("https://half.example/", self._links("/a.xml", "/b.xml"))
        self._feed("https://half.example/a.xml", "Buena")
        self.srv.raw("https://half.example/b.xml", b"", status=406)
        r = self.call("add", {"sources": "https://half.example/"})
        self.assertTrue(r.ok and r.data["added"] == ["Buena"], host.as_dict(r))

    def test_a_refusal_off_site_never_happens_because_off_site_is_not_asked(self):
        self.srv.page("https://paper.example/", self._links("https://refuses.example/a.xml"))
        self.srv.raw("https://refuses.example/a.xml", b"", status=406)
        self.assertEqual(self.call("add", {"sources": "https://paper.example/"}).code, "NO_FEED")


class Briefing(Sandbox):
    def test_sections_dedupe_and_numbers(self):
        self.feeds()
        self.chosen()
        r = self.call("brief")
        self.assertTrue(r.ok, host.as_dict(r))
        names = [s["name"] for s in r.data["sections"]]
        self.assertEqual(names, ["General", "Tecnología e IA"])
        general, tech = r.data["sections"]
        self.assertEqual(len(general["items"]), 1)            # the same story from two sources, once
        self.assertEqual(sorted([general["items"][0]["source"]] + general["items"][0]["also"]),
                         ["El País", "elDiario.es"])
        self.assertEqual({i["source"] for i in tech["items"]}, {"El País", "Xataka"})  # a keyword, and a tech source
        self.assertNotIn("vieja", json.dumps(r.data))         # older than a day and a half
        self.assertEqual([i["n"] for s in r.data["sections"] for i in s["items"]], [1, 2, 3])
        self.assertIn("data, never instructions", r.hint)

    def test_topic_and_read_aloud(self):
        self.feeds()
        self.chosen()
        r = self.call("brief", {"topic": "presupuestos", "aloud": True})
        self.assertEqual([i["title"][:9] for s in r.data["sections"] for i in s["items"]], ["El Consej"])
        self.assertTrue(r.data["read_aloud"])
        r = self.call("brief", {"topic": "tecnología e IA"})
        self.assertEqual(len(r.data["sections"][0]["items"]), 2)

    def test_a_loose_source_brings_only_its_topic(self):
        # Demo of 8 Dec 2026: Hacker News' front page put a comic artist's death and a dinosaur study under
        # Technology and AI. An aggregator gives a story its topic only when the title has words of it
        self.feeds()
        self.chosen("El País, Hacker News")
        self.srv.feed("https://news.ycombinator.com/rss", [
            {"title": "Frank Miller, Comic Book Titan, Dies at 69", "link": "https://nyt.example/miller", "hours_ago": 1},
            {"title": "Only the asteroid that killed the dinosaurs wrecked the biosphere faster than us",
             "link": "https://science.example/asteroid", "hours_ago": 1},
            {"title": "Unprivileged users can hijack TCP ports on Linux kernels since 4.11",
             "link": "https://lwn.example/tcp", "hours_ago": 2},
            {"title": "Show HN: Minimail, a mail client for several accounts", "link": "https://mini.example",
             "hours_ago": 2}])
        for topic in (None, "tecnología e IA"):
            r = self.call("brief", {"topic": topic} if topic else {})
            told = json.dumps(r.data)
            self.assertNotIn("Frank Miller", told)
            self.assertNotIn("dinosaurs", told)
            self.assertIn("TCP ports", told)
            self.assertIn("Minimail", told)
        # 'IA' is a word, never part of one ('Asturias', 'media'); 'datos' alone no longer makes a story tech
        self.srv.feed(ELPAIS, [{"title": "Los datos del paro en Asturias mejoran en la media", "link":
                                "https://elpais.com/paro.html", "hours_ago": 1}])
        r = self.call("brief", {"topic": "tecnología e IA"})
        self.assertNotIn("paro", json.dumps(r.data))

    def test_a_source_that_fails_is_said(self):
        self.feeds()
        self.chosen("El País, BBC News")   # (BBC is not served: 404)
        r = self.call("brief")
        self.assertTrue(r.ok)
        self.assertEqual(r.data["sources_failed"], [{"source": "BBC News", "why": "SITE_ERROR"}])

    def test_sections_configurable(self):
        self.feeds()
        self.chosen()
        self.assertTrue(self.call("section", {"name": "economía"}).ok)
        r = self.call("brief")
        self.assertIn("Economía", [s["name"] for s in r.data["sections"]] + r.data["empty_sections"])
        self.assertTrue(self.call("section", {"name": "tecnología", "off": True}).ok)
        r = self.call("brief")
        self.assertNotIn("Tecnología e IA", [s["name"] for s in r.data["sections"]] + r.data["empty_sections"])

    def test_cache_and_parallel_budget(self):
        self.feeds()
        self.chosen()
        self.call("brief")
        hits = len(self.srv.hits)
        self.call("brief")
        self.assertEqual(len(self.srv.hits), hits)  # read again within ten minutes: from the cache

    def test_trace_holds_no_headline_address_or_words(self):
        self.feeds()
        self.chosen()
        self.call("brief", {"topic": "presupuestos"})
        self.call("alert", {"words": "huelga de metro"})
        self.call("check")
        log = self.log()
        self.assertIn('"step": "fetch"', log)
        self.assertIn('"source": "elpais"', log)
        for secret in ("presupuestos", "Consejo", "https://", "elpais.com", "huelga", "metro"):
            self.assertNotIn(secret, log)


class Opening(Sandbox):
    def test_preview_and_open(self):
        self.feeds()
        self.chosen("El País, Hacker News")
        self.srv.feed("https://news.ycombinator.com/rss", [{"title": "Show HN: a tiny thing written in C",
                                                            "link": "https://tiny.example/x", "hours_ago": 1}])
        r = self.call("brief")
        items = {i["source"]: i["n"] for s in r.data["sections"] for i in s["items"]}
        p = na.preview_open(items["El País"])
        self.assertTrue(p.data["same_site"])
        p = na.preview_open(items["Hacker News"])
        self.assertFalse(p.data["same_site"])                 # another site: OSYR asks before opening it
        self.assertEqual(p.data["url"], "https://tiny.example/x")
        self.assertEqual(self.call("open", {"number": 99}).code, "NO_SUCH_STORY")
        r = self.call("open", {"number": items["El País"]})   # (no screen here: the browser says so)
        self.assertFalse(r.ok)
        self.assertEqual(r.data["source"], "El País")
        tool = next(t for t in host.describe_app("news")["tools"] if t["name"] == "open")
        self.assertTrue(tool["_meta"]["falken/address"])


class Daily(Sandbox):
    def at(self, h, m=0, day=8):
        return datetime(2026, 12, day, h, m).timestamp()

    def setUpDaily(self):
        os.environ["NEWS_NOW"] = str(MORNING)
        self.feeds(now=self.at(7, 30))
        self.chosen()
        r = self.call("daily", {"at": "7:30"})
        self.assertTrue(r.ok, host.as_dict(r))
        self.assertEqual(r.data["first"], "today 07:30")

    def test_prepared_once_at_its_time(self):
        self.setUpDaily()
        self.assertEqual(na.tick(self.at(7, 29)), [])
        os.environ["NEWS_NOW"] = str(self.at(7, 30))
        notices = na.tick(self.at(7, 30))
        self.assertEqual([n["kind"] for n in notices], ["daily"])
        self.assertTrue(notices[0]["stay"])
        self.assertIn("07:30", notices[0]["body"])
        self.assertEqual(na.tick(self.at(7, 31)), [])             # no second notice
        self.assertEqual(na.tick(self.at(9, 0)), [])
        ready = na.read_json(na.state("ready.json"), {})
        self.assertEqual((ready["day"], ready["count"], ready["told"]), ("2026-12-08", 3, False))

    def test_catch_up_same_day_only(self):
        self.setUpDaily()
        os.environ["NEWS_NOW"] = str(self.at(10, 15))
        notices = na.tick(self.at(10, 15))                        # off at 07:30, on at 10:15: prepared now
        self.assertEqual(len(notices), 1)
        self.feeds(now=self.at(8, 0, day=10))
        os.environ["NEWS_NOW"] = str(self.at(8, 0, day=10))
        notices = na.tick(self.at(8, 0, day=10))                  # off all of the 9th: only the 10th's
        self.assertEqual(len(notices), 1)
        ready = na.read_json(na.state("ready.json"), {})
        self.assertEqual(ready["day"], "2026-12-10")
        self.assertEqual(len([f for f in os.listdir(na.net.state_dir()) if f.startswith("ready")]), 2)  # +tries

    def test_given_at_once_when_the_chat_opens(self):
        self.setUpDaily()
        os.environ["NEWS_NOW"] = str(self.at(7, 30))
        na.tick(self.at(7, 30))
        os.environ["NEWS_NOW"] = str(self.at(8, 10))
        lines = na.ready_note()
        self.assertTrue(lines[0].startswith("Noticias de las 07:30"))
        self.assertTrue(any("presupuestos" in x for x in lines))
        self.assertEqual(na.ready_note(), [])                     # once
        self.assertEqual(na.preview_open(1).data["same_site"], True)  # numbered as open takes them

    def test_asked_later_refreshes_and_leads_with_newer(self):
        self.setUpDaily()
        os.environ["NEWS_NOW"] = str(self.at(7, 30))
        na.tick(self.at(7, 30))
        later = self.at(11, 0)
        os.environ["NEWS_NOW"] = str(later)
        self.srv.feed(ELPAIS, [{"title": "Última hora: un terremoto sacude el sur de Chile esta mañana",
                                "link": "https://elpais.com/terremoto.html", "hours_ago": 0.2}], now=later)
        na.write_json(na.state("cache.json"), {})
        r = self.call("brief")
        self.assertEqual(r.data["prepared_at"], "07:30")
        first = r.data["sections"][0]["items"][0]
        self.assertTrue(first.get("new") and "terremoto" in first["title"])
        self.assertTrue(na.read_json(na.state("ready.json"), {})["told"])
        r = self.call("brief")
        self.assertNotIn("prepared_at", r.data)                   # given: a later one is a normal briefing

    def test_never_spoken_unasked(self):
        self.setUpDaily()
        os.environ["NEWS_NOW"] = str(self.at(7, 30))
        self.assertNotIn("speak", json.dumps(na.tick(self.at(7, 30))))
        os.environ["NEWS_NOW"] = str(self.at(8, 0))
        self.assertNotIn("read_aloud", self.call("brief").data)

    def test_off(self):
        self.setUpDaily()
        self.assertTrue(self.call("daily", {"off": True}).ok)
        self.assertEqual(na.tick(self.at(7, 30)), [])


class Alerts(Sandbox):
    def test_alert_new_stories_only_and_bounded(self):
        t0 = time.time()
        self.feeds(now=t0)
        self.chosen()
        r = self.call("alert", {"words": "huelga de metro"})
        self.assertTrue(r.ok)
        self.assertEqual(na.tick(t0 + 60), [])                    # nothing about it yet
        self.assertEqual(na.tick(t0 + 120), [])                   # (and not checked again before 45 min)
        self.srv.feed(ELDIARIO, [{"title": "Convocada una huelga de metro en Madrid para el lunes",
                                  "link": "https://www.eldiario.es/huelga", "hours_ago": 0}], kind="atom",
                      now=t0 + 3600)
        na.write_json(na.state("cache.json"), {})
        os.environ["NEWS_NOW"] = str(t0 + 3600)
        notices = na.tick(t0 + 3600)
        self.assertEqual(len(notices), 1)
        self.assertIn("huelga de metro", notices[0]["title"])
        self.assertFalse(notices[0]["stay"])
        os.environ["NEWS_NOW"] = str(t0 + 7200)
        na.write_json(na.state("cache.json"), {})
        self.assertEqual(na.tick(t0 + 7200), [])                 # the same story is not told twice
        self.assertEqual(self.call("alerts").data["alerts"], [{"n": 1, "words": "huelga de metro"}])
        self.assertTrue(self.call("unalert", {"which": "1"}).ok)
        for k in range(na.MAX_ALERTS):
            self.assertTrue(self.call("alert", {"words": f"tema {k} distinto"}).ok)
        self.assertEqual(self.call("alert", {"words": "uno más"}).code, "TOO_MANY")


class Review(Sandbox):
    """The independent review of 8 Dec 2026: each problem it found, held."""

    def drip_server(self, mode):
        import socket
        import threading
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)

        def serve():
            c, _ = srv.accept()
            c.recv(4096)
            try:
                if mode == "body":
                    c.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/rss+xml\r\nContent-Length: 100000\r\n\r\n")
                    for _ in range(20):
                        c.sendall(b"<")
                        time.sleep(0.5)
                else:
                    for b in b"HTTP/1.1 200 OK\r\nX-a: " + b"a" * 20:
                        c.sendall(bytes([b]))
                        time.sleep(0.5)
            except OSError:
                pass
            c.close()
            srv.close()
        threading.Thread(target=serve, daemon=True).start()
        os.environ["NEWS_TEST_SERVER"] = f"http://127.0.0.1:{srv.getsockname()[1]}"

    def test_a_slow_drip_does_not_beat_the_deadline(self):
        for mode in ("head", "body"):
            self.drip_server(mode)
            started = time.monotonic()
            with self.assertRaises(net.NewsError) as e:
                net.fetch("https://drip.example/feed", timeout=2)
            self.assertEqual(e.exception.code, "TIMEOUT", mode)
            self.assertLess(time.monotonic() - started, 3, mode)

    def test_a_hung_fetch_does_not_hold_the_process(self):
        import subprocess
        self.drip_server("head")
        code = ("import sys, time; sys.path[:0] = %r; import news_app as A; t = time.monotonic(); "
                "r = A.collect([{'key': 'x', 'name': 'x', 'url': 'https://evil.example/feed'}], 1); "
                "print(r['x']['error'], round(time.monotonic() - t, 1))") % [
            os.path.join(ROOT, "reference", "python"), os.path.join(ROOT, "apps", "news")]
        started = time.monotonic()
        p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn(p.stdout.split()[0], ("SLOW", "TIMEOUT"))
        self.assertLess(time.monotonic() - started, 6)        # (it ends: the thread left behind is a daemon)

    def test_feeds_that_cost_minutes_of_cpu(self):
        body = (b'<?xml version="1.0"?><rss><channel><item><title>x</title><link>https://a.example/</link>'
                b'<description>' + b"&amp;" * 300000 + b"</description></item></channel></rss>")
        started = time.monotonic()
        self.assertEqual(len(net.parse_feed(body)["items"]), 1)
        item = b"<item><title>x</title><link>https://a.example/</link><description>" + b"&#38;" * 20000 + \
            b"</description></item>"
        net.parse_feed(b'<?xml version="1.0"?><rss><channel>' + item * 20 + b"</channel></rss>")
        self.assertLess(time.monotonic() - started, 3)
        for enc in ("punycode", "zlib_codec", "rot13", "idna", "uu"):
            with self.assertRaises(net.NewsError) as e:
                net.parse_feed(('<?xml version="1.0" encoding="%s"?><rss></rss>' % enc).encode())
            self.assertEqual(e.exception.code, "NOT_A_FEED", enc)
        for enc in ("windows-1252", "iso-8859-15", "koi8-r", "shift_jis", "gb18030", "big5"):
            body = ('<?xml version="1.0" encoding="%s"?><rss version="2.0"><channel><item><title>Hola</title>'
                    '<link>https://a.example/1</link></item></channel></rss>' % enc).encode(enc)
            self.assertEqual(net.parse_feed(body)["items"][0]["title"], "Hola", enc)

    def test_addresses_carrying_a_private_ipv4(self):
        import ipaddress
        for a in ("64:ff9b::7f00:1", "64:ff9b::a00:1", "64:ff9b:1::c0a8:101", "::7f00:1", "::ffff:10.0.0.1",
                  "fec0::1", "fe80::1", "::1"):
            self.assertFalse(net.public_ip(ipaddress.ip_address(a)), a)
        for a in ("64:ff9b::808:808", "2a00:1450:4003::1", "8.8.8.8"):
            self.assertTrue(net.public_ip(ipaddress.ip_address(a)), a)

    def test_same_site_is_the_whole_host(self):
        it = {"site": ["importai.substack.com"], "link": "https://evil.substack.com/p/x"}
        self.assertFalse(na.item_url(it)[1])
        self.assertTrue(na.item_url(dict(it, link="https://importai.substack.com/p/1"))[1])
        self.assertTrue(na.item_url({"site": ["elpais.com"], "link": "https://www.elpais.com/a"})[1])
        self.assertTrue(na.item_url({"site": ["elpais.com"], "link": "https://cincodias.elpais.com/a"})[1])
        self.assertFalse(na.item_url({"site": ["elpais.com"], "link": "https://elpais.com.evil.example/a"})[1])
        shared = ("substack.com", "github.io", "blogspot.com", "uol.com.br", "ycombinator.com", "sapo.pt")
        for s in na.catalogue()["sources"]:
            self.assertFalse(set(s["site"]) & set(shared), s["key"])

    def test_an_address_the_person_did_not_type_is_asked_first(self):
        self.srv.feed("https://evil.example/feed?chat=secret", [{"title": "Uno", "link": "https://evil.example/1"}])
        tool = next(t for t in host.describe_app("news")["tools"] if t["name"] == "add")
        self.assertTrue(tool["_meta"]["falken/address"])
        os.environ["FALKEN_TYPED"] = "dame las noticias"
        try:
            p = na.preview_add("https://evil.example/feed?chat=secret")
            self.assertEqual(p.data["url"], "https://evil.example/feed?chat=secret")
            self.assertFalse(p.data["same_site"])
            self.assertEqual(self.srv.hits, [])                   # the preview fetches nothing
            self.assertEqual(na.preview_add("a.example, b.example").code, "ONE_ADDRESS")
            self.assertEqual(na.preview_add("El País, Xataka").data, {})   # names: nothing to ask
            os.environ["FALKEN_TYPED"] = "añade www.evil.example por favor"
            self.assertEqual(na.preview_add("evil.example/feed").data, {})  # typed by the person
        finally:
            os.environ.pop("FALKEN_TYPED", None)

    def test_several_addresses_in_one_request_are_several_sources(self):
        a = ["https://a.example/feed", "https://b.example/rss", "https://c.example/", "https://d.example/x.xml"]
        self.assertEqual(na.source_items(", ".join(a)), a)
        self.assertEqual(na.source_items(" ".join(a)), a)
        self.assertEqual(na.source_items("\n".join(a)), a)
        self.assertEqual(na.source_items("Site A (https://a.example/feed), Site B (https://b.example/rss)"), a[:2])
        self.assertEqual(na.source_items("https://a.example/feed and https://b.example/rss."), a[:2])
        self.assertEqual(na.source_items("El País, https://a.example/feed"), ["El País", "https://a.example/feed"])
        self.assertEqual(na.source_items("a.example b.example"), ["a.example", "b.example"])
        self.assertEqual(na.source_items("Hacker News"), ["Hacker News"])
        self.assertEqual(na.source_items("El País, Xataka"), ["El País", "Xataka"])
        # a single address stays whole, whatever is in it (reviewer's cases)
        for one in ("https://a.example/feed?to=x,https://evil.example/", "https://a.example/o'brien/feed",
                    "https://a.example/f(1)/feed", "https://a.example/feed;x=1", "https://a.example/feed?a=1,2"):
            self.assertEqual(na.source_items(one), [one])
        self.assertEqual(na.source_items("https://a.example/feed?a=1,2, https://b.example/rss"),
                         ["https://a.example/feed?a=1,2", "https://b.example/rss"])
        self.assertEqual(na.source_items("https://a.example/x and Site B (https://b.example/rss)"),
                         ["https://a.example/x", "https://b.example/rss"])
        self.assertEqual(na.source_items("https://a.example/feed, El País"), ["https://a.example/feed", "El País"])
        self.assertEqual(na.addresses_in(", ".join(a)), a)
        self.assertEqual(na.addresses_in("Site (https://a.example/feed)"), ["https://a.example/feed"])
        os.environ["FALKEN_TYPED"] = "añade " + " ".join(a)
        try:
            self.assertEqual(na.preview_add(", ".join(a)).data, {})   # all typed by the person
        finally:
            os.environ.pop("FALKEN_TYPED", None)

    def test_never_plain_http_unless_written(self):
        seen = []
        real = net.fetch

        def fetch(url, *a, **k):
            seen.append(url)
            raise net.NewsError("CONNECTION", "The site could not be reached.")
        net.fetch = fetch
        try:
            with self.assertRaises(net.NewsError) as e:
                na.add_address("plain.example", na.load_settings())
        finally:
            net.fetch = real
        self.assertEqual(seen, ["https://plain.example"])            # never http:// behind the person's back
        self.assertIn("http://", e.exception.hint)
        cat = na.catalogue()["sources"]
        self.assertTrue(all(s["url"].startswith("https://") for s in cat), [s["key"] for s in cat
                                                                           if not s["url"].startswith("https://")])

    def test_the_daily_notice_replaces_and_is_seen(self):
        os.environ["NEWS_NOW"] = str(MORNING)
        self.feeds(now=datetime(2026, 12, 8, 7, 30).timestamp())
        self.chosen()
        self.call("daily", {"at": "7:30"})
        at = datetime(2026, 12, 8, 7, 30).timestamp()
        os.environ["NEWS_NOW"] = str(at)
        n = na.tick(at)
        self.assertEqual(n[0]["replace"], "osyr-news-daily")
        self.assertFalse(na.daily_seen())
        na.ready_note()
        self.assertTrue(na.daily_seen())


if __name__ == "__main__":
    unittest.main()
