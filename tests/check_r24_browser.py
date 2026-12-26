"""2.4 교정문 보존과 창 간 인계 기록 회귀 검사. 임시 DB와 로컬 모의 서버만 사용한다."""
import hashlib
import os
from pathlib import Path
import shutil
import sys
import threading
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import center
from test_desk import DeskTests
from test_insights import silent_audio


def check_transcript(page, case):
    wav = case.root / "임시.wav"
    audio = silent_audio()
    wav.write_bytes(audio)
    segments = [
        dict(start_ms=0, end_ms=340, text="행사 안내"),
        dict(start_ms=500, end_ms=750, text="모임은 화요일"),
    ]
    correction = "모임은 수요일"
    digest = hashlib.sha256(audio).hexdigest()
    mock = dict(text="행사 안내\n모임은 화요일", segments=segments, recording_sha256=digest)
    page.click('[data-action="nav"][data-id="tools"]')
    page.click('[data-action="tool"][data-id="whisper"]')
    page.fill("#tool-path", str(wav))
    with patch.object(case.desk.integrations, "run", return_value=mock):
        page.click('[data-action="run-tool"][data-id="whisper"]')
        page.click('[data-action="transcript"]')
    page.fill('[data-edit="1"]', correction)
    # '교정본 확인'을 거치지 않고 닫은 뒤 결과 보기에서 바로 저장한다.
    page.click('.dialog-foot [data-action="close"]')
    page.click('[data-action="result"]')
    preview = page.locator("dialog .read").inner_text()
    assert correction in preview and segments[1]["text"] not in preview, preview
    page.click('[data-action="keep"]')
    expect(page.locator("dialog")).to_be_hidden()

    item, = case.desk.db.list_materials()
    saved = case.desk.dispatch("read", {"id": item["id"]})
    assert saved["body"] == preview
    assert saved["recording"] == dict(
        segments=segments, corrections=[segments[0]["text"], correction], recording_sha256=digest
    )
    page.reload()
    page.click('[data-action="nav"][data-id="library"]')
    page.click('[data-action="read"]')
    expect(page.locator("dialog .read")).to_have_text(preview)
    page.click('[data-action="saved-transcript"]')
    expect(page.locator(".segment-row p").nth(1)).to_have_text(segments[1]["text"])
    expect(page.locator('[data-edit="1"]')).to_have_value(correction)
    page.click('.dialog-foot [data-action="close"]')


def check_handoff(page, peer, case, address):
    initial = case.desk.db.commit_turn(0, "qwen", "장비 수량 확정 10개", [], {"text": "확인"}, 0.1)
    thread = initial["thread"]
    summary = "초기 주문량은 열 개였습니다."
    correction = "장비 수량 정정 12개"
    # 첫 창의 주기적 갱신보다 먼저 인계 기록을 여는 상황을 실행 속도와 무관하게 재현한다.
    previous = case.desk.dispatch("pulse", {})
    page.route(address + "api/pulse", lambda route: route.fulfill(json=previous))
    for tab in (page, peer):
        tab.goto(address)
        tab.click(f'[data-action="thread"][data-id="{thread}"]')
        expect(tab.locator(".ask[data-turn]")).to_have_count(1)

    peer.click('[data-action="context-info"]')
    peer.click('.dialog-foot [data-action="compact"]')
    peer.fill("#question", correction)
    with patch("conversation.compact", return_value=summary):
        peer.click('[data-action="send"]')
        expect(peer.locator(".ask[data-turn]")).to_have_count(2)
    latest = case.desk.db.history(thread)[-1]
    assert latest["question"] == correction and latest["details"]["summary"] == summary
    expect(page.locator(".ask[data-turn]")).to_have_count(1)
    page.click('[data-action="handoff"]')
    page.click("dialog .record-summary summary")
    expect(page.locator("dialog .record-summary .read")).to_have_text(summary)
    page.locator('dialog [data-action="goto-turn"]').filter(has_text=correction).click()
    target = page.locator(f'.ask[data-turn="{latest["id"]}"]')
    expect(target).to_be_focused()
    expect(target.locator(".bubble")).to_have_text(correction)


def check(browser, case, address):
    errors = []
    context = browser.new_context(viewport=dict(width=1280, height=860), service_workers="block")
    context.set_default_timeout(12000)
    context.route("**/*", lambda route: route.continue_() if route.request.url.startswith(address)
                  else route.abort())
    context.add_init_script("HTMLMediaElement.prototype.play = () => Promise.resolve();")
    page, peer = context.new_page(), context.new_page()
    for tab in (page, peer):
        tab.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(address)
    check_transcript(page, case)
    check_handoff(page, peer, case, address)
    assert not errors, errors
    print("2.4 통과 · 교정문 자동 반영과 원문 보존, 다른 창의 최신 요약 표시와 정정 질문 이동")


if __name__ == "__main__":
    case = DeskTests()
    case.setUp()
    case.owned.add("qwen")
    server = center.make_server(case.desk, 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=os.environ.get("CHROMIUM") or shutil.which("chromium"))
            try:
                check(browser, case, f"http://127.0.0.1:{server.server_port}/")
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()
        case.doCleanups()
