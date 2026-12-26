"""Private sparse passage index. Only explicitly attached materials are searched."""
from __future__ import annotations

from collections import Counter
import hashlib
import json
import re
import sqlite3
import zlib

from bge_search import (_STRIDE, _WINDOW, _windows, fallback_terms, identifiers, lexical_scores,
                        passage_features, passage_text, query_terms)

# Bump after any change to term normalization, stride or window size.
_REVISION = 4


def _ensure_trigrams(db):
    # 원문·제목을 별도 복사하지 않는다. contentless_delete를 지원하지 않는
    # SQLite에서도 같은 희소 색인과 순위 계산을 사용할 수 있다.
    try:
        db.execute("""CREATE VIRTUAL TABLE IF NOT EXISTS rag_trigrams USING fts5(
            tokens, tokenize='trigram', content='', contentless_delete=1)""")
        # 다른 SQLite 빌드에서 만든 DB라면 CREATE IF NOT EXISTS만으로는
        # 현재 연결이 이 가상 테이블을 읽을 수 있는지 확인되지 않는다.
        db.execute('SELECT rowid FROM rag_trigrams LIMIT 0')
    except sqlite3.OperationalError as error:
        if any(reason in str(error).lower() for reason in
               ('no such module', 'no such tokenizer', 'unrecognized option')):
            return False
        raise
    return True


def _accelerated(db):
    return db.execute("""SELECT 1 FROM sqlite_master WHERE type='trigger'
                         AND name='rag_trigrams_delete'""").fetchone() is not None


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
    # 구간의 행 번호와 길이만 별도 보관한다. 선택한 자료에 한해 처음
    # 조회할 때 재색인하고 FTS 지원 여부가 바뀌면 가속용 행을 다시 만든다.
    db.execute("""CREATE TABLE IF NOT EXISTS rag_lengths(
        id INTEGER PRIMARY KEY, material INTEGER NOT NULL, start INTEGER NOT NULL,
        size INTEGER NOT NULL, UNIQUE(material,start))""")
    enabled = _ensure_trigrams(db)
    if enabled == _accelerated(db):
        return
    if not enabled:
        # FTS가 없는 SQLite에서도 기존 자료 삭제와 변경을 막지 않는다.
        db.execute('DROP TRIGGER rag_trigrams_delete')
        db.execute('DELETE FROM rag_lengths')
        return
    db.execute("INSERT INTO rag_trigrams(rag_trigrams) VALUES('delete-all')")
    db.execute('UPDATE rag_sources SET revision=0')
    db.execute("""CREATE TRIGGER rag_trigrams_delete AFTER DELETE ON rag_passages BEGIN
        DELETE FROM rag_trigrams WHERE rowid=(
            SELECT id FROM rag_lengths WHERE material=old.material AND start=old.start);
        DELETE FROM rag_lengths WHERE material=old.material AND start=old.start;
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
    if not source or source['revision'] != _REVISION:
        db.execute('DELETE FROM rag_passages WHERE material=?', (pk,))
    accelerated = _accelerated(db)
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
            counts = passage_features(text)
            data = zlib.compress(json.dumps(counts, ensure_ascii=False).encode(), 1)
            # '|'는 토큰에 없다. 한 글자도 양쪽 경계를 포함하면 trigram으로
            # 찾을 수 있고, A-7의 일부가 A-07이나 A-70으로 잘못 걸리지 않는다.
            cache[digest] = data, sum(counts.values()), '|' + '|'.join(counts) + '|'
        data, size, tokens = cache[digest]
        if start in existing:
            # REPLACE의 암시적 삭제는 SQLite 기본 설정에서 트리거를 건너뛴다.
            db.execute('DELETE FROM rag_passages WHERE material=? AND start=?', (pk, start))
        db.execute('INSERT INTO rag_passages VALUES(?,?,?,?)', (pk, start, digest, data))
        if accelerated:
            key = db.execute('INSERT INTO rag_lengths(material,start,size) VALUES(?,?,?)',
                             (pk, start, size)).lastrowid
            db.execute('INSERT INTO rag_trigrams(rowid,tokens) VALUES(?,?)', (key, tokens))
        changed += 1
    changed += db.execute('DELETE FROM rag_passages WHERE material=? AND start>=?', (pk, stop)).rowcount
    db.execute('INSERT OR REPLACE INTO rag_sources VALUES(?,?,?)', (pk, version, _REVISION))
    return changed


def _candidates(db, terms, titles):
    """전체 어휘 검색과 동일한 후보 집합을 만든다. 상위 개수는 채점 후 제한한다."""
    if not _accelerated(db):
        return {}, None
    # 제목만 일치할 때도 해당 자료의 전 구간이 기존 채점 대상이다.
    if (not terms or len(terms) > 96 or
            any(terms.keys() & title.keys() for title in titles.values())):
        return {}, None
    # 사용자 입력을 FTS 문법으로 해석하지 않는다. 정규화한 어휘만 인용한다.
    expression = ' OR '.join('"|' + t.replace('"', '""') + '|"' for t in terms)
    marks = ','.join('?' for _ in titles)
    count = total = 0
    filters = {}
    for pk, n, size, first, last in db.execute(f"""SELECT material,count(*),sum(size),min(id),max(id)
            FROM rag_lengths
            WHERE material IN ({marks}) GROUP BY material""", tuple(titles)):
        count += n
        total += size + n * sum(titles[pk].values())
        filters[pk] = (expression, pk, first, last)
    if len(filters) != len(titles):
        return {}, None
    return filters, (count, total)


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
        title = passage_features(row['title'])
        # A product code in the title must never count as a matching body location.
        for code in identifiers(title):
            del title[code]
        titles[pk] = title
        if row['revision'] != _REVISION or not row['version']:
            update(db, pk, db.execute('SELECT body FROM materials WHERE id=?', (pk,)).fetchone()[0])

    terms = query_terms(query)
    filters, corpus = _candidates(db, terms, titles)
    offsets = []
    def passages():
        for pk in ids:
            title = titles[pk]
            if filters:
                # 먼저 해당 자료의 행 번호 범위로 좁히고 실제 소속도 검사한다.
                # 재색인한 구간의 번호는 다른 자료 사이에 끼어들 수 있다.
                rows = db.execute("""SELECT start,terms FROM rag_passages
                    WHERE material=? AND start IN (
                        SELECT l.start FROM rag_trigrams f JOIN rag_lengths l ON l.id=f.rowid
                        WHERE rag_trigrams MATCH ? AND l.material=? AND f.rowid BETWEEN ? AND ?
                    ) ORDER BY start""", (pk, *filters[pk]))
            else:
                rows = db.execute('SELECT start,terms FROM rag_passages WHERE material=? ORDER BY start', (pk,))
            for start, data in rows:
                offsets.append((pk, start))
                counts = Counter(json.loads(zlib.decompress(data)))
                counts.update(title)
                yield counts

    ranked = lexical_scores(query, passages(), corpus=corpus)
    # '가을'을 찾을 때 '가'가 있는 모든 구간을 풀지 않는다. 전체 순회에서는
    # 이미 같은 구간에서 보완 어휘까지 계산했으므로 다시 읽지 않는다.
    if filters and not ranked:
        fallback = fallback_terms(terms)
        if fallback:
            offsets.clear()
            filters, corpus = _candidates(db, fallback, titles)
            ranked = lexical_scores(query, passages(), corpus=corpus)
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
