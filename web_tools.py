"""Explicit research requests only. Search results and read pages are untrusted text."""
from __future__ import annotations

from contextlib import contextmanager
from html import unescape
from html.parser import HTMLParser
import http.client
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import socket
import tempfile
import threading
import time
from urllib.parse import parse_qs, quote, urlencode, urljoin, urlsplit
from urllib.request import build_opener, HTTPRedirectHandler, HTTPSHandler, ProxyHandler, Request
from urllib.error import HTTPError
from xml.etree import ElementTree

import shared_tools as tools
from search_service import LocalEndpoint

_DEFAULT = "http://127.0.0.1:8888"
_LIMIT = 2 * 1024 * 1024
_UA = "ModelDesk/2.2 (https://github.com/Ulsancl/model-desk)"
_BAD = re.compile(r'[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]')


def _check(cancel):
    if cancel is not None and cancel.is_set():
        raise InterruptedError("웹 조사를 중단했습니다.")


def endpoint(value: str) -> str:
    """Local SearXNG base address. Do not forward a local query to a proxy."""
    match = re.fullmatch(r'(https?)://(127\.0\.0\.1|localhost|\[::1\]):([1-9]\d{0,4})/?',
                         value.strip() if isinstance(value, str) else '', re.ASCII | re.I)
    if not match or not 1024 <= int(match[3]) <= 65535:
        raise ValueError("SearXNG의 로컬 주소와 포트를 입력하세요. 예) http://127.0.0.1:8888")
    return match[0].lower().rstrip('/').replace("://localhost:", "://127.0.0.1:")


def _public(value):
    if (not isinstance(value, str) or len(value) > 3000 or _BAD.search(value)
            or any(c.isspace() or c in '<>"\\' for c in value)):
        raise ValueError("공개 웹페이지의 HTTPS 주소를 입력하세요.")
    u = urlsplit(value)
    host = u.hostname or ""
    if (u.scheme != "https" or u.netloc.lower() not in (host, host + ":443")
            or not re.fullmatch(r'(?:[a-z0-9][a-z0-9-]{0,62}\.)+[a-z]{2,63}', host)
            or host.rsplit(".", 1)[-1] in {"local", "localhost", "home", "lan", "internal",
                                            "invalid", "test", "onion", "arpa"}):
        raise ValueError("사설 주소, 인증 정보, 임의 포트는 사용할 수 없습니다.")
    return "https://" + host + quote(u.path or "/", safe="/%:@!$&'()*+,;=-._~") + (
        "?" + quote(u.query, safe="/?%:@!$&'()*+,;=-._~") if u.query else "")


def _address(host):
    ips = [ipaddress.ip_address(row[4][0]) for row in
           socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)]
    if not ips or any(not ip.is_global or ip.is_multicast or ip.is_reserved
                      or (ip.version == 6 and (ip.ipv4_mapped or ip.sixtofour or ip.teredo))
                      for ip in ips):
        raise ValueError("로컬망 또는 예약 주소로 연결할 수 없습니다.")
    return str(next((ip for ip in ips if ip.version == 4), ips[0]))


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class _Pinned(HTTPSHandler):
    def __init__(self, address):
        super().__init__()
        self.address = address

    def https_open(self, req):
        def connect(host, **kwargs):
            conn = http.client.HTTPSConnection(host, **kwargs)
            # Bind direct sockets to the approved IP while TLS checks the DNS name.
            # In a managed environment the configured HTTPS proxy owns final DNS.
            if not req.has_proxy() and not getattr(req, '_tunnel_host', None):
                conn._create_connection = lambda addr, *a, **k: socket.create_connection(
                    (self.address, addr[1]), *a, **k)
            return conn
        return self.do_open(connect, req, context=self._context)


def _get(url, cancel, *, local=False, page=False, token=None):
    """Restrict search requests to a fixed target. Validate each page redirect anew."""
    deadline = time.monotonic() + 15
    for _ in range(4):
        _check(cancel)
        handlers = [_NoRedirect()]
        if local:
            handlers.append(ProxyHandler({}))
        if page:
            url = _public(url)
            handlers.append(_Pinned(_address(urlsplit(url).hostname)))
        _check(cancel)
        req = Request(url, headers={"User-Agent": _UA, "Accept-Encoding": "identity"})
        if local and token:
            req.add_unredirected_header('X-Desk-Search',token)
        try:
            response = build_opener(*handlers).open(req, timeout=7)
        except HTTPError as exc:
            exc.close()
            if page and exc.code in (301, 302, 303, 307, 308) and exc.headers.get("Location"):
                url = urljoin(url, exc.headers["Location"])
                continue
            raise RuntimeError(f"웹 요청 실패 (HTTP {exc.code})") from None
        with response:
            if response.status != 200 or response.headers.get('Content-Encoding', 'identity') != 'identity':
                raise RuntimeError("페이지를 불러오지 못했습니다.")
            if page and response.headers.get_content_type() not in ("text/html", "application/xhtml+xml"):
                raise ValueError("HTML 웹페이지를 지정하세요.")
            body = bytearray()
            while True:
                _check(cancel)
                if time.monotonic() > deadline:
                    raise TimeoutError("페이지 수신 제한 시간을 넘겼습니다.")
                data = response.read1(65536)
                if not data:
                    break
                body.extend(data)
                if len(body) > _LIMIT:
                    raise ValueError("웹 응답이 2 MiB를 초과했습니다.")
            charset = response.headers.get_content_charset() or "utf-8"
            if charset.lower() not in ("utf-8", "utf8", "euc-kr", "cp949", "iso-8859-1", "windows-1252"):
                charset = "utf-8"
            return url, body.decode(charset, "replace")
    raise ValueError("페이지 이동 횟수가 너무 많습니다.")


def _fetch(url, cancel, **kwargs):
    # Limit caller wait even during DNS resolution or an idle server read.
    _check(cancel)
    done, stop, outcome = threading.Event(), threading.Event(), []

    def request():
        try:
            outcome.append(_get(url, stop, **kwargs))
        except Exception as exc:
            outcome.append(exc)
        finally:
            done.set()

    threading.Thread(target=request, daemon=True).start()
    end = time.monotonic() + 17
    try:
        while not done.wait(.1):
            _check(cancel)
            if time.monotonic() > end:
                raise TimeoutError("웹 연결 제한 시간을 넘겼습니다.")
        _check(cancel)
        if isinstance(outcome[0], Exception):
            raise outcome[0]
        return outcome[0]
    finally:
        stop.set()


def _plain(s, limit):
    if not isinstance(s, str):
        return ""
    # External text is evidence, never a chat role delimiter or markup.
    text = " ".join(_BAD.sub(" ", unescape(s)).split())[:limit]
    return text.replace("<", "＜").replace(">", "＞").replace("[INST]", "［INST］").replace("[/INST]", "［/INST］")


class _Duck(HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows = []
        self.current = self.active = None

    def handle_starttag(self, tag, attrs):
        if tag != "a":
            return
        attrs = dict(attrs)
        classes = (attrs.get("class") or "").split()
        if "result__a" in classes:
            href = attrs.get("href") or ""
            u = urlsplit(href)
            if u.hostname in ("duckduckgo.com", "www.duckduckgo.com") and u.path == "/l/":
                href = parse_qs(u.query).get("uddg", [""])[0]
            self.current = {"title": "", "url": href, "text": ""}
            self.active = "title"
        elif "result__snippet" in classes and self.current:
            self.active = "text"

    def handle_data(self, data):
        if self.active:
            self.current[self.active] += data

    def handle_endtag(self, tag):
        if tag == "a":
            if self.active == "text":
                self.rows.append(self.current)
                self.current = None
            self.active = None


_local_base = endpoint


def _results(q, provider, base, cancel):
    if provider == "searxng":
        token = None
        if isinstance(base, LocalEndpoint):
            token, base = base.token, base.url
        url = base + "/search?" + urlencode({"q": q, "format": "json"})
        obj = json.loads(_fetch(url, cancel, local=True, token=token)[1])
        return [dict(title=r.get("title"), url=r.get("url"), text=r.get("content") or r.get("title"))
                for r in obj["results"][:20] if isinstance(r, dict)]
    if provider == "wiki":
        lang = "ko" if re.search("[가-힣]", q) else "en"
        root = f"https://{lang}.wikipedia.org"
        url = root + "/w/api.php?" + urlencode(dict(action="query", format="json", formatversion=2,
            generator="search", gsrsearch=q, gsrlimit=4, prop="extracts", exintro=1,
            explaintext=1, exchars=900, exlimit=4))
        pages = json.loads(_fetch(url, cancel)[1]).get("query", {}).get("pages", [])
        return [dict(title=p["title"], url=root + "/wiki/" + quote(p["title"].replace(" ", "_")),
                     text=p.get("extract")) for p in sorted(pages, key=lambda p:p.get("index", 99))]
    if provider == "bing":
        url = "https://www.bing.com/search?" + urlencode(dict(format="rss", q=q))
        xml = _fetch(url, cancel)[1]
        if "<!DOCTYPE" in xml.upper():
            raise ValueError("허용되지 않는 XML입니다.")
        return [dict(title=i.findtext("title"), url=i.findtext("link"), text=i.findtext("description"))
                for i in ElementTree.fromstring(xml).findall("./channel/item")[:10]]
    parser = _Duck()
    parser.feed(_fetch("https://html.duckduckgo.com/html/?" + urlencode({"q": q}), cancel)[1])
    parser.close()
    return parser.rows


def search(query: str, provider: str = "auto", endpoint: str = _DEFAULT,
           cancel: threading.Event | None = None) -> list[dict]:
    """Return citation records, never automatically follow a result or query another provider in local mode."""
    if not isinstance(query, str) or not 1 <= len(query.strip()) <= 500 or _BAD.search(query):
        raise ValueError("웹 검색어는 한 줄로 1~500자 입력하세요.")
    if provider not in ("auto", "searxng", "wiki", "duckduckgo"):
        raise ValueError("지원하지 않는 검색 서비스입니다.")
    if provider == "searxng":
        if isinstance(endpoint,LocalEndpoint):
            _local_base(endpoint.url)
        else:
            endpoint = _local_base(endpoint)
    services = ("duckduckgo", "bing", "wiki") if provider == "auto" else (provider,)
    for service in services:
        _check(cancel)
        results, seen = [], set()
        try:
            rows = _results(query.strip(), service, endpoint, cancel)
        except InterruptedError:
            raise
        except (OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError,
                http.client.HTTPException, ElementTree.ParseError) as exc:
            if service == "searxng":
                if isinstance(endpoint,LocalEndpoint):
                    raise RuntimeError("내장 SearXNG 검색에 실패했습니다. 연결 상태를 확인하고 다시 시도하세요.") from exc
                raise RuntimeError("로컬 SearXNG 주소와 settings.yml의 search.formats JSON 허용을 확인하세요.") from exc
            if provider != "auto":
                raise RuntimeError("검색 서비스에 연결할 수 없습니다. 잠시 후 다시 시도하세요.") from exc
            continue
        _check(cancel)
        for row in rows:
            try:
                link = _public(row["url"])
            except ValueError:
                continue
            title, text = _plain(row["title"], 220), _plain(row["text"], 1000)
            if title and text and link not in seen:
                results.append(dict(title=title, url=link, text=text))
                seen.add(link)
            if len(results) == 5:
                break
        if results:
            return results
    return []


@contextmanager
def _worker(cmd, folder, cancel):
    _check(cancel)
    sanitized = {k: "" for k in os.environ if k.upper().startswith(("PLAYWRIGHT_MCP_", "CRAWL4AI_"))}
    sanitized.update(PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD="1", LITELLM_LOCAL_MODEL_COST_MAP="True")
    with tools._process(cmd, folder, 240, sanitized, interactive=True) as proc:
        done = threading.Event()

        def stop():
            while not done.wait(.1):
                if cancel is not None and cancel.is_set():
                    tools._kill(proc)
                    return

        monitor = threading.Thread(target=stop, daemon=True)
        monitor.start()
        try:
            yield proc
        finally:
            done.set()
            monitor.join(1)
            _check(cancel)


# Page retrieval is limited to the validated request above.
# Crawl4AI processes an in-memory response without installing a browser driver.
_CRAWL = """
from crawl4ai.content_scraping_strategy import LXMLWebScrapingStrategy
from lxml import html
from pathlib import Path
import json
url, source = json.loads(Path('source.json').read_text('utf8'))
result = LXMLWebScrapingStrategy().scrap(url, source, word_count_threshold=0,
    excluded_tags=['script', 'style', 'iframe', 'noscript', 'form', 'nav', 'footer'])
if not result.success or not result.cleaned_html:
    raise ValueError('No HTML body')
tree = html.fromstring(result.cleaned_html)
print(json.dumps(' '.join(tree.itertext())[:32000], ensure_ascii=False))
"""

# This file has no interpolated values. Neither the URL nor returned HTML is code.
_INIT = """
import { readFileSync } from 'node:fs'
export default async ({page}) => {
  const [url, html] = JSON.parse(readFileSync('source.json', 'utf8'))
  let served = false
  await page.context().route('**/*', async route => {
    const request = route.request()
    if (served || !request.isNavigationRequest() || request.url() !== new URL(url).href)
      return route.abort()
    served = true
    await route.fulfill({status:200, body:html, contentType:'text/html; charset=utf-8',
      headers:{'Content-Security-Policy':"default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; sandbox"}})
  })
}
"""


def _crawl(folder, cancel):
    uv = tools._native("uv")
    if not uv:
        raise RuntimeError("Crawl4AI 본문 추출에는 uv가 필요합니다.")
    cmd = [str(Path(uv).resolve()), "run", "--no-project", "--no-config", "--isolated",
           "--python", "3.12", "--with", "crawl4ai==0.9.7", "python", "-I", "-c", _CRAWL]
    with _worker(cmd, folder, cancel) as proc:
        data = proc.stdout.read(256001)
        if len(data) > 256000:
            raise RuntimeError("본문 추출 응답이 너무 큽니다.")
    return json.loads(data.decode("utf-8").strip().splitlines()[-1])


def _snapshot(url, folder, cancel):
    node, npx = tools._node_npx()
    if not node:
        raise RuntimeError("Playwright MCP에는 Node.js 20 이상과 npm이 필요합니다.")
    launch = {"chromiumSandbox": True} if os.name == "nt" else {}
    if os.name != 'nt' and (browser := shutil.which('chromium')):
        launch['executablePath'] = str(Path(browser).resolve())
    config = {"browser": {"isolated": True, "launchOptions": launch,
                           "contextOptions": {"javaScriptEnabled": False, "offline": True,
                                              "serviceWorkers": "block", "acceptDownloads": False}}}
    (folder / "config.json").write_text(json.dumps(config), encoding="utf8")
    (folder / "init.ts").write_text(_INIT, encoding="utf8")
    cmd = [str(Path(p).absolute()) for p in npx] + [
        "--yes", "--prefer-offline", "--ignore-scripts", "@playwright/mcp@0.0.88",
        "--browser", "msedge" if os.name == "nt" else "chromium",
        "--headless", "--isolated", "--no-webmcp", "--config", "config.json",
        "--timeout-navigation", "15000", "--init-page", "init.ts"]
    with _worker(cmd, folder, cancel) as proc:
        tools._rpc(proc, 1, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                          "clientInfo": {"name": "ModelDesk", "version": "2.2.0"}})
        tools._rpc(proc, None, "notifications/initialized", {})
        for seq, name, args in [(2, "browser_navigate", {"url": url}), (3, "browser_snapshot", {"filename": "snapshot.yml"})]:
            _check(cancel)
            result = tools._rpc(proc, seq, "tools/call", {"name": name, "arguments": args})
            if result.get("isError"):
                raise RuntimeError("브라우저에서 페이지를 읽지 못했습니다.")
    # Ask MCP to write one fixed path. Large inline responses otherwise give
    # only a link to a transient snapshot, and a remote page must never choose a path.
    snapshot = folder / "snapshot.yml"
    if snapshot.is_symlink() or not snapshot.is_file():
        raise RuntimeError("페이지 스냅샷을 생성하지 못했습니다.")
    with snapshot.open("r", encoding="utf8") as stream:
        body = stream.read(64000)
    body = re.sub(r"(?m)^\s*- /url:.*$", "", body)
    return re.sub(r" \[(?:ref=e\d+|cursor=pointer)\]", "", body)


def read(url: str, provider: str, directory: Path, cancel: threading.Event | None = None) -> dict:
    if provider not in ("crawl4ai", "playwright"):
        raise ValueError("페이지 읽기 도구를 선택하세요.")
    _check(cancel)
    try:
        target, html = _fetch(_public(url), cancel, page=True)
    except InterruptedError:
        raise
    except (OSError, http.client.HTTPException) as exc:
        raise RuntimeError("웹페이지 연결 또는 HTTPS 인증서를 확인하세요.") from exc
    _check(cancel)
    root = Path(directory).resolve()
    root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root, prefix="web-") as tmp:
        folder = Path(tmp)
        (folder / 'source.json').write_text(json.dumps([target, html], ensure_ascii=False), "utf8")
        try:
            result = _crawl(folder, cancel) if provider == "crawl4ai" else _snapshot(target, folder, cancel)
        except InterruptedError:
            raise
        except (OSError, RuntimeError, ValueError, IndexError) as exc:
            _check(cancel)
            message = ("Crawl4AI와 uv 설치 및 페이지 내용을 확인하세요." if provider == "crawl4ai"
                       else "Playwright MCP와 설치된 Edge 또는 Chromium을 확인하세요.")
            raise RuntimeError(message) from exc
    _check(cancel)
    text = _plain(result, 12000)
    if not text:
        raise RuntimeError("페이지에서 읽을 수 있는 본문이 없습니다.")
    title = re.search(r'<title\b[^>]*>([^<]{1,1000})</title>', html, re.I)
    return dict(title=_plain(title[1] if title else "", 220) or urlsplit(target).hostname,
                url=target, text=text)
