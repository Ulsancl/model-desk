"""Read-only, offline conversion of explicitly selected XLSX, CSV and TSV inputs.

Only worksheet XML, shared strings and number formats are read. No Excel process,
formulas, macros, external relationships, hyperlinks or embedded objects are run.
"""
from __future__ import annotations

import csv
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
import io
from pathlib import Path
import re
import stat
import xml.etree.ElementTree as ET
from zipfile import BadZipFile, ZipFile, ZIP_DEFLATED, ZIP_STORED

LIMIT = 8 * 1024**2
MAX_EXPANDED = 48 * 1024**2
MAX_ROWS, MAX_COLS = 150000, 128
FORMULA = "[수식 미계산]"
ERROR = "[셀 오류]"
_MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_CELL = re.compile(r"([A-Z]{1,3})([1-9][0-9]{0,5})")


def _check(cancel):
    if cancel is not None and cancel.is_set():
        raise InterruptedError("표 가져오기를 중지했습니다.")


def _xml(book, name):
    info = book.getinfo(name)
    if info.file_size > 24 * 1024**2:
        raise ValueError("개별 XML이 24 MiB를 초과합니다.")
    raw = book.read(info)
    if b"\0" in raw or re.search(rb"<!\s*(?:DOCTYPE|ENTITY)", raw, re.I):
        raise ValueError("외부 선언 및 엔터티를 포함하는 XML은 지원하지 않습니다.")
    # Reject non-UTF-8 encodings before any XML parsing.
    return raw.decode("utf-8-sig")


def _text(el):
    if el is None:
        return ""
    return "".join(n.text or "" for child in el for n in
                   ([child] if child.tag == _MAIN + "t" else child.findall(_MAIN + "t") if child.tag == _MAIN + "r" else []))


def _formats(book):
    if "xl/styles.xml" not in book.namelist():
        return {}
    styles = ET.fromstring(_xml(book, "xl/styles.xml"))
    formats = {n.get("numFmtId"): n.get("formatCode", "") for n in styles.findall(f"{_MAIN}numFmts/{_MAIN}numFmt")}
    formats.update({"14": "yyyy-mm-dd", "15": "d-mmm-yy", "16": "d-mmm", "17": "mmm-yy",
                    "22": "yyyy-mm-dd h:mm"})
    return {i: formats.get(n.get("numFmtId"), "") for i, n in
            enumerate(styles.findall(f"{_MAIN}cellXfs/{_MAIN}xf"))}


def _excel_date(value, epoch1904, has_time):
    try:
        serial = Decimal(value)
        if not serial.is_finite() or not 0 <= serial < 3000000 or abs(serial.as_tuple().exponent) > 128:
            return ERROR
        whole = int(serial)
        if not epoch1904 and whole == 60:  # Excel's fictitious 1900-02-29.
            return ERROR
        origin = date(1904, 1, 1) if epoch1904 else date(1899, 12, 31)
        delta = whole if epoch1904 or whole < 60 else whole - 1
        day = origin + timedelta(days=delta)
        if not has_time and serial == whole:
            return day.isoformat()
        seconds = round((serial - whole) * 86400)
        if seconds == 86400:
            day += timedelta(days=1)
            seconds = 0
        return f"{day.isoformat()} {seconds//3600:02}:{seconds//60%60:02}:{seconds%60:02}"
    except (InvalidOperation, ValueError, OverflowError):
        return ERROR


def _cell(cell, strings, styles, epoch1904):
    if cell.find(_MAIN + "f") is not None:
        return FORMULA
    value = cell.findtext(_MAIN + "v", "")
    typ = cell.get("t", "n")
    if typ == "s":
        if not value.isdecimal() or int(value) >= len(strings):
            raise ValueError("공유 문자열 번호가 잘못되었습니다.")
        return strings[int(value)]
    if typ == "inlineStr":
        return _text(cell.find(_MAIN + "is"))
    if typ == "e":
        return ERROR
    if typ == "b":
        return {"0": "FALSE", "1": "TRUE"}[value]
    if typ not in ("n", "str", "d"):
        raise ValueError("지원하지 않는 셀 형식입니다.")
    if typ == "n" and value:
        fmt = styles.get(int(cell.get("s", "0")), "").split(";")[0]
        if re.fullmatch(r"0{2,64}", fmt):
            if value.isdecimal():
                return value.zfill(len(fmt))
            # 12.0, 1.2E1 등 정수인 저장값만 복원한다. 큰 지수는 정수로 펼치지 않는다.
            if len(value) <= 96 and re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[Ee][+-]?[0-9]+)?", value):
                try:
                    number = Decimal(value)
                except InvalidOperation:
                    return value
                if number.is_finite() and number.adjusted() < 64 and number == number.to_integral_value():
                    sign = "-" if number < 0 else ""
                    return sign + str(abs(int(number))).zfill(len(fmt))
        date_fmt = re.sub(r'"[^"]*"|\[[^\]]*\]', '', fmt).lower()
        if "m" in date_fmt and ("y" in date_fmt or "d" in date_fmt):
            return _excel_date(value, epoch1904, "h" in date_fmt or "s" in date_fmt)
    return value


def _sheet(book, member, sheet, title, shared, styles, epoch1904, cancel, remaining):
    text = _xml(book, member)
    # Keep physical TSV line numbers aligned with Excel row numbers. Cells with
    # internal line breaks are displayed as literal escapes, not extra rows.
    records, width, last, formula_count, errors, chars, multiline = [], 0, 0, 0, 0, 0, False
    for _, row in ET.iterparse(io.StringIO(text), events=("end",)):
        if row.tag != _MAIN + "row":
            continue
        _check(cancel)
        pos = int(row.get("r", last + 1))
        if not last < pos <= MAX_ROWS:
            raise ValueError("원문 행 번호 또는 15만 행 한도를 확인하세요.")
        last = pos
        values = {}
        for cell in row.findall(_MAIN + "c"):
            match = _CELL.fullmatch(cell.get("r", ""))
            if not match or int(match[2]) != pos:
                raise ValueError("셀 주소가 행 번호와 일치하지 않습니다.")
            index = 0
            for letter in match[1]:
                index = index * 26 + ord(letter) - 64
            if index > MAX_COLS or index in values:
                raise ValueError("중복 셀 또는 최대 128열 한도를 확인하세요.")
            raw = _cell(cell, shared, styles, epoch1904)
            if "\r" in raw or "\n" in raw:
                multiline = True
                raw = raw.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\\n")
            formula_count += int(raw == FORMULA)
            errors += int(raw == ERROR)
            chars += len(raw) + 1
            if len(raw) > 65536 or chars > remaining:
                raise ValueError("셀 또는 변환 결과가 한도를 넘었습니다.")
            values[index] = raw
            if raw:
                width = max(width, index)
        if any(values.values()):
            records.append((pos, values))
        row.clear()
    if not records:
        return None
    out = io.StringIO(newline="")
    writer = csv.writer(out, delimiter="\t", lineterminator="\n")
    prev = 0
    for pos, values in records:
        _check(cancel)
        out.write("\n" * (pos - prev - 1))
        writer.writerow([values.get(i, "") for i in range(1, width + 1)])
        if out.tell() > remaining:
            raise ValueError("변환 결과는 전체 8 MiB 이하여야 합니다.")
        prev = pos
    body = out.getvalue()
    warnings = []
    if formula_count:
        warnings.append(f"수식 {formula_count}개를 계산하지 않고 표시했습니다. 캐시 값도 사용하지 않습니다.")
    if errors:
        warnings.append(f"오류 셀이 {errors}개 있습니다.")
    if multiline:
        warnings.append("셀 안 줄바꿈은 원문 행 번호를 유지하기 위해 \\n으로 표시했습니다.")
    return dict(title=f"{title} · {sheet}.tsv", sheet=sheet, body=body, rows=len(records),
                formulas=formula_count, warnings=warnings)


def _xlsx(title, data, sheets, cancel):
    with ZipFile(io.BytesIO(data)) as book:
        entries = book.infolist()
        if (len(entries) > 2048 or len({e.filename.casefold() for e in entries}) != len(entries)
                or sum(e.file_size for e in entries) > MAX_EXPANDED
                or any(e.flag_bits & 1 or e.compress_type not in (ZIP_DEFLATED, ZIP_STORED) for e in entries)):
            raise ValueError("암호화, 중복 항목 또는 압축 해제 한도(48 MiB)를 확인하세요.")
        rels = ET.fromstring(_xml(book, "xl/_rels/workbook.xml.rels"))
        mapping = {}
        for rel in rels:
            if rel.get("TargetMode", "Internal") != "Internal" or not rel.get("Type", "").endswith("/worksheet"):
                continue
            target = rel.get("Target", "")
            if not re.fullmatch(r"(?:/xl/)?worksheets/[a-zA-Z0-9_.-]+\.xml", target):
                raise ValueError("통합 문서 안의 워크시트 경로만 허용합니다.")
            if rel.get("Id") in mapping:
                raise ValueError("중복 시트 참조입니다.")
            mapping[rel.get("Id")] = target.lstrip("/") if target.startswith("/") else "xl/" + target
        workbook = ET.fromstring(_xml(book, "xl/workbook.xml"))
        props = workbook.find(_MAIN + "workbookPr")
        epoch1904 = props is not None and props.get("date1904") in ("true", "1")
        tab_list = workbook.findall(f"{_MAIN}sheets/{_MAIN}sheet")
        if not 1 <= len(tab_list) <= 128:
            raise ValueError("통합 문서는 최대 128개 시트까지 지원합니다.")
        available = {}
        for tab in tab_list:
            name = tab.attrib["name"]
            if not name.isprintable() or not 1 <= len(name) <= 31 or name in available:
                raise ValueError("시트 이름을 확인하세요.")
            if tab.get("state", "visible") == "visible":
                available[name] = mapping[tab.attrib[_REL + "id"]]
        if sheets is not None and (not isinstance(sheets, (list, tuple)) or not sheets
                or not all(isinstance(s, str) and s in available for s in sheets)):
            raise ValueError("표시된 시트 이름만 선택하세요.")
        shared = []
        if "xl/sharedStrings.xml" in book.namelist():
            for _, node in ET.iterparse(io.StringIO(_xml(book, "xl/sharedStrings.xml")), events=("end",)):
                if node.tag == _MAIN + "si":
                    _check(cancel)
                    if len(shared) >= 300000:
                        raise ValueError("공유 문자열 개수가 한도를 넘었습니다.")
                    shared.append(_text(node))
                    node.clear()
        styles = _formats(book)
        output = []
        remaining = LIMIT
        for name, member in available.items():
            if sheets is not None and name not in sheets:
                continue
            _check(cancel)
            item = _sheet(book, member, name, title, shared, styles, epoch1904, cancel, remaining)
            if item is not None:
                remaining -= len(item["body"].encode("utf-8"))
                if remaining < 0:
                    raise ValueError("변환 결과는 전체 8 MiB 이하여야 합니다.")
                output.append(item)
        if not output:
            raise ValueError("표시된 시트에서 데이터를 찾지 못했습니다.")
        return output


def read_bytes(name, data, *, sheets=None, cancel=None):
    """Return one item per non-empty visible sheet. Never visit a path from the file."""
    _check(cancel)
    if not isinstance(name, str) or not name.isprintable() or not 1 <= len(name) <= 260:
        raise ValueError("파일 이름을 확인하세요.")
    title = name.replace("\\", "/").split("/")[-1]
    if not isinstance(data, bytes) or not 0 < len(data) <= LIMIT:
        raise ValueError("파일 크기는 1바이트 이상 8 MiB 이하여야 합니다.")
    suffix = Path(title).suffix.lower()
    try:
        if suffix == ".xlsx":
            return _xlsx(title, data, sheets, cancel)
        if suffix not in (".csv", ".tsv") or sheets is not None:
            raise ValueError("XLSX, CSV 또는 TSV 파일을 지정하세요.")
        try:
            body = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            body = data.decode("cp949")
        if not body.strip() or "\0" in body or len(body.encode("utf-8")) > LIMIT:
            raise ValueError("텍스트 인코딩과 변환 용량을 확인하세요.")
        count = 0
        reader = csv.reader(io.StringIO(body, newline=""), delimiter="\t" if suffix == ".tsv" else ",", strict=True)
        for row in reader:
            _check(cancel)
            if len(row) > MAX_COLS or reader.line_num > MAX_ROWS:
                raise ValueError("표는 최대 128열, 15만 행까지 지원합니다.")
            count += int(bool(row))
        return [dict(title=title, sheet=None, body=body, rows=count, formulas=0, warnings=[])]
    except (BadZipFile, ET.ParseError, UnicodeError, KeyError, csv.Error, RuntimeError, EOFError) as exc:
        raise ValueError("표의 압축, 인코딩, XML 또는 셀을 확인하세요.") from exc


def read_tables(path, *, sheets=None, cancel=None):
    """Only an explicit absolute local path may be opened. No UNC paths or redirects."""
    _check(cancel)
    if not isinstance(path, (str, Path)) or str(path).replace("\\", "/").startswith("//"):
        raise ValueError("로컬 파일의 절대 경로만 지정하세요.")
    path = Path(path)
    if not path.is_absolute() or ".." in path.parts or path.suffix.lower() not in {".xlsx", ".csv", ".tsv"}:
        raise ValueError("로컬 표 파일의 절대 경로를 확인하세요.")
    for part in [*reversed(path.parents), path]:
        info = part.lstat()
        if stat.S_ISLNK(info.st_mode) or (getattr(info, "st_file_attributes", 0) & 0x400
                and (not getattr(info, "st_reparse_tag", 0) or info.st_reparse_tag & 0x20000000)):
            raise ValueError("링크된 경로는 사용할 수 없습니다.")
    if not stat.S_ISREG(info.st_mode) or info.st_size > LIMIT:
        raise ValueError("8 MiB 이하의 일반 파일만 읽습니다.")
    with path.open("rb") as source:
        return read_bytes(path.name, source.read(LIMIT+1), sheets=sheets, cancel=cancel)
