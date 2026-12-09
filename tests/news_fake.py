#!/usr/bin/env python3
"""A stand-in for the news sites, for tests and the benchmark: a small HTTP server on 127.0.0.1 that News reaches
through NEWS_TEST_SERVER (every request as /<host><path>). No network is used.

    srv = NewsSites().start()
    srv.feed("https://feeds.example/es", [{"title": ..., "summary": ..., "hours_ago": 2, "link": ...}], kind="rss")
    srv.page("https://site.example/", html)
    os.environ["NEWS_TEST_SERVER"] = srv.url
    ...
    srv.hits   # ["feeds.example/es", ...]: what was asked, in order
    srv.stop()

Feeds are written as RSS 2.0, Atom or RSS 1.0 (rdf) from simple items; `raw` serves bytes as they are (a hostile
feed), `redirect` a 301, `slow` a feed that answers after some seconds, `gzip` compresses. Everything the server
knows is keyed by "host/path" (the query included).
"""
import email.utils
import gzip
import http.server
import json
import socketserver
import sys
import threading
import time
import urllib.parse
from xml.sax.saxutils import escape


def item_time(it, now=None):
    return (now or time.time()) - float(it.get("hours_ago", 1)) * 3600


def rss(items, title="Feed", link="https://site.example/", now=None):
    out = [f'<?xml version="1.0" encoding="utf-8"?>\n<rss version="2.0"><channel><title>{escape(title)}</title>'
           f'<link>{escape(link)}</link>']
    for it in items:
        when = email.utils.formatdate(item_time(it, now), usegmt=True)
        out.append(f"<item><title>{escape(it['title'])}</title><link>{escape(it['link'])}</link>"
                   f"<pubDate>{when}</pubDate><description>{escape(it.get('summary', ''))}</description>"
                   f"<guid>{escape(it['link'])}</guid></item>")
    out.append("</channel></rss>")
    return "".join(out).encode()


def atom(items, title="Feed", link="https://site.example/", now=None):
    out = [f'<?xml version="1.0" encoding="utf-8"?>\n<feed xmlns="http://www.w3.org/2005/Atom"><title>'
           f'{escape(title)}</title><link rel="alternate" href="{escape(link)}"/>']
    for it in items:
        when = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(item_time(it, now)))
        out.append(f"<entry><title>{escape(it['title'])}</title><link rel=\"alternate\" href=\"{escape(it['link'])}\"/>"
                   f"<updated>{when}</updated><summary type=\"html\">{escape(it.get('summary', ''))}</summary>"
                   f"<id>{escape(it['link'])}</id></entry>")
    out.append("</feed>")
    return "".join(out).encode()


def rdf(items, title="Feed", link="https://site.example/", now=None):
    out = ['<?xml version="1.0" encoding="utf-8"?>\n<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" '
           'xmlns="http://purl.org/rss/1.0/" xmlns:dc="http://purl.org/dc/elements/1.1/">'
           f"<channel><title>{escape(title)}</title><link>{escape(link)}</link></channel>"]
    for it in items:
        when = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(item_time(it, now)))
        out.append(f"<item><title>{escape(it['title'])}</title><link>{escape(it['link'])}</link>"
                   f"<dc:date>{when}</dc:date><description>{escape(it.get('summary', ''))}</description></item>")
    out.append("</rdf:RDF>")
    return "".join(out).encode()


WRITERS = {"rss": rss, "atom": atom, "rdf": rdf}


def where(url):
    u = urllib.parse.urlsplit(url)
    return u.hostname + (f":{u.port}" if u.port else "") + (u.path or "/") + ("?" + u.query if u.query else "")


class NewsSites:
    def __init__(self):
        self.routes = {}
        self.hits = []
        self.agents = []   # the User-Agent of each request, in order
        self.accepts = []  # the Accept of each request, in order
        self.server = None

    def feed(self, url, items, kind="rss", title="Feed", link=None, gzip_=False, now=None):
        data = WRITERS[kind](items, title, link or url, now)
        self.routes[where(url)] = {"data": data, "type": "application/rss+xml", "gzip": gzip_}
        return self

    def page(self, url, html):
        self.routes[where(url)] = {"data": html.encode(), "type": "text/html; charset=utf-8"}
        return self

    def raw(self, url, data, type_="application/xml", gzip_=False, status=200):
        self.routes[where(url)] = {"data": data, "type": type_, "gzip": gzip_, "status": status}
        return self

    def only_accept(self, url, items, accepted=("*/*",), title="Feed"):
        """A feed that answers 406 unless the Accept header is one of `accepted` (exactly)."""
        self.feed(url, items, title=title)
        self.routes[where(url)]["accept_only"] = tuple(accepted)
        return self

    def redirect(self, url, to):
        self.routes[where(url)] = {"redirect": to}
        return self

    def slow(self, url, seconds, data=b""):
        self.routes[where(url)] = {"data": data or rss([]), "type": "application/rss+xml", "sleep": seconds}
        return self

    def start(self):
        sites = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                key = self.path.lstrip("/")
                sites.hits.append(key)
                sites.agents.append(self.headers.get("User-Agent"))
                sites.accepts.append(self.headers.get("Accept"))
                r = sites.routes.get(key)
                if r is None and "?" in key:  # (a route without its query answers any query)
                    r = sites.routes.get(key.split("?", 1)[0])
                if r is None:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if r.get("accept_only") and self.headers.get("Accept") not in r["accept_only"]:
                    self.send_response(406)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if "redirect" in r:
                    self.send_response(301)
                    self.send_header("Location", r["redirect"])
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if r.get("sleep"):
                    time.sleep(r["sleep"])
                data = r["data"]
                self.send_response(r.get("status", 200))
                self.send_header("Content-Type", r["type"])
                if r.get("gzip") and "gzip" in (self.headers.get("Accept-Encoding") or ""):
                    data = gzip.compress(data)
                    self.send_header("Content-Encoding", "gzip")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                try:
                    self.wfile.write(data)
                except OSError:
                    pass

        class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
            daemon_threads = True
            allow_reuse_address = True

        self.server = Server(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    def stop(self):
        if self.server:
            self.server.shutdown()
            self.server.server_close()
            self.server = None


def from_spec(spec, now=None, pages=None):
    """A server from the benchmark's setup.news.feeds: {url: {kind, title, items: [...]}} and .pages: {url: html}."""
    srv = NewsSites()
    for url, html in (pages or {}).items():
        srv.page(url, html)
    for url, f in (spec or {}).items():
        srv.feed(url, f.get("items", []), f.get("kind", "rss"), f.get("title", "Feed"), f.get("link"), now=now)
    return srv


if __name__ == "__main__":  # (by hand: serve a spec file until stopped)
    with open(sys.argv[1]) as fh:
        s = from_spec(json.load(fh)).start()
    print(s.url, flush=True)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        s.stop()
