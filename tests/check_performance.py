"""Opt-in Playwright checks for the file-only sample and a temporary Model Desk server."""
import csv
import os
from pathlib import Path
import shutil
import sys
import threading
from unittest.mock import patch

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import center
from test_desk import DeskTests


def check_layout(page):
    for width in (1440, 1041, 902, 750, 390, 320):
        page.set_viewport_size(dict(width=width, height=850))
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), width
        assert page.evaluate('document.querySelector("h1").offsetHeight < 45'), width
        if width <= 1041:
            assert page.evaluate("""() => {
                const t = document.querySelector('.perf-table');
                return t.scrollWidth <= t.clientWidth;
            }"""), width
    page.set_viewport_size(dict(width=1440, height=920))


def export(page, filename):
    with page.expect_download() as item:
        page.click('[data-perf-action="export"]')
    assert item.value.suggested_filename == filename
    with item.value.path().open(encoding='utf-8-sig', newline='') as f:
        rows = list(csv.reader(f))
    assert rows[0][0] == '시간' and rows[0][-1] == '첫 응답 초'
    assert all(len(row) == 10 for row in rows)
    return rows[1:]


def check_sample(page):
    requests = []
    page.on('request', lambda r: requests.append(r.url))
    page.goto((ROOT / 'performance.html').as_uri())
    assert '오프라인 예시' in page.inner_text('body')
    assert not page.locator('[data-action],[data-perf-action="open"]').count()
    assert page.locator('tbody tr').count() == 42
    check_layout(page)
    page.click('[data-perf-model="qwen"]')
    assert page.locator('tbody tr').count() == 14
    page.select_option('#perf-limit', '10')
    page.click('[data-perf-metric="first_visible"]')
    assert '측정 9 / 10건' in page.inner_text('.perf-insight')
    assert page.inner_text('.perf-insight b') == '1.08'
    page.click('[data-bar="8"]')
    assert '2.4초' in page.inner_text('.perf-details')
    assert page.locator('tr[aria-current] td').nth(4).inner_text() == '2.4초'
    page.click('[data-perf-action="next"]')
    assert page.is_disabled('[data-perf-action="next"]')
    page.press('.perf-slider', 'Home')
    assert page.is_disabled('[data-perf-action="prev"]')
    page.press('.perf-slider', 'ArrowRight')
    assert page.get_attribute('.perf-slider', 'aria-valuenow') == '2'
    page.click('[data-perf-row="8"]')
    assert page.get_attribute('.perf-slider', 'aria-valuenow') == '9'
    assert page.evaluate('document.activeElement.matches(".perf-slider")')
    rows = export(page, 'model-desk-sample.csv')
    assert len(rows) == 10 and all(r[1] == 'qwen' for r in rows)
    assert rows[0][-1] == '0.72' and rows[1][-1] == '2.4' and rows[5][-1] == ''
    page.click('[data-perf-model=""]')
    page.select_option('#perf-limit', '30')
    assert page.locator('tbody tr').count() == 30
    assert all(url.startswith('file:') for url in requests), requests


def check_local(page, case, address):
    page.goto(address)
    page.click('[data-action="nav"][data-id="stats"]')
    assert '첫 대화' in page.inner_text('.empty')
    assert not page.locator('[data-perf-action="export"]').count()
    # Glimmer has a lifetime total but no entries in the recent 100.
    thread = 0
    for n in range(1, 106):
        model = 'glimmer' if n < 6 else 'qwen' if n > 93 else 'mistral'
        reply = dict(text=f'{n}번째 모의 답변', prompt_tokens=100, completion_tokens=5)
        if n == 105:
            reply.update(cached_tokens=0, decode_rate=0)
        elif n == 104:
            reply.update(cached_tokens=105, decode_rate=20)
        if n == 94:
            thread = 0
        result = case.desk.db.commit_turn(thread, model, f'모의 질문 {n}', [], reply, 0.8)
        thread = result['thread']
    page.click('[data-action="refresh"]')
    page.wait_for_selector('.perf-slider')
    assert page.locator('tbody tr').count() == 100
    check_layout(page)
    page.click('[data-perf-model="glimmer"]')
    assert '최근 100건' in page.inner_text('.empty')
    page.click('[data-perf-model="qwen"]')
    assert '측정 2 / 12건' in page.inner_text('.perf-insight')
    assert page.inner_text('.perf-insight b') == '10'
    page.click('[data-perf-metric="cache"]')
    assert '측정 1 / 12건' in page.inner_text('.perf-insight')
    assert page.inner_text('.perf-insight b') == '0'
    page.click('[data-perf-metric="first_visible"]')
    assert page.inner_text('.perf-insight b') == '—'
    assert 'NaN' not in page.inner_text('.perf')
    rows = export(page, 'model-desk.csv')
    assert len(rows) == 12 and rows[0][6] == '0' and rows[-1][6] == ''
    assert '모의' not in str(rows)

    page.click('[data-action="nav"][data-id="home"]')
    page.fill('#question', '임시 입력')
    page.click('[data-action="performance"][data-id="qwen"]')
    assert page.locator('tbody tr').count() == 10
    assert page.get_attribute('[data-perf-metric="seconds"]', 'aria-pressed') == 'true'
    page.press('.perf-slider', 'Home')
    page.once('dialog', lambda d: d.dismiss())
    page.click('[data-perf-action="open"]')
    assert page.locator('.perf-slider').count()
    page.click('[data-action="nav"][data-id="home"]')
    assert page.input_value('#question') == '임시 입력'
    page.fill('#question', '')
    page.click('[data-action="nav"][data-id="stats"]')
    page.click('[data-perf-action="open"]')
    page.wait_for_selector('.ask:focus')
    assert page.inner_text('.ask:focus .bubble') == '모의 질문 96'
    assert page.inner_text('.ask:focus + .answer .text') == '96번째 모의 답변'
    assert not case.calls
    assert len(case.desk.db.history(thread)) == 12


def check_search_refresh(page, case, address):
    """A single pulse reports both a new turn and the end of search startup."""
    service = dict(status='starting', detail='검색 서버 준비 중', managed=True)
    title = '검색 준비와 동시에 도착한 답변'

    def update_before_pulse(route):
        # Commit both changes before the server reads either, independent of timer timing.
        if service['status'] == 'starting':
            case.desk.db.commit_turn(0, 'qwen', title, [], dict(text='모의 답변'), 0.8)
            service.update(status='ready', detail='내장 서버 준비 완료')
        route.continue_()

    with patch.object(case.desk.search, 'view', side_effect=service.copy):
        page.goto(address)
        page.click('[data-action="nav"][data-id="settings"]')
        badge = page.locator('.search-panel .search-badge')
        assert badge.inner_text() == '시작 중'
        page.fill('#max-tokens', '6144')
        page.route(address + 'api/pulse', update_before_pulse)
        page.locator('.recent').filter(has_text=title).first.wait_for()
        actual = badge.inner_text()
        assert actual == '실행 중', f'New turn loaded but search badge shows {actual!r}'
        assert page.input_value('#max-tokens') == '6144'


def main():
    case = DeskTests()
    case.setUp()
    server = center.make_server(case.desk, 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    address = f'http://127.0.0.1:{server.server_port}/'
    errors = []
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=os.getenv('CHROMIUM') or shutil.which('chromium'),
                                         timeout=180000)
            try:
                for check in (check_sample, check_local, check_search_refresh):
                    page = browser.new_page(viewport=dict(width=1440, height=920))
                    page.set_default_timeout(180000)
                    page.on('pageerror', lambda error: errors.append(str(error)))
                    page.on('console', lambda msg: errors.append(msg.text) if msg.type == 'error' else None)
                    prefix = 'file:' if check is check_sample else address
                    page.route('**/*', lambda r: r.continue_() if r.request.url.startswith(prefix) else r.abort())
                    if check is check_sample:
                        check(page)
                    else:
                        check(page, case, address)
                    page.close()
                    assert not errors, errors
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()
        case.doCleanups()
    print('Offline sample, filters, graph, CSV, missing metrics, answer navigation, search refresh and layout passed.')


if __name__ == '__main__':
    main()
