"""Docling PDF 표의 원래 순서와 셀 위치를 확인한 뒤 Markdown에 문맥을 덧붙인다."""
from __future__ import annotations

from dataclasses import dataclass, replace
import html
import re

_LIMIT = 8 * 1024**2  # integrations.Integrations._worker와 같은 UTF-8 한도
_UNIT_LABEL = re.compile(r"(?<!\w)(?:단위|units?)\s*[:：]", re.I)
_UNIT = re.compile(_UNIT_LABEL.pattern + r"\s*([^\n)\]）]+)", re.I)
_CONT = re.compile(r"(?:\s+|[(（\[])\s*(?:계속|이어짐|continued|cont\.)\s*[)）\]]?$", re.I)
_NUMBER = re.compile(r"^(?:표|table)\s*\d+\b", re.I)


@dataclass(frozen=True)
class Table:
    number: int
    pages: tuple[int, ...]
    title: str
    unit: str
    footnotes: tuple[str, ...]
    rows: tuple[tuple[str, ...], ...]
    merges: tuple[str, ...]
    headers: tuple[tuple[str, ...], ...]
    parent: str
    source: int  # 머리글을 처음 확인한 쪽
    inherited: bool = False


def _refs(refs, doc):
    texts = tuple(ref.resolve(doc).text for ref in refs)
    if not all(isinstance(text, str) for text in texts):
        raise ValueError("표 주석을 읽을 수 없습니다.")
    return texts


def _table(doc, item, index):
    data = item.data
    height, width = data.num_rows, data.num_cols
    if (type(height) is not int or type(width) is not int or not 0 < width <= 256
            or height < 1 or height * width > 200_000 or len(data.table_cells) > height * width):
        raise ValueError("표 크기를 확인할 수 없습니다.")
    pages = tuple(dict.fromkeys(p.page_no for p in item.prov))
    if not pages or any(type(p) is not int or not 1 <= p <= 250 for p in pages):
        raise ValueError("쪽 번호를 확인할 수 없습니다.")

    # Docling의 끝 오프셋은 범위에서 제외된다. 병합 영역을 계산 전에 검증한다.
    grid = [[None] * width for _ in range(height)]
    titles, merges = set(), []
    for cell in data.table_cells:
        r, end = cell.start_row_offset_idx, cell.end_row_offset_idx
        c, stop = cell.start_col_offset_idx, cell.end_col_offset_idx
        if (any(type(n) is not int for n in (r, end, c, stop)) or not 0 <= r < end <= height
                or not 0 <= c < stop <= width or not isinstance(cell.text, str)):
            raise ValueError("셀 범위를 확인할 수 없습니다.")
        if end > r + 1 or stop > c + 1:
            merges.append(f"R{r+1}C{c+1}:R{end}C{stop}")
        for y in range(r, end):
            if cell.column_header is True:
                titles.add(y)
            for x in range(c, stop):
                if grid[y][x] is not None:
                    raise ValueError("셀 범위가 겹칩니다.")
                grid[y][x] = cell.text
    rows = tuple(tuple(value or "" for value in row) for row in grid)
    count = 0
    while count in titles:
        count += 1
    caption = getattr(item, "caption_text", None)
    title = caption(doc) if callable(caption) else " ".join(_refs(getattr(item, "captions", ()), doc))
    notes = _refs(getattr(item, "footnotes", ()), doc)
    unit = ""
    match = _UNIT.search(title)
    if match:
        unit = match[1].strip()
        if not unit or _UNIT_LABEL.search(title, match.start() + 1):
            raise ValueError("표 제목의 단위를 확인할 수 없습니다.")
        title = (title[:match.start()].rstrip(" (（[") + " " + title[match.end():].lstrip(")）]")).strip()
    parent = getattr(getattr(item, "parent", None), "cref", "")
    return Table(index, pages, " ".join(title.split()), unit, notes, rows, tuple(merges),
                 rows[:count], parent, pages[0])


def _continue(prev, current):
    # 열 수나 쪽 순서만으로는 연결하지 않는다. 표 번호와 재등장한 머리글,
    # 또는 동일 제목과 명시적 계속 표시가 있어야 한다.
    if (prev is None or len(prev.pages) != 1 or current.pages != (prev.pages[0] + 1,)
            or not prev.headers or not any(s.strip() for row in prev.headers for s in row)
            or prev.parent != current.parent
            or len(prev.rows[0]) != len(current.rows[0])
            or (current.unit and prev.unit and current.unit != prev.unit)):
        return current
    title = _CONT.sub("", current.title).strip()
    repeated = current.rows[:len(prev.headers)] == prev.headers
    if (not title or title != prev.title or (current.headers and current.headers != prev.headers)
            or (title == current.title and not (_NUMBER.match(title) and repeated))):
        return current
    return replace(current, title=title, unit=current.unit or prev.unit,
                   headers=prev.headers, source=prev.source, inherited=not repeated)


def _adjacent_unit(markers, item, table):
    """단위 표시가 없으면 빈 문자열, 어느 표의 단위인지 불분명하면 None."""
    unit = ""
    for marker, text in markers:
        owner = getattr(getattr(marker, "parent", None), "cref", "")
        prov = getattr(marker, "prov", None)
        if owner and owner not in (table.parent, getattr(item, "self_ref", None)):
            return None
        if not prov or any(type(getattr(p, "page_no", None)) is not int
                           or table.pages != (p.page_no,) for p in prov):
            return None
        if text is None:
            # 단위와 표 사이에는 해당 표의 제목만 허용한다.
            caption = getattr(marker, "text", "") or ""
            if not table.title or " ".join(caption.split()) != table.title:
                return None
            continue
        match = _UNIT.fullmatch(text)
        value = match[1].strip() if match else ""
        if not value or _UNIT_LABEL.search(value) or (unit and unit != value):
            return None
        unit = value
    return unit


def extract_tables(doc):
    """본문·장 구분을 넘어서거나 잘못 읽힌 표를 건너뛰어 연결하지 않는다."""
    iterate = getattr(doc, "iterate_items", None)
    items = iterate() if callable(iterate) else ((table, 0) for table in doc.tables)
    known = {id(table) for table in doc.tables}
    tables = []
    previous = None
    markers = []
    remaining = 200_000
    for item, _level in items:
        if id(item) not in known:
            label = getattr(item, "label", "")
            if label in ("footnote", "page_header", "page_footer"):
                continue
            # Docling은 독립 단위를 본문 또는 캡션으로 분류한다.
            text = (getattr(item, "text", "") or "").strip().strip(" \t()（）[]")
            if _UNIT_LABEL.match(text):
                markers.append((item, text))
            elif label == "caption" and markers:
                markers.append((item, None))
            elif label != "caption":
                previous = None
                markers.clear()
            continue
        try:
            table = _table(doc, item, len(tables) + 1)
            unit = _adjacent_unit(markers, item, table)
            if unit is None:
                previous = None
            elif unit:
                if table.unit and table.unit != unit:
                    raise ValueError("표에 표시된 단위가 다릅니다.")
                table = replace(table, unit=unit)
            remaining -= len(table.rows) * len(table.rows[0])
            previous = _continue(previous, table)
        except (AttributeError, IndexError, KeyError, ValueError, TypeError):
            # 순번만 남겨 다음 표의 쪽 정보가 잘못된 블록에 붙지 않게 한다.
            previous = None
        if remaining < 0:
            raise ValueError("표가 너무 큽니다.")
        tables.append(previous)
        markers.clear()
    return tables


def _plain(value):
    # 머리글을 다시 표시할 때 원문 링크, 태그, 추가 행을 만들지 않는다.
    text = html.escape(" ".join(value.split()), quote=False)
    return re.sub(r"([\\|\[\]*_~\x60])", r"\\\1", text)


def _context(table):
    parts = [", ".join(f"{p}쪽" for p in table.pages), f"표 #{table.number}"]
    if table.title:
        parts.append(_plain(table.title))
    if table.unit:
        parts.append("단위 " + _plain(table.unit))
    if table.source != table.pages[0]:
        parts.append(f"{table.source}쪽에서 계속")
    if table.merges:
        parts.append("병합 " + ", ".join(table.merges))
    if table.footnotes:
        parts.append("각주 " + " / ".join(map(_plain, table.footnotes)))
    return " · ".join(parts) + "\n\n"


def _matches(lines, table):
    if len(lines) != len(table.rows) + 1 or lines[1].count("|") != len(table.rows[0]) + 1:
        return False
    for i, row in enumerate(table.rows):
        raw = lines[i + (i > 0)].strip()[1:-1]
        cells = re.split(r"(?<!\\)\|", raw)
        if len(cells) != len(row):
            return False
        for text, original in zip(cells, row):
            text = text.replace(r"\|", "|")
            if "\n" in original:
                text = re.sub(r"<br\s*/?>", " ", text, flags=re.I)
            if " ".join(text.split()) != " ".join(original.split()):
                return False
    return True


def _annotate(markdown, tables):
    # Markdown 전체를 재조립하지 않는다. 원문 셀과 일치한 표에만 삽입한다.
    lines = markdown.splitlines(keepends=True)
    blocks = []
    start = None
    for i in range(len(lines) + 1):
        line = lines[i] if i < len(lines) else ""
        if line.strip().startswith("|") and line.strip().endswith("|"):
            if start is None:
                start = i
        elif start is not None:
            if i - start >= 2 and re.fullmatch(r"\|(?:\s*:?-+:?\s*\|)+", lines[start+1].strip()):
                blocks.append((start, i))
            start = None
    if len(blocks) != len(tables):
        return markdown
    size = len(markdown.encode("utf-8"))
    previous_matched = False
    for (start, stop), table in zip(blocks, tables):
        if (table is None or (table.source != table.pages[0] and not previous_matched)
                or not _matches(lines[start:stop], table)):
            previous_matched = False
            continue
        previous_matched = True
        context = _context(table)
        if table.inherited:
            # Docling이 머리글 없는 첫 자료 행을 Markdown 머리글로 출력한 경우
            # 구분선만 옮긴다. 첫 행의 부호, 선행 0, 각주와 본문을 그대로 둔다.
            columns = [" / ".join(dict.fromkeys(filter(None, col))) for col in zip(*table.headers)]
            context += "| " + " | ".join(map(_plain, columns)) + " |\n" + lines[start+1].rstrip("\r\n") + "\n"
            lines[start+1] = ""
        size += len(context.encode("utf-8"))
        if size > _LIMIT:
            return markdown
        lines[start] = context + lines[start]
    return "".join(lines)


def export_markdown(doc):
    """구조가 불명확하면 기존 Docling 변환 결과를 그대로 반환한다."""
    try:
        tables = extract_tables(doc)
    except (AttributeError, IndexError, KeyError, ValueError, TypeError):
        tables = []
    markdown = doc.export_to_markdown()
    if not tables or len(markdown) > _LIMIT:
        return markdown
    return _annotate(markdown, tables)
