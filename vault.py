"""Local-only library and conversation log. Each request owns its SQLite connection."""
import json
import math
import sqlite3
import time
import re
from contextlib import contextmanager
from pathlib import Path


_PERFORMANCE = {
    'cached_tokens': 'INTEGER',
    'draft_tokens': 'INTEGER',
    'accepted_tokens': 'INTEGER',
    'decode_rate': 'REAL',
}


def checked_metrics(values):
    """Keep genuine zeros. Do not store booleans, NaN or inferred counters."""
    counts = {}
    for key in ('prompt_tokens', 'completion_tokens', 'cached_tokens',
                'draft_tokens', 'accepted_tokens'):
        value = values.get(key)
        counts[key] = value if type(value) is int and 0 <= value < 2**63 else None
    rate = values.get('decode_rate')
    valid = (type(rate) in (int, float) and 0 <= rate < 2**63 and math.isfinite(rate))
    counts['decode_rate'] = float(rate) if valid else None
    return counts


class Vault:
    def __init__(self, directory: Path):
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = directory / 'desk.sqlite3'
        with self.connection() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS settings(id INTEGER PRIMARY KEY, value TEXT);
                CREATE TABLE IF NOT EXISTS materials(
                    id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT, kind TEXT, body TEXT, created INTEGER);
                CREATE TABLE IF NOT EXISTS threads(id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT, updated INTEGER);
                CREATE TABLE IF NOT EXISTS turns(
                    id INTEGER PRIMARY KEY AUTOINCREMENT, thread INTEGER REFERENCES threads(id) ON DELETE CASCADE,
                    model TEXT, question TEXT, sources TEXT, answer TEXT, seconds REAL,
                    prompt INTEGER, completion INTEGER, created INTEGER);
                CREATE INDEX IF NOT EXISTS by_thread ON turns(thread);
            """)
            # Serialize the schema check and changes if two launchers start
            # together. Older turns keep NULL for previously unrecorded data.
            db.execute('BEGIN IMMEDIATE')
            columns = {row['name'] for row in db.execute('PRAGMA table_info(turns)')}
            for name, kind in {**_PERFORMANCE, 'details': 'TEXT', 'first_visible': 'REAL'}.items():
                if name not in columns:
                    db.execute(f'ALTER TABLE turns ADD COLUMN {name} {kind}')

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        try:
            with db:
                yield db
        finally:
            db.close()

    def settings(self, initial):
        with self.connection() as db:
            row = db.execute('SELECT value FROM settings WHERE id=1').fetchone()
            return {**initial, **(json.loads(row[0]) if row else {})}

    def configure(self, settings):
        with self.connection() as db:
            db.execute('INSERT OR REPLACE INTO settings VALUES (1,?)', (json.dumps(settings),))

    def save(self, title, body, kind='note'):
        if not isinstance(title, str) or not title.strip() or not isinstance(body, str) or not body.strip():
            raise ValueError('제목과 내용이 모두 필요합니다.')
        if len(body.encode()) > 8 * 1024**2:
            raise ValueError('8 MiB를 넘는 자료는 여러 개로 나눠 주세요.')
        with self.connection() as db:
            pk = db.execute('INSERT INTO materials(title,kind,body,created) VALUES(?,?,?,?)',
                            (title.strip()[:180], kind, body, time.time_ns() // 1000000)).lastrowid
            return {'id': pk}

    def material(self, pk):
        with self.connection() as db:
            row = db.execute('SELECT * FROM materials WHERE id=?', (int(pk),)).fetchone()
            if not row:
                raise ValueError('자료를 찾을 수 없습니다.')
            return dict(row)

    def delete(self, table, pk):
        if table not in ('threads', 'materials'):
            raise ValueError('삭제 대상을 확인하세요.')
        with self.connection() as db:
            db.execute(f'DELETE FROM {table} WHERE id=?', (int(pk),))

    def list_materials(self, search=''):
        with self.connection() as db:
            return [dict(i) for i in db.execute("""
                SELECT id,title,kind,created,length(body) AS size,substr(body,1,125) AS preview
                FROM materials WHERE instr(lower(title),lower(?)) OR instr(lower(body),lower(?))
                ORDER BY id DESC LIMIT 500""", (search, search))]

    def latest_turn(self):
        with self.connection() as db:
            return db.execute('SELECT MAX(id) FROM turns').fetchone()[0]

    def summary(self):
        with self.connection() as db:
            threads = [dict(i) for i in db.execute('SELECT * FROM threads ORDER BY updated DESC LIMIT 150')]
            stats = [dict(i) for i in db.execute("""
                SELECT model, count(*) n, sum(completion) tokens, avg(seconds) seconds,
                sum(completion)/sum(CASE WHEN completion IS NOT NULL THEN seconds END) AS rate
                FROM turns GROUP BY model""")]
            logs = [dict(i) for i in db.execute("""
                SELECT id,model,thread,seconds,prompt,completion,created,
                       cached_tokens,draft_tokens,accepted_tokens,decode_rate,first_visible
                FROM turns ORDER BY id DESC LIMIT 100""")]
        return dict(materials=self.list_materials(), threads=threads, stats=stats, logs=logs)

    def history(self, thread):
        if not thread:
            return []
        with self.connection() as db:
            if not db.execute('SELECT 1 FROM threads WHERE id=?', (int(thread),)).fetchone():
                raise ValueError('대화를 찾을 수 없습니다.')
            return [dict(t, sources=json.loads(t['sources']), details=json.loads(t['details'] or '{}')) for t in db.execute(
                'SELECT * FROM turns WHERE thread=? ORDER BY id', (int(thread),))]

    def commit_turn(self, thread, model, question, sources, reply, seconds, details=None, first_visible=None):
        now = time.time_ns() // 1000000
        metrics = checked_metrics(reply)
        with self.connection() as db:
            if not thread:
                title = re.sub(r'\s+', ' ', question).strip()[:50]
                thread = db.execute('INSERT INTO threads(title,updated) VALUES (?,?)', (title, now)).lastrowid
            else:
                db.execute('UPDATE threads SET updated=? WHERE id=?', (now, thread))
            db.execute("""INSERT INTO turns(
                          thread,model,question,sources,answer,seconds,prompt,completion,created,
                          cached_tokens,draft_tokens,accepted_tokens,decode_rate,details,first_visible)
                          VALUES (:thread,:model,:question,:sources,:answer,:seconds,:prompt_tokens,
                                  :completion_tokens,:created,:cached_tokens,:draft_tokens,
                                  :accepted_tokens,:decode_rate,:details,:first_visible)""",
                       dict(thread=thread, model=model, question=question,
                            sources=json.dumps([{'id': x['id'], 'title': x['title']} for x in sources]),
                            answer=reply['text'], seconds=seconds, created=now, **metrics,
                            details=json.dumps(details or {},ensure_ascii=False), first_visible=first_visible))
        return {'thread': thread}
