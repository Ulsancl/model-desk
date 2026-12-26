"""Private sparse passage index. Only explicitly attached materials are searched."""
from __future__ import annotations

from collections import Counter
import hashlib
import json
import re
import zlib

from bge_search import _STRIDE, _WINDOW, _windows, features, identifiers, lexical_scores, passage_text

# Bump after any change to term normalization, stride or window size.
_REVISION = 2


def initialize(db):
    # Executed under Vault's migration lock. Old documents are indexed on first use.
    db.execute("""CREATE TABLE IF NOT EXISTS rag_sources(
        material INTEGER PRIMARY KEY REFERENCES materials(id) ON DELETE CASCADE,
        version TEXT NOT NULL, revision INTEGER NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS rag_passages(
        material INTEGER REFERENCES materials(id) ON DELETE CASCADE,
        start INTEGER, digest BLOB NOT NULL, terms BLOB NOT NULL,
        PRIMARY KEY(material,start)) WITHOUT ROWID""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS rag_body_changed AFTER UPDATE OF body ON materials
        WHEN old.body IS NOT new.body BEGIN
            UPDATE rag_sources SET version='' WHERE material=new.id;
        END""")


def _version(body):
    return hashlib.sha256(body.encode('utf-8')).hexdigest()


def update(db, pk, body):
    """Update changed offsets only, in the same transaction as the original."""
    version = _version(body)
    source = db.execute('SELECT version,revision FROM rag_sources WHERE material=?', (pk,)).fetchone()
    if source and tuple(source) == (version, _REVISION):
        return 0
    # A source marked dirty can reuse unchanged offsets. A tokenizer migration cannot.
    if source and source['revision'] != _REVISION:
        db.execute('DELETE FROM rag_passages WHERE material=?', (pk,))
    existing = dict(db.execute('SELECT start,digest FROM rag_passages WHERE material=?', (pk,)))
    changed = 0
    cache = {}
    stop = _windows(body) * _STRIDE
    for start in range(0, stop, _STRIDE):
        # 인접 구간에서만 수정해도 이 구간의 식별자가 달라질 수 있다.
        text = passage_text(body, start)
        digest = hashlib.sha256(text.encode('utf-8')).digest()
        if existing.get(start) == digest:
            continue
        if digest not in cache:
            if len(cache) == 128:
                cache.clear()
            cache[digest] = zlib.compress(json.dumps(features(text), ensure_ascii=False).encode(), 1)
        db.execute('INSERT OR REPLACE INTO rag_passages VALUES(?,?,?,?)',
                   (pk, start, digest, cache[digest]))
        changed += 1
    changed += db.execute('DELETE FROM rag_passages WHERE material=? AND start>=?', (pk, stop)).rowcount
    db.execute('INSERT OR REPLACE INTO rag_sources VALUES(?,?,?)', (pk, version, _REVISION))
    return changed


def _citation(doc, start, score, matched):
    body = doc['body']
    end = min(len(body), start + _WINDOW)
    line = 1 + body.count('\n', 0, start)
    heading = ''
    for m in re.finditer(r'(?m)^#{1,6}[ \t]+([^\n]{1,160})', body[:start + 160]):
        if m.start() <= start:
            heading = m[1].strip()
    return dict(material_id=doc['id'], title=doc['title'], version=doc['version'],
                start=start, end=end, line=line, end_line=line + body.count('\n', start, end - 1),
                page=1 + body.count('\f', 0, start) if '\f' in body else None,
                heading=heading, quote=body[start:end], score=round(score, 8), matched=matched[:16])


def retrieve(db, query, ids, limit):
    if not isinstance(query, str) or not query.strip() or len(query) > 65536:
        raise ValueError('검색할 질문을 확인하세요.')
    if (not isinstance(ids, (list, tuple)) or len(ids) > 20
            or any(type(i) is not int or not 0 < i < 2**63 for i in ids)
            or type(limit) is not int or not 1 <= limit <= 20):
        raise ValueError('자료 번호와 검색 결과 수를 확인하세요.')
    ids = list(dict.fromkeys(ids))
    if not ids:
        return []
    marks = ','.join('?' for _ in ids)
    fresh = db.execute(f'SELECT count(*) FROM rag_sources WHERE material IN ({marks}) AND revision=? AND length(version)=64',
                       (*ids, _REVISION)).fetchone()[0]
    db.execute('BEGIN' if fresh == len(ids) else 'BEGIN IMMEDIATE')
    rows = db.execute(f"""SELECT m.id, m.title, length(CAST(m.body AS BLOB)) AS size, s.revision, s.version
        FROM materials m LEFT JOIN rag_sources s ON s.material=m.id WHERE m.id IN ({marks})""", ids).fetchall()
    if len(rows) != len(ids):
        raise ValueError('자료를 찾을 수 없습니다.')
    if sum(r['size'] for r in rows) > 32 * 1024**2:
        raise ValueError('한 번에 32 MiB 이하의 자료를 선택하세요.')
    titles = {}
    for row in rows:
        pk = row['id']
        title = features(row['title'])
        # A product code in the title must never count as a matching body location.
        for code in identifiers(title):
            del title[code]
        titles[pk] = title
        if row['revision'] != _REVISION or not row['version']:
            update(db, pk, db.execute('SELECT body FROM materials WHERE id=?', (pk,)).fetchone()[0])

    offsets = []
    def passages():
        for pk in ids:
            title = titles[pk]
            for start, data in db.execute('SELECT start,terms FROM rag_passages WHERE material=? ORDER BY start', (pk,)):
                offsets.append((pk, start))
                counts = Counter(json.loads(zlib.decompress(data)))
                counts.update(title)
                yield counts

    ranked = lexical_scores(query, passages())
    docs, hits = {}, []
    for i, (score, matched) in ranked.items():
        pk, start = offsets[i]
        if pk not in docs:
            docs[pk] = db.execute("""SELECT m.id,m.title,m.body,s.version FROM materials m
                JOIN rag_sources s ON s.material=m.id WHERE m.id=?""", (pk,)).fetchone()
        hits.append(_citation(docs[pk], start, score, matched))
        if len(hits) == limit:
            break
    return hits


def verify_quote(db, hit, quote):
    """Exact source/version check only. This does not prove semantic entailment."""
    if not isinstance(hit, dict) or not isinstance(quote, str) or not quote.strip():
        return False
    pk, start, end = (hit.get(k) for k in ('material_id', 'start', 'end'))
    if (any(type(x) is not int for x in (pk, start, end)) or not 0 < pk < 2**63
            or not 0 <= start < end or end - start > _WINDOW):
        return False
    row = db.execute('SELECT body FROM materials WHERE id=?', (pk,)).fetchone()
    if not row or end > len(row[0]):
        return False
    body = row[0]
    return (_version(body) == hit.get('version') and body[start:end] == hit.get('quote')
            and quote in body[start:end])
