"""Local-only library and conversation log. Each request owns its SQLite connection."""
import json
import math
import sqlite3
import time

import search_index
import re
from contextlib import contextmanager
from pathlib import Path


_PERFORMANCE = {
    'cached_tokens': 'INTEGER',
    'draft_tokens': 'INTEGER',
    'accepted_tokens': 'INTEGER',
    'decode_rate': 'REAL',
}


def memory_key(text):
    """저장·선택·삭제에서 같은 기억으로 취급할 기준. 표시할 원문은 유지한다."""
    return ' '.join(text.casefold().split())


def _memory_groups(db):
    # 최대 100건이다. 이전 버전의 중복 행도 읽을 때는 변경하지 않는다.
    groups = {}
    for row in db.execute('SELECT id,text,pinned,importance,updated FROM memories '
                          'ORDER BY pinned DESC,importance DESC,updated DESC,id DESC'):
        groups.setdefault(memory_key(row['text']), []).append(row)
    return groups


def _existing_key(groups, pk):
    for key, rows in groups.items():
        if any(row['id'] == pk for row in rows):
            return key
    raise ValueError('기억을 찾을 수 없습니다.')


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
                CREATE TABLE IF NOT EXISTS memories(
                    id INTEGER PRIMARY KEY AUTOINCREMENT, text TEXT NOT NULL UNIQUE, updated INTEGER);
                CREATE TABLE IF NOT EXISTS materials(
                    id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT, kind TEXT, body TEXT, created INTEGER);
                CREATE TABLE IF NOT EXISTS recording_notes(
                    material INTEGER PRIMARY KEY REFERENCES materials(id) ON DELETE CASCADE, data TEXT NOT NULL);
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
            search_index.initialize(db)
            memory_columns = {r['name'] for r in db.execute('PRAGMA table_info(memories)')}
            # Notes saved before pin controls existed were always applied.
            for name, default in (('pinned', 1), ('importance', 0)):
                if name not in memory_columns:
                    db.execute(f'ALTER TABLE memories ADD COLUMN {name} INTEGER NOT NULL DEFAULT {default}')
            columns = {row['name'] for row in db.execute('PRAGMA table_info(turns)')}
            for name, kind in {**_PERFORMANCE, 'details': 'TEXT', 'first_visible': 'REAL', 'copied': 'INTEGER DEFAULT 0'}.items():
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

    def prefs(self, defaults, updates=None):
        with self.connection() as db:
            if updates is not None:
                db.execute('INSERT OR REPLACE INTO settings VALUES (2,?)', (json.dumps(updates),))
            row = db.execute('SELECT value FROM settings WHERE id=2').fetchone()
            return {**defaults, **(json.loads(row[0]) if row else {})}

    def memories(self, detailed=False):
        with self.connection() as db:
            rows = [group[0] for group in _memory_groups(db).values()]
        rows.sort(key=lambda row: (row['updated'] or 0, row['id']), reverse=True)
        if not detailed:
            return [dict(id=row['id'], text=row['text']) for row in rows]
        return [dict(id=row['id'], text=row['text'], pinned=bool(row['pinned']),
                     importance=row['importance']) for row in rows]

    def save_memory(self, text, pk=None, *, pinned=None, importance=None):
        from projects import _SECRET
        if (not isinstance(text,str) or not 1 <= len(text.strip()) <= 1000 or
                _SECRET.search(text) or '\x00' in text):
            raise ValueError('인증 정보 없이 공통 기억을 1~1,000자로 입력하세요.')
        if pinned is not None and type(pinned) is not bool:
            raise ValueError('기억의 고정 여부를 확인하세요.')
        if importance is not None and (type(importance) is not int or not 0 <= importance <= 5):
            raise ValueError('기억 중요도는 0~5 사이의 정수여야 합니다.')
        args = (text.strip(),time.time_ns(),pinned,importance)
        try:
            with self.connection() as db:
                db.execute('BEGIN IMMEDIATE')
                groups = _memory_groups(db)
                old_key = _existing_key(groups, int(pk)) if pk else None
                key = memory_key(text)
                if key in groups and key != old_key:
                    raise ValueError('같은 내용이 이미 저장되어 있습니다.')
                if pk:
                    # 이전 표기까지 같은 트랜잭션에서 정리해야 수정 전 내용이 다시 보이지 않는다.
                    db.executemany('DELETE FROM memories WHERE id=?',
                                   [(row['id'],) for row in groups[old_key] if row['id'] != int(pk)])
                    db.execute('UPDATE memories SET text=?, updated=?, pinned=coalesce(?,pinned), '
                               'importance=coalesce(?,importance) WHERE id=?', (*args,int(pk)))
                else:
                    if len(groups) >= 100:
                        raise ValueError('공통 기억을 최대 100개까지 보관할 수 있습니다.')
                    pk = db.execute('INSERT INTO memories(text,updated,pinned,importance) '
                                    'VALUES(?,?,coalesce(?,1),coalesce(?,0))',args).lastrowid
            return {'id':int(pk)}
        except sqlite3.IntegrityError:
            raise ValueError('같은 내용이 이미 저장되어 있습니다.') from None

    def forget(self, pk):
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            groups = _memory_groups(db)
            rows = groups[_existing_key(groups, int(pk))]
            db.executemany('DELETE FROM memories WHERE id=?', [(row['id'],) for row in rows])

    def save_transcript(self, title, recording):
        """Save time-aligned text only. The original media always stays with the user."""
        from integrations import transcript, _timecode
        if not isinstance(recording,dict) or set(recording)!={'segments','corrections','recording_sha256'}:
            raise ValueError('구간 저장 형식이 잘못되었습니다.')
        segments=recording['segments']
        corrections=recording['corrections']
        digest=recording['recording_sha256']
        if (not isinstance(digest,str) or not re.fullmatch('[0-9a-f]{64}',digest)
                or not isinstance(segments,list) or not 1<=len(segments)<=10000
                or not isinstance(corrections,list) or len(corrections)!=len(segments)
                or any(not isinstance(line,str) or len(line)>5000 for line in corrections)):
            raise ValueError('녹음 확인값과 구간별 교정문을 확인하세요.')
        packet=json.dumps(dict(count=len(segments), segments=segments),ensure_ascii=False)
        transcript('WHISPER1\n'+packet)
        body='\n'.join(f"[{_timecode(row['start_ms'])}–{_timecode(row['end_ms'])}] {line}"
                       for row,line in zip(segments,corrections))
        return self.save(title,body,'whisper',recording=recording)

    def save(self, title, body, kind='note', *, recording=None):
        if not isinstance(title, str) or not title.strip() or not isinstance(body, str) or not body.strip():
            raise ValueError('제목과 내용이 모두 필요합니다.')
        if len(body.encode()) > 8 * 1024**2:
            raise ValueError('8 MiB를 넘는 자료는 여러 개로 나눠 주세요.')
        with self.connection() as db:
            pk = db.execute('INSERT INTO materials(title,kind,body,created) VALUES(?,?,?,?)',
                            (title.strip()[:180], kind, body, time.time_ns() // 1000000)).lastrowid
            search_index.update(db, pk, body)
            if recording is not None:
                data=json.dumps(recording,ensure_ascii=False,separators=(',',':'))
                if kind!='whisper' or len(data.encode())>8*1024**2:
                    raise ValueError('받아쓰기 원문과 교정본 합계는 최대 8 MiB입니다.')
                db.execute('INSERT INTO recording_notes(material,data) VALUES (?,?)',(pk,data))
            return {'id': pk}

    def retrieve(self, query, ids, limit=5):
        with self.connection() as db:
            return search_index.retrieve(db, query, ids, limit)

    def verify_quote(self, hit, quote):
        with self.connection() as db:
            return search_index.verify_quote(db, hit, quote)

    def material(self, pk, *, with_recording=False):
        with self.connection() as db:
            row = db.execute('SELECT * FROM materials WHERE id=?', (int(pk),)).fetchone()
            if not row:
                raise ValueError('자료를 찾을 수 없습니다.')
            result=dict(row)
            if with_recording and result['kind']=='whisper':
                saved=db.execute('SELECT data FROM recording_notes WHERE material=?',(int(pk),)).fetchone()
                if saved:
                    result['recording']=json.loads(saved['data'])
            return result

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
                FROM turns WHERE copied=0 GROUP BY model""")]
            logs = [dict(i) for i in db.execute("""
                SELECT id,model,thread,seconds,prompt,completion,created,
                       cached_tokens,draft_tokens,accepted_tokens,decode_rate,first_visible
                FROM turns WHERE copied=0 ORDER BY id DESC LIMIT 100""")]
        return dict(materials=self.list_materials(), threads=threads, stats=stats, logs=logs)

    def history(self, thread):
        if not thread:
            return []
        with self.connection() as db:
            if not db.execute('SELECT 1 FROM threads WHERE id=?', (int(thread),)).fetchone():
                raise ValueError('대화를 찾을 수 없습니다.')
            return [dict(t, sources=json.loads(t['sources']), details=json.loads(t['details'] or '{}')) for t in db.execute(
                'SELECT * FROM turns WHERE thread=? ORDER BY id', (int(thread),))]

    def commit_turn(self, thread, model, question, sources, reply, seconds, details=None, first_visible=None, *, branch=0):
        now = time.time_ns() // 1000000
        metrics = checked_metrics(reply)
        with self.connection() as db:
            if branch:
                # Fork atomically only after the new answer succeeded. Prefix turns
                # belong to the new thread and are excluded from performance totals.
                db.execute('BEGIN IMMEDIATE')
                if not db.execute('SELECT 1 FROM turns WHERE id=? AND thread=?',(branch,thread)).fetchone():
                    raise ValueError('분기할 질문을 찾을 수 없습니다.')
                old, title = thread, '분기 · '+' '.join(question.split())[:45]
                thread = db.execute('INSERT INTO threads(title,updated) VALUES (?,?)',(title,now)).lastrowid
                cols = 'model,question,sources,answer,seconds,prompt,completion,created,cached_tokens,draft_tokens,accepted_tokens,decode_rate,details,first_visible'
                db.execute(f'INSERT INTO turns(thread,copied,{cols}) SELECT ?,1,{cols} FROM turns WHERE thread=? AND id<? ORDER BY id',
                           (thread,old,branch))
            elif not thread:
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
