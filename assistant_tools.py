"""Evidence gathering for Model Desk. Only explicit research text may leave the PC."""
from __future__ import annotations

import csv
from decimal import Decimal, localcontext, ROUND_HALF_UP
import heapq
from html.parser import HTMLParser
import http.client
import io
import json
from pathlib import Path
import re
from urllib.parse import parse_qs, quote, urlencode, urlsplit
from urllib.request import build_opener, HTTPRedirectHandler, Request

_LIMIT = 24000
_SERVICES = {
    "ko": "https://ko.wikipedia.org/w/api.php",
    "en": "https://en.wikipedia.org/w/api.php",
    "ddg": "https://html.duckduckgo.com/html/",
}
_NUMBER = re.compile(r"[+-]?(?:(?:0|[1-9]\d*)(?:\.\d+)?|[1-9]\d{0,2}(?:,\d{3})+(?:\.\d+)?|\.\d+)\Z", re.ASCII)
_IDENTIFIER = re.compile(r"(?:번호|코드|전화|우편|일자|날짜|연도|아이디|식별자|\bid|_id|\bcode|\byear|\bdate)$", re.I)


def _check(cancel):
    if cancel is not None and cancel.is_set():
        raise InterruptedError("자료 조사를 중지했습니다.")


def _plain(value, limit):
    return " ".join(str(value).split())[:limit]


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _fetch(service, params):
    # No user-supplied URL, follow-up link, credentials, local files or conversation.
    request = Request(_SERVICES[service] + "?" + urlencode(params),
                      headers={"User-Agent": "ModelDesk/2.0 (desktop reference lookup; Python urllib)",
                               "Accept-Encoding": "identity"})
    with build_opener(_NoRedirect()).open(request, timeout=8) as response:
        raw = response.read(1024 * 1024 + 1)
        if response.status != 200 or len(raw) > 1024 * 1024:
            raise ValueError("웹 응답을 읽을 수 없습니다.")
        return raw.decode("utf-8", "replace")


def _wiki(query):
    lang = "ko" if re.search("[가-힣]", query) else "en"
    data = json.loads(_fetch(lang, dict(action="query", format="json", formatversion=2,
                                      generator="search", gsrsearch=query, gsrlimit=3,
                                      prop="extracts", exintro=1, explaintext=1, exchars=1000, exlimit=3)))
    pages = data.get("query", {}).get("pages", [])
    results = []
    for page in sorted(pages, key=lambda p: p.get("index", 100))[:3]:
        title = _plain(page.get("title", ""), 240)
        excerpt = _plain(page.get("extract", ""), 1000)
        if title and excerpt:
            url = f"https://{lang}.wikipedia.org/wiki/" + quote(title.replace(" ", "_"), safe="")
            results.append(("위키백과 본문 · " + title, excerpt, url))
    return results


def _link(href):
    """Allow only HTTPS public domain links for display. Never fetch these URLs."""
    if not isinstance(href, str) or len(href) > 4096:
        return None
    try:
        parts = urlsplit(href)
        if parts.hostname in {"duckduckgo.com", "www.duckduckgo.com"} and parts.path == "/l/":
            href = parse_qs(parts.query).get("uddg", [""])[0]
            parts = urlsplit(href)
        host = parts.hostname or ""
        if (parts.scheme != "https" or parts.netloc.lower() != host or len(href) > 1024
                or not re.fullmatch(r"(?:[a-z0-9][a-z0-9-]{0,62}\.)+[a-z]{2,63}", host)
                or host.rsplit(".", 1)[-1] in {"local", "localhost", "internal", "test", "invalid", "lan", "home"}
                or any(c.isspace() or ord(c) < 32 or c in '<>"\\' for c in href)):
            return None
        return href
    except ValueError:
        return None


class _SearchHTML(HTMLParser):
    """Treat titles and snippets as plain text, including words inside <b>."""
    def __init__(self):
        super().__init__()
        self.active = None
        self.current = None
        self.results = []
        self.seen = set()

    def handle_starttag(self, tag, attrs):
        if tag != "a":
            return
        attrs = dict(attrs)
        classes = (attrs.get("class") or "").split()
        if "result__a" in classes:
            self.current = None
            self.active = ("title", _link(attrs.get("href")), [])
        elif "result__snippet" in classes:
            self.active = ("snippet", _link(attrs.get("href")), [])
        else:
            self.active = None

    def handle_data(self, data):
        if self.active:
            self.active[2].append(data)

    def handle_endtag(self, tag):
        if tag != "a" or not self.active:
            return
        kind, link, pieces = self.active
        self.active = None
        text = _plain("".join(pieces), 180 if kind == "title" else 500)
        if kind == "title" and text and link:
            self.current = (text, link)
        elif (self.current and self.current[1] == link and text and link not in self.seen
              and len(self.results) < 5):
            self.results.append(("DuckDuckGo 검색 요약 · " + self.current[0], text, link))
            self.seen.add(link)
            self.current = None


def _general(query):
    page = _SearchHTML()
    page.feed(_fetch("ddg", {"q": query}))
    page.close()
    return page.results


def _symbol(question):
    # Only one identifier from the user's question, never from a retrieved document.
    pattern = r"[a-zA-Z_][a-zA-Z_0-9]*(?:/[a-zA-Z_][a-zA-Z_0-9]*){0,4}"
    for regex in (rf"`({pattern})(?:\(\))?`", rf"({pattern})\s*\(", rf"(?:symbol|함수|메서드|클래스)\s+({pattern})"):
        if match := re.search(regex, question[:2048], re.I):
            return match[1][:160]
    words = re.findall(pattern, question[:2048])
    for word in words:
        if "_" in word or "/" in word or re.search("[a-z][A-Z]", word):
            return word[:160]
    if len(words) == 1:
        return words[0][:160]
    return None


def _excerpts(body, question, cancel):
    # Retain offsets even when one line is very long or matches occur near EOF.
    query = question.casefold()[:2048]
    terms = list(dict.fromkeys(re.findall(r"[a-z0-9_][a-z0-9_.-]{1,59}|[가-힣]{2,60}", query)))[:24]
    terms = [re.sub(r"(?<=[가-힣])(?:에서|으로|은|는|이|가|을|를|와|과|의|에)$", "", t)
             for t in terms if t not in {"어떤", "무엇", "알려줘", "알려주세요", "the", "and", "for"}]
    if len(body) <= 700:
        return body.strip()
    ranked = []
    for start in range(0, len(body), 460):
        if start % (64 * 460) == 0:
            _check(cancel)
        piece = body[start:start+540].casefold()
        score = sum(min(8, len(word)) + (10 if any(c.isdigit() for c in word) else 0)
                    for word in terms if word and word in piece)
        if score:
            heapq.heappush(ranked, (score, -start))
            if len(ranked) > 3:
                heapq.heappop(ranked)
    offsets = sorted([-item[1] for item in ranked] or [0, len(body)//2, max(0, len(body)-540)])
    return "\n".join(f"[{body.count(chr(10), 0, start)+1}행부터 · {start+1}번째 글자] "
                     + body[start:start+540].strip() for start in offsets)


def _fmt(number):
    if not number:
        return "0"
    return format(number.normalize(), "f")


def _table(title, body, question, cancel):
    """Exact totals over all records; reject mixed units, malformed and partial columns."""
    header = body[:8192].partition("\n")[0].lstrip("\ufeff")
    suffix = Path(title).suffix.casefold()
    if suffix not in {".csv", ".tsv"} and not ("\t" in header or ("," in header and "\n" in body)):
        return ""
    delim = "\t" if suffix == ".tsv" or suffix != ".csv" and "\t" in header else ","
    try:
        records = csv.reader(io.StringIO(body.lstrip("\ufeff"), newline=""), delimiter=delim, strict=True)
        fields = next(records, [])
        if not fields or len(fields) > 128:
            return "표 계산을 생략했습니다. 머리글과 열 수(최대 128개)를 확인하세요." if suffix in {".csv", ".tsv"} else ""
        valid = [bool(f.strip()) and not _IDENTIFIER.search(f.strip()) for f in fields]
        counts = [0] * len(fields)
        totals = [Decimal(0)] * len(fields)
        low, high = [None] * len(fields), [None] * len(fields)
        rows = 0
        with localcontext() as ctx:
            ctx.prec = 96
            for row in records:
                if not row:
                    continue
                rows += 1
                if rows % 1024 == 0:
                    _check(cancel)
                if len(row) != len(fields):
                    raise csv.Error("uneven rows")
                for i, cell in enumerate(row):
                    if not valid[i] or not (value := cell.strip()):
                        continue
                    if len(value) > 42 or not _NUMBER.fullmatch(value):
                        valid[i] = False
                        continue
                    num = Decimal(value.replace(",", ""))
                    totals[i] += num
                    counts[i] += 1
                    low[i] = min(low[i], num) if low[i] is not None else num
                    high[i] = max(high[i], num) if high[i] is not None else num
            columns = [i for i, good in enumerate(valid) if good and counts[i]]
            if not columns:
                return "일관된 숫자 열이 없어 계산을 생략했습니다." if suffix in {".csv", ".tsv"} else ""
            columns.sort(key=lambda i: fields[i].strip().casefold() not in question.casefold())
            lines = [f"표 전체 {rows}행 기준 · 조건 미적용 · 공란 제외 · 평균은 소수점 여섯 자리까지 반올림"]
            for i in columns[:10]:
                avg = (totals[i] / counts[i]).quantize(Decimal(".000001"), rounding=ROUND_HALF_UP)
                lines.append(f"{_plain(fields[i], 80)}({i+1}열) · {counts[i]}개 · 합계 {_fmt(totals[i])} · "
                             f"평균 {_fmt(avg)} · 최솟값 {_fmt(low[i])} · 최댓값 {_fmt(high[i])}")
            if len(columns) > 10:
                lines.append(f"숫자 열 {len(columns)}개 중 질문과 가까운 10개만 표시했습니다.")
            return "\n".join(lines)
    except csv.Error:
        return "표 계산을 생략했습니다. 따옴표, 열 수, 셀 길이를 확인하세요." if suffix in {".csv", ".tsv"} else ""


class AutoTools:
    def __init__(self, shared_tools, projects):
        self.shared_tools, self.projects = shared_tools, projects

    def run(self, mode, question, project, sources, options, on_event=None, cancel=None) -> dict:
        _check(cancel)
        options = options or {}
        steps, evidence = [], []

        def step(text):
            _check(cancel)
            steps.append(text)
            if on_event:
                on_event({"step": text})
            _check(cancel)

        if options.get("provider") and options.get("web_query"):
            from web_tools import search
            query = options['web_query'].strip()
            if not 1 <= len(query) <= 250:
                raise ValueError("외부 검색어는 1~250자로 입력하세요.")
            step("지정한 검색어로 웹 검색 중")
            rows = search(query,options['provider'],options.get('searxng','http://127.0.0.1:8888'),cancel)
            evidence.extend((r['title'],r['text'],r['url']) for r in rows)
            step(f"웹 검색 근거 {len(rows)}건")
        elif mode == "research" and isinstance(options.get("web_query"), str):
            query = options["web_query"].strip()
            if len(query) > 250 or any(ord(c) < 32 for c in query):
                raise ValueError("외부 검색어는 250자 이내로 한 줄에 입력하세요.")
            if query:
                providers = [("위키백과", _wiki)]
                if options.get("web_general") is True:
                    providers.append(("DuckDuckGo", _general))
                for label, lookup in providers:
                    step(f"{label}에서 지정한 검색어 조회 중")
                    try:
                        results = lookup(query)
                    except (OSError, ValueError, TypeError, AttributeError, http.client.HTTPException):
                        step(f"{label} 응답을 확인하지 못했습니다.")
                    else:
                        evidence.extend(results)
                        step(f"{label} 근거 {len(results)}건")

        def local(tool, label, args):
            step(f"{label} 조회 중")
            try:
                body = self.shared_tools.run(tool, args)
            except InterruptedError:
                raise
            except (OSError, ValueError, RuntimeError) as exc:
                step(f"{label} 조회 실패 · {_plain(exc, 180)}")
                return
            if body.strip():
                evidence.append((label, body[:3600], None))
                step(f"{label} 조회 완료")

        if options.get("qmd") is True:
            query = _plain(question, 500)
            if query:
                local("qmd_search", "QMD 로컬 색인", {"query": query})
        if mode in {"code", "agent"} and project and options.get("serena") is True:
            if symbol := _symbol(question):
                self.projects.info(project)
                local("serena", "Serena 심볼 · " + symbol, {"path": project, "query": symbol})
            else:
                step("심볼명을 찾지 못해 Serena를 건너뛰었습니다. 함수명을 백틱으로 감싸 주세요.")

        if sources and mode in {"docs", "research", "agent", "deep"}:
            step(f"첨부 자료 {len(sources)}개에서 근거 찾는 중")
            for item in sources[:20]:
                _check(cancel)
                title, body = _plain(item["title"], 180), item["body"]
                if not body.strip():
                    continue
                table = _table(title, body, question, cancel)
                if table:
                    step(f"{title} · " + table.splitlines()[0])
                evidence.append((title, (table + "\n" if table else "") + _excerpts(body, question, cancel), None))

        references, chunks = [], []
        remaining = _LIMIT
        for i, (title, text, url) in enumerate(evidence):
            _check(cancel)
            title = _plain(title, 260)
            prefix = f"[{i+1}] {title}\n" + (url + "\n" if url else "")
            reserve = (len(evidence) - i - 1) * 360
            limit = max(0, remaining - reserve - len(prefix) - 2)
            if not limit:
                continue
            text = text[:limit-1] + "…" if len(text) > limit else text
            chunks.append(prefix + text)
            remaining -= len(chunks[-1]) + 2
            ref = {"title": title, "excerpt": text[:450]}
            if url:
                ref["url"] = url
            references.append(ref)
        _check(cancel)
        return {"context": "\n\n".join(chunks), "references": references, "steps": steps}
