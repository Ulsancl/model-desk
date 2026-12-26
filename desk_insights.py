"""사용자 요청에 대한 시간 기록과 출처 대조. 저장된 자료의 버전과 범위를 확인한다."""
from __future__ import annotations

import math
import time
from datetime import datetime, timezone

import web_tools


def _number(value):
    return type(value) in (float, int) and 0 <= value <= 86400000 and math.isfinite(value)


class ResponseTrace:
    """엔진이 보고한 수치와 로컬에서 관측한 시점을 섞지 않는다."""
    def __init__(self, started, queued=None):
        self.started = started
        self.queue_ms = round((started-queued)*1000, 2) if queued is not None and queued<=started else None
        self.at = {}
        self.cache = {}

    def mark(self, name):
        if name not in self.at:
            self.at[name] = max(0, round((time.monotonic()-self.started)*1000, 2))

    def observe(self, event):
        phase = event.get('phase')
        if phase in ('prefill','reasoning'):
            self.mark(phase)
        if event.get('delta'):
            self.mark('first_text')
        ratio = event.get('prefill_ratio')
        if _number(ratio) and ratio == 1:
            self.mark('prefill_complete')
        if _number(event.get('cache_restore_ms')):
            self.cache['restore_ms'] = event['cache_restore_ms']
        if event.get('cache_miss') in ('empty','evicted','prefix_changed','invalid','disabled'):
            self.cache['miss'] = event['cache_miss']

    def result(self, tokens):
        self.mark('complete')
        pre, used = tokens.get('input_tokens'), tokens.get('reported')
        difference = used-pre if all(type(n) is int and n >= 0 for n in (pre,used)) else None
        return dict(queue_ms=self.queue_ms, checkpoints_ms=dict(self.at), cache=dict(self.cache),
                    input_difference=difference)


def handoff(turns):
    """가장 최근 요약을 기준으로 보여 준다. 원본 턴을 삭제하거나 새 요약을 요청하지 않는다."""
    import conversation
    entries = []
    previous = []
    for i, row in enumerate(turns):
        details = row.get('details') or {}
        if not details.get('summary'):
            continue
        # The assistant's own summary is not a source of user decisions.
        entries.append(dict(id=row['id'], position=i+1))
    decisions = conversation.user_decisions(turns)
    if entries:
        previous = conversation.user_decisions(turns[:entries[-1]['position']-1])
    known = {(d['turn'],d['line']) for d in previous}
    for d in decisions:
        source = turns[d['turn']-1]
        d.update(turn_id=source['id'], since_summary=bool(entries) and (d['turn'],d['line']) not in known)
    return dict(summaries=entries, decisions=decisions, turns=len(turns))


def verify_reference(desk, req):
    """확인한 링크 하나만 연다. URL, 발췌와 대조 대상을 보관 중인 대화에서 다시 찾는다."""
    if req.get('approved') is not True:
        raise ValueError('원문을 읽을 주소를 직접 확인해 주세요.')
    ids = [req.get(k) for k in ('thread','turn','reference')]
    if any(type(x) is not int or x < 0 for x in ids) or not all(ids[:2]):
        raise ValueError('대화와 출처 번호를 확인하세요.')
    thread, turn, index = ids
    past = next((r for r in desk.db.history(thread) if r['id']==turn), None)
    refs = (past['details'].get('references') or []) if past else []
    if index >= len(refs):
        raise ValueError('원래 답변의 출처를 찾지 못했습니다.')
    ref = refs[index]
    url = ref.get('url')
    if not isinstance(url,str) or not url.startswith('https://') or url != req.get('url'):
        raise ValueError('저장된 공개 HTTPS 주소를 다시 확인하세요.')
    excerpt = ref.get('excerpt') or ''
    if not excerpt.strip():
        raise ValueError('대조할 발췌문이 없습니다.')
    with web_tools.approved_reference(url):
        source = web_tools.read(url, 'crawl4ai', desk.integrations.root, desk.cancel)
    body = source.get('text','')
    comparison = web_tools.compare_source(excerpt,body)
    return dict(title=source.get('title') or ref.get('title'), url=url, final_url=source.get('url'),
                excerpt=excerpt, comparison=comparison, body=body[:12000],
                checked=datetime.now(timezone.utc).isoformat(timespec='seconds'))
