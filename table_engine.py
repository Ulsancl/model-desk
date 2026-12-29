"""Bounded CSV/TSV operations for Model Desk. Cells are data, never expressions.

The public query() API accepts either a small validated plan or a Korean question.
If any condition is unclear, the result deliberately contains no numeric candidate.
"""
from __future__ import annotations

import csv
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP, localcontext
import io
import operator
import re

NUMBER = re.compile(r"[+-]?(?:(?:0|[1-9]\d*|[1-9]\d{0,2}(?:,\d{3})+)(?:\.\d+)?|\.\d+)", re.ASCII)
IDENTIFIER = re.compile(r"(?:로트|번호|코드|전화|우편|일자|날짜|연도|아이디|식별자|\bid|_id|\bcode|\byear|\bdate)$", re.I)
OPS = {"합계": "sum", "총계": "sum", "총합": "sum", "평균": "avg", "최소": "min",
       "최솟값": "min", "최대": "max", "최댓값": "max", "건수": "count", "개수": "count"}
COMPARE = {">=": operator.ge, "<=": operator.le, ">": operator.gt, "<": operator.lt}
MESSAGE = "조건을 모두 확인할 수 없습니다. 열 이름과 조건을 명시해 주세요."


def _check(cancel):
    if cancel is not None and cancel.is_set():
        raise InterruptedError("표 계산을 중지했습니다.")


def _show(d):
    if not d:
        return "0"
    s = format(d, "f")
    return s.rstrip("0").rstrip(".") if "." in s else s


def _number(s):
    if len(s) > 96 or not NUMBER.fullmatch(s) or sum(c.isdigit() for c in s) > 64:
        raise ValueError("숫자 열의 형식, 단위 또는 선행 0을 확인하세요.")
    return Decimal(s.replace(",", ""))


def _table(text, delimiter, cancel, offset=0):
    if delimiter not in (",", "\t"):
        raise ValueError("CSV 또는 TSV만 계산할 수 있습니다.")
    reader = csv.reader(io.StringIO(text.lstrip("\ufeff"), newline=""), delimiter=delimiter, strict=True)
    header = next(reader, [])
    while not header and reader.line_num and reader.line_num <= 150000:
        _check(cancel)
        header = next(reader, None)
        if header is None:
            break
    fields = [f.strip() for f in (header or [])]
    if not 1 <= len(fields) <= 128 or len(set(fields)) != len(fields) or any(
            not f or len(f) > 128 or not f.isprintable() for f in fields):
        raise ValueError("머리글은 비어 있거나 중복될 수 없습니다. 최대 128열입니다.")

    def rows():
        while True:
            start = reader.line_num + 1 + offset
            row = next(reader, None)
            if row is None:
                break
            if not row:
                continue
            _check(cancel)
            if len(row) != len(fields):
                raise ValueError(f"{start}행의 열 수가 다릅니다.")
            yield start, row
    return fields, rows()


class Stats:
    """M5 table_ops의 Decimal 집계와 반올림, 원문 시작 행을 유지합니다."""
    def __init__(self):
        self.count = self.missing = 0
        self.total = Decimal(0)
        self.low = self.high = None
        self.lines = []

    def add(self, x, line):
        if x is None:
            self.missing += 1
            return
        self.total += x
        self.count += 1
        if len(self.lines) < 12:
            self.lines.append(line)
        if self.low is None or x < self.low:
            self.low = x
        if self.high is None or x > self.high:
            self.high = x

    def result(self, key):
        if not self.count:
            raise ValueError("선택 범위에 계산할 숫자가 없습니다.")
        avg = (self.total / self.count).quantize(Decimal(".000001"), rounding=ROUND_HALF_UP)
        return dict(key=key, count=self.count, missing=self.missing, sum=_show(self.total),
                    avg=_show(avg), min=_show(self.low), max=_show(self.high), lines=self.lines)


def _parse(fields, question, alternatives):
    """Match the complete instruction. Never drop an unmatched qualifier."""
    q = question.strip().strip(" .?!")
    if q in ("", "설명해 줘", "요약", "표 요약", "전체 통계", "통계"):
        return {"op": "describe"}
    if len(q) > 2000:
        raise ValueError(MESSAGE)
    fields_re = "(?:" + "|".join(re.escape(x) for x in sorted(fields, key=len, reverse=True)) + ")"
    word = r"[\w.+\-]+"
    # Look up one or more explicit keys in request order. Do not coerce codes to numbers.
    key_query = re.fullmatch(
        rf"({fields_re})\s+({word}(?:,\s*{word})*)의\s+({fields_re})(?:을|를|만)?"
        r"(?:\s*(?:앞의 0까지 보존해 |질문 순서대로 |(?:다섯 |[0-9]+)자리(?:로만|로) |그대로 )*"
        r"(?:적으세요|답하세요|알려줘|조회))?"
        r"(?:\.\s*(?:[0-9]+자리 표기를 유지하고 쉼표로만 구분하세요|정확한 행이 없으면 없음 이라고만 적으세요))?", q)
    if key_query:
        col, keys, value = key_query.groups()
        return dict(op="lookup", value=value, keys=[col, [k.strip() for k in keys.split(",")]],
                    absent="없음" if "없으면 없음" in q else "")
    latest = re.fullmatch(rf"같은 ({fields_re})가 있으면 더 아래 행이 최종 정정 내용입니다\. "
                          rf"({word})의 최종 ({fields_re})만 적으세요(?:\. ‘[^’]+’도 포함합니다)?", q)
    if latest:
        col, key, value = latest.groups()
        return dict(op="lookup", value=value, keys=[col, [key]], last=True)
    # Explicit date boundaries, with UTC converted before the calendar comparison.
    if "금액원" in fields and "금액" not in fields:
        q = q.replace("금액 합계", "금액원 합계")
    day = re.fullmatch(rf"KST 기준 (\d{{4}})년 (\d{{1,2}})월 (\d{{1,2}})일 하루에 속하는 "
                       rf"(?:거래 )?({fields_re})(?:원)? 합계를 원 단위로 구하세요(?:\. 쉼표 없이 숫자만 적으세요)?", q)
    if day:
        y, m, d, value = day.groups()
        time_cols = [f for f in fields if f.endswith("UTC")]
        if len(time_cols) != 1:
            raise ValueError(MESSAGE)
        return dict(value=value, kst=[time_cols[0], date(int(y), int(m), int(d)).isoformat()])
    net = re.fullmatch(rf"(\d+)월 (\d+)일부터 (?:(\d+)월 )?(\d+)일까지 양 끝 날짜를 포함해 "
                       rf"({word}) ({fields_re})의 순({word}) ({fields_re})을 구하세요\. "
                       rf"\7에서 ({word})을 빼고 ({word})은 제외하세요(?:\. 숫자만 적으세요)?", q)
    if net:
        m, d, m2, d2, place, field, add, value, sub, skip = net.groups()
        if not {"일자", "구분"} <= set(fields):
            raise ValueError(MESSAGE)
        return dict(value=value, filters=[[field, "=", place]],
                    period=["일자", f"{int(m):02}-{int(d):02}", f"{int(m2 or m):02}-{int(d2):02}"],
                    net=["구분", add, sub, skip])
    # Require an unambiguous column for shorthand such as '부품123 중 상태가 긴급인 ...'.
    short = re.fullmatch(rf"({word}) 중 ({fields_re})가 ({word})인 행만 골라 ({fields_re})을 더하세요"
                         r"(?:\. 앞의 0 없이 합계 정수만 답하세요)?", q)
    if short:
        key, col, val, value = short.groups()
        keys = [f for f in fields if f.endswith("번호") and key.startswith(f[:-2]) and len(f) > 2]
        if len(keys) != 1:
            raise ValueError(MESSAGE)
        return dict(value=value, filters=[[keys[0], "=", key], [col, "=", val]], padded=True)
    q = re.sub(r"\. (?:쉼표 없이 )?숫자만 (?:적으세요|답하세요)$", "", q)
    q = re.sub(r"(?:을|를)?\s*(?:숫자로만 |숫자만 |원 단위로 )?(?:적으세요|구하세요|답하세요|알려줘|알려 줘|계산해 줘|계산해줘)$", "", q).strip()
    missing = q.endswith("은 얼마인가요? 빈칸과 붙임표는 결측이며 0은 유효합니다")
    if missing:
        q = q.split("은 얼마인가요?")[0]
    lookup = re.search(rf"({fields_re}) 번호를 네 자리 그대로$", q)
    agg = re.search(rf"({fields_re})(?:의|을|를)?\s*({'|'.join(OPS)})(?:은|는|을|를)?$", q)
    if lookup:
        op, value, prefix = "lookup", lookup[1], q[:lookup.start()]
    elif agg:
        op, value, prefix = OPS[agg[2]], agg[1], q[:agg.start()]
    else:
        raise ValueError(MESSAGE)
    prefix = prefix.strip()
    if re.search(r"또는|아닌|제외|아니고|혹은|이거나|이면서|지난달|이번달|작년|전월", prefix):
        raise ValueError(MESSAGE)
    group = next((m for m in re.finditer(rf"(?<!\S)({fields_re})별(?:로)?(?=\s|$)", prefix)
                  if not prefix[:m.start()].rstrip().endswith(("=", ":"))), None)
    if group:
        prefix = (prefix[:group.start()] + " " + prefix[group.end():]).strip()
    filters = []
    if prefix not in ("", "전체", "모든", "전체 주문의"):
        ending = r"(?:행의|주문의|행만|센서의|행|주문|것만)"
        pieces = re.split(r"\s*(이고,?\s+|이며,?\s+|그리고\s+|,|&&|및\s+|\s+AND\s+)\s*", prefix)
        for index in range(0, len(pieces), 2):
            piece = pieces[index].strip()
            connector = pieces[index + 1].strip() if index + 1 < len(pieces) else ""
            # 등호 뒤의 '일반인', '은행' 등은 조사나 문장 끝 표현을 떼지 않는다.
            literal = re.fullmatch(rf"""({fields_re})(?: 문자열)?\s*[:=]\s*(['"]?)({word})\2"""
                                   rf"(?:인|한|과 정확히 같은|만)?(?:\s+{ending})?", piece)
            if literal:
                filters.append([literal[1], "=", literal[3]])
                continue
            if not connector:
                piece = re.sub(ending + "$", "", piece).strip()
            # '일반인이고' already has a copula. Removing another '인' changes
            # the actual category. Quoted values are always literal.
            tail = "" if connector in ("이고", "이며", "이고,", "이며,") else r"(인|한|과 정확히 같은|만)?"
            match = re.fullmatch(rf"""({fields_re})(?: 문자열)?\s*(?:이|가|은|는|을|를)\s*(['"]?)({word}?)\2{tail}""", piece)
            reverse = re.fullmatch(rf"['\"]?({word})['\"]?\s+({fields_re})(?:인|만|의)?", piece)
            compare = re.fullmatch(rf"({fields_re})(?:이|가)?\s*([+-]?\d+(?:\.\d+)?)\s*(이상|이하|초과|미만)", piece)
            if compare:
                filters.append([compare[1], {"이상": ">=", "이하": "<=", "초과": ">", "미만": "<"}[compare[3]], compare[2]])
            elif match:
                condition = [match[1], "=", match[3]]
                if connector and tail and not match[2] and match[4] in ("인", "한", "만"):
                    # A comma or AND does not tell us whether the ending
                    # belongs to the label. Check both spellings in the CSV.
                    alternatives.append((fields.index(match[1]), condition, match[3] + match[4]))
                filters.append(condition)
            elif reverse:
                filters.append([reverse[2], "=", reverse[1]])
            else:
                raise ValueError(MESSAGE)
    return dict(op=op, value=value, group=group[1] if group else None, filters=filters, missing=["", "-"] if missing else [""])


def _describe(fields, rows):
    stats = [None if IDENTIFIER.search(f) else Stats() for f in fields]
    total = 0
    for line, row in rows:
        total += 1
        for i, cell in enumerate(row):
            if stats[i] is None:
                continue
            try:
                cell = cell.strip()
                stats[i].add(_number(cell) if cell else None, line)
            except ValueError:
                stats[i] = None
    groups = [s.result(fields[i]) for i, s in enumerate(stats) if s and s.count]
    if not groups:
        raise ValueError("일관된 숫자 열이 없습니다.")
    desc = [f"표 전체 {total}행 기준 · 조건 미적용 · 공란 제외 · 평균은 소수점 여섯 자리까지 반올림"]
    for g in groups[:10]:
        desc.append(f"{g['key']}({fields.index(g['key'])+1}열) · {g['count']}개 · 합계 {g['sum']} · "
                    f"평균 {g['avg']} · 최솟값 {g['min']} · 최댓값 {g['max']}")
    return dict(status="ok", selected=total, total=total, value="", groups=groups,
                summary="\n".join(desc), evidence=[])


def _join(fields, rows, other, key, cancel, delimiter, offset=0):
    """Many-to-one equijoin. Duplicate/missing dimension keys must never multiply totals."""
    dims, records = _table(other, delimiter, cancel, offset)
    left, right = fields.index(key), dims.index(key)
    if set(fields) & set(dims) != {key}:
        raise ValueError("연결 키 외에 중복 열 이름이 있습니다.")
    index = {}
    for line, row in records:
        k = row.pop(right).strip()
        if not k or k in index:
            raise ValueError(f"참조 표 {line}행에 중복 또는 빈 키가 있습니다.")
        if len(index) >= 150000:
            raise ValueError("참조 표의 키는 최대 150,000개입니다.")
        index[k] = (line, row)
    dims.pop(right)

    def joined():
        for line, row in rows:
            k = row[left].strip()
            if k not in index:
                raise ValueError(f"{line}행에 대응하는 참조 키가 없습니다.")
            ref, extra = index[k]
            yield f"{line}↔{ref}", row + extra
    return fields + dims, joined()


def _run(fields, rows, plan):
    allowed = {"op", "value", "group", "filters", "period", "kst", "net", "multiply",
               "missing", "keys", "absent", "last", "padded"}
    if not isinstance(plan, dict) or plan.keys() - allowed:
        raise ValueError(MESSAGE)
    op = plan.get("op", "sum")
    if op == "describe" and len(plan) == 1:
        return _describe(fields, rows)
    if op not in {*OPS.values(), "lookup"}:
        raise ValueError(MESSAGE)
    col = fields.index
    value = col(plan["value"])
    group = col(plan["group"]) if plan.get("group") is not None else None
    factor = col(plan["multiply"]) if "multiply" in plan else None
    if op != "lookup" and op != "count" and any(IDENTIFIER.search(fields[i]) for i in (value, factor) if i is not None):
        raise ValueError("식별자는 수치 집계 대신 조회로 확인하세요.")
    filters = []
    labels = []
    for name, sign, target in plan.get("filters", []):
        if not isinstance(target, str) or len(target) > 512 or len(filters) >= 16:
            raise ValueError(MESSAGE)
        i = col(name)
        if sign in ("=", "!="):
            test = operator.eq if sign == "=" else operator.ne
        elif sign in COMPARE and not IDENTIFIER.search(name):
            test = COMPARE[sign]
            target = _number(target)
        else:
            raise ValueError(MESSAGE)
        filters.append((i, test, target))
        labels.append(f"{name}{sign}{target}")
    period = plan.get("period")
    if period is not None:
        field, start, end = period
        date_col = col(field)
        fmt = "%Y-%m-%d" if len(start) == 10 else "%m-%d"
        def calendar(s):
            return datetime.strptime(s, fmt) if fmt.startswith("%Y") else datetime.strptime("2000-" + s, "%Y-%m-%d")
        begin, stop = calendar(start), calendar(end)
        if begin > stop:
            raise ValueError("기간이 거꾸로 지정되었습니다.")
        labels.append(f"{field} {start}~{end} 양 끝 포함")
    if "kst" in plan:
        field, day = plan["kst"]
        clock = col(field)
        wanted = date.fromisoformat(day)
        labels.append(f"{field} → KST {day}")
    if "net" in plan:
        field, plus, minus, skip = plan["net"]
        direction = col(field)
        if len({plus, minus, skip}) != 3:
            raise ValueError(MESSAGE)
        labels.append(f"{plus} − {minus}, {skip} 제외")
    keys = None
    if "keys" in plan:
        key_col, keys = plan["keys"]
        key_index = col(key_col)
        if (op != "lookup" or not isinstance(keys, list) or not 1 <= len(keys) <= 100 or
                not all(isinstance(k, str) and k for k in keys) or len(set(keys)) != len(keys)):
            raise ValueError(MESSAGE)
        requested = set(keys)
        labels.append(f"{key_col} 일치")
    if (op == "lookup" and (group is not None or factor is not None or "net" in plan)
            or keys is None and ("last" in plan or "absent" in plan)):
        raise ValueError(MESSAGE)
    missing = plan.get("missing", [""])
    if not isinstance(missing, list) or not all(isinstance(x, str) for x in missing):
        raise ValueError(MESSAGE)
    totals, hits, evidence = {}, {}, []
    total = selected = 0
    used = {value, group, factor, *(i for i, _, _ in filters)}
    if keys is not None:
        used.add(key_index)
    if period is not None:
        used.add(date_col)
    if "kst" in plan:
        used.add(clock)
    if "net" in plan:
        used.add(direction)
    used.discard(None)
    for line, row in rows:
        if any(row[i] in ("[수식 미계산]", "[셀 오류]") for i in used):
            raise ValueError(f"{line}행의 계산 대상 또는 조건 열에 수식이나 셀 오류가 있습니다.")
        total += 1
        if keys is not None and row[key_index].strip() not in requested:
            continue
        if not all(test(_number(row[i].strip()) if isinstance(t, Decimal) else row[i].strip(), t)
                   for i, test, t in filters):
            continue
        if period is not None and not begin <= calendar(row[date_col].strip()) <= stop:
            continue
        if "kst" in plan:
            stamp = datetime.fromisoformat(row[clock].strip())
            if stamp.tzinfo is not None and stamp.utcoffset() != timedelta(0):
                raise ValueError("UTC 시각을 확인하세요.")
            if (stamp + timedelta(hours=9)).date() != wanted:
                continue
        sign = 1
        if "net" in plan:
            tag = row[direction].strip()
            if tag == skip:
                continue
            if tag not in (plus, minus):
                raise ValueError("처리 방법이 정해지지 않은 구분이 있습니다.")
            sign = 1 if tag == plus else -1
        selected += 1
        if op == "lookup":
            k = row[key_index].strip() if keys else ""
            if k in hits and plan.get("last") is not True:
                raise ValueError("조회 키가 중복됩니다. 선택 조건을 추가하세요.")
            hits[k] = (row[value], line)
            continue
        bucket = row[group].strip() if group is not None else "전체"
        if len(bucket) > 512 or bucket not in totals and len(totals) >= 2000:
            raise ValueError("그룹은 최대 2,000개, 이름은 최대 512자입니다.")
        raw = row[value].strip()
        if raw in missing:
            number = None
        elif op == "count":
            number = Decimal(1)
        else:
            if plan.get("padded") is True and re.fullmatch(r"[0-9]+", raw):
                raw = raw.lstrip("0") or "0"
            number = sign * _number(raw)
            if factor is not None:
                number *= _number(row[factor].strip())
        if bucket not in totals:
            totals[bucket] = Stats()
        totals[bucket].add(number, line)
        if len(evidence) < 12:
            evidence.append(dict(line=line, cells=[s[:120] for s in row[:12]]))
    scope = " · ".join(labels) or "조건 미적용"
    if op == "lookup":
        seq = keys or [""]
        if set(seq) != set(hits) and not (len(seq) == 1 and not hits and plan.get("absent") == "없음"):
            raise ValueError("조회 조건에 맞는 행이 없습니다.")
        answer = ",".join(hits[k][0] for k in seq) if hits else "없음"
        evidence = [dict(line=hits[k][1], key=k, value=hits[k][0]) for k in seq if k in hits]
        info = [f"표 {total}행 중 {len(hits)}행 선택 · {scope}", f"{fields[value]} 조회 {answer}"]
        groups = []
        selected = len(hits)
    else:
        if not totals:
            raise ValueError("조건에 일치하는 행이 없습니다.")
        groups = [s.result(k) for k, s in totals.items()]
        answer = groups[0][op] if group is None else ""
        label = fields[value] + (" × " + fields[factor] if factor is not None else "")
        info = [f"표 {total}행 중 {selected}행 선택 · {scope}" + (f" · {fields[group]}별" if group is not None else "")]
        for g in groups[:30]:
            name = g["key"] + " · " if group is not None else ""
            if op == "count":
                info.append(f"{name}{label} · 건수 {g['count']} · 결측 {g['missing']}개 · 근거 행 {', '.join(map(str, g['lines']))}")
                continue
            info.append(f"{name}{label} · {g['count']}개 · 합계 {g['sum']} · 평균 {g['avg']} · "
                        f"최솟값 {g['min']} · 최댓값 {g['max']} · 결측 {g['missing']}개 · "
                        f"근거 행 {', '.join(map(str, g['lines']))}")
        if len(groups) > 30:
            info.append(f"총 {len(groups)}개 그룹 중 앞 30개만 표시했습니다.")
    for item in evidence[:6]:
        cells = item.get("cells") or [item["key"], item["value"]]
        info.append(f"원문 {item['line']}행 · " + " | ".join(" ".join(c.split())[:120] for c in cells))
    return dict(status="ok", value=str(answer), selected=selected, total=total, groups=groups,
                evidence=evidence, summary="\n".join(info), plan=plan)


def _embedded(text, question, delimiter, cancel):
    """Read a labelled dimension table followed by a transaction table, retaining line numbers."""
    lines = text.splitlines(keepends=True)
    labels = [i for i, line in enumerate(lines) if re.fullmatch(r"[\w ]{1,64}표", line.strip())]
    if len(labels) != 2 or labels[0] != 0:
        raise ValueError(MESSAGE)
    second = labels[1]
    fields, rows = _table("".join(lines[second+1:]), delimiter, cancel, second+1)
    m = re.fullmatch(
        r"두 표를 (\w+?)(?:으)?로 연결해 (\w+?)(?:이|가) (\w+?)된 (\w+)의 (\w+) 합계를 구하세요\. "
        r"\5(?:은|는) (\w+?)(?:과|와) (\w+)의 곱입니다\.(?: 원 단위로 쉼표 없이 숫자만 적으세요\.)?",
        question.strip())
    if not m:
        raise ValueError(MESSAGE)
    key, action, status, category, _, left, right = m.groups()
    if not lines[second].strip().startswith(action):
        raise ValueError(MESSAGE)
    fields, rows = _join(fields, rows, "".join(lines[1:second]), key, cancel, delimiter, 1)
    if right not in fields and right+"원" in fields:
        right += "원"
    return fields, rows, dict(value=left, multiply=right, filters=[["상태", "=", status], ["분류", "=", category]])


def query(text, question="", *, delimiter=",", plan=None, cancel=None, reference=None, join_key=None):
    """선택한 표만 읽습니다. reference는 선택한 두 번째 표의 텍스트이며 경로가 아닙니다."""
    _check(cancel)
    try:
        first, _, rest = text.partition("\n")
        if plan is None and reference is None and first.strip().endswith("표") and delimiter not in first:
            fields, rows, plan = _embedded(text, question, delimiter, cancel)
        elif (plan is None and reference is None and "KST" in first and "UTC" in first and
              question.startswith("KST 기준 ") and delimiter not in first):
            fields, rows = _table(rest, delimiter, cancel, 1)
        else:
            fields, rows = _table(text, delimiter, cancel)
        if reference is not None or join_key is not None:
            if not isinstance(reference, str) or not isinstance(join_key, str) or not plan:
                raise ValueError(MESSAGE)
            fields, rows = _join(fields, rows, reference, join_key, cancel, delimiter)
        if plan is None:
            alternatives = []
            plan = _parse(fields, question, alternatives)
            if alternatives:
                # One bounded pass, retaining at most two values per filter.
                if len(plan["filters"]) > 16:
                    raise ValueError(MESSAGE)
                seen = [set() for _ in alternatives]
                for _, row in rows:
                    for matches, (column, condition, full) in zip(seen, alternatives):
                        cell = row[column].strip()
                        if cell in (condition[2], full):
                            matches.add(cell)
                            if len(matches) > 1:
                                raise ValueError("조건이 모호합니다. 등호 또는 따옴표로 값을 지정해 주세요.")
                for matches, (_, condition, full) in zip(seen, alternatives):
                    if full in matches:
                        condition[2] = full
                fields, rows = _table(text, delimiter, cancel)
        with localcontext() as ctx:
            ctx.prec = 320
            return _run(fields, rows, plan)
    except (csv.Error, ValueError, TypeError, KeyError, OverflowError, IndexError) as exc:
        reason = str(exc) if isinstance(exc, ValueError) and str(exc).endswith(("요.", "다.")) else MESSAGE
        return dict(status="unsupported", selected=0, total=None, groups=[], evidence=[], value="",
                    summary=f"표 계산을 생략했습니다. {reason}")


def export_csv(result):
    """Export only successful aggregates. Neutralize spreadsheet formulas in group labels."""
    if result.get("status") != "ok" or not result["groups"]:
        raise ValueError("내보낼 집계가 없습니다.")
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(["그룹", "숫자수", "결측", "합계", "평균", "최솟값", "최댓값", "근거 행"])
    for g in result["groups"]:
        key = g["key"]
        if key.lstrip().startswith(("=", "+", "-", "@")) or key.startswith(("\t", "\r", "\n")):
            key = "'" + key
        writer.writerow([key, g["count"], g["missing"], g["sum"], g["avg"], g["min"], g["max"],
                         ", ".join(map(str, g["lines"]))])
    return output.getvalue()
