"""Opt-in browser checks for the shared chat workspace, with offline tool/engine stubs."""
import base64
from io import BytesIO
import os
from pathlib import Path
import shutil
import sys
import threading
from unittest.mock import patch
import wave

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import center
from test_desk import DeskTests
from test_vision import png, JPEG


def check(page, case, port):
    # Emulate the packaged app without starting a search engine or contacting a website.
    case.desk.prefs["provider"] = "searxng"
    service = dict(status="ready", detail="내장 서버 준비 완료", managed=True,
                   endpoint="http://127.0.0.1:18019")

    def view():
        if case.desk.prefs["managed_search"]:
            return service.copy()
        return dict(status="external", detail="기존 서버", managed=False,
                    endpoint=case.desk.prefs["searxng"])

    with patch.object(case.desk.search, "view", side_effect=view), \
         patch.object(case.desk.search, "endpoint", side_effect=lambda cancel=None: view()["endpoint"]):
        check_session(page, case, port, service)


def check_session(page, case, port, service):
    errors, dialogs = [], []
    page.set_default_timeout(9000)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("dialog", lambda d: (dialogs.append(d.message), d.accept()))
    folder = case.root / "프로젝트"
    folder.mkdir()
    (folder / "main.py").write_text("location = '울산'", encoding="utf-8")
    (folder / "항구 정보.md").write_text("공개 항구 목록", encoding="utf-8")
    case.owned.add("qwen")
    page.goto(f"http://127.0.0.1:{port}/", wait_until="networkidle")

    def click(action, key=None):
        sel = f'[data-action="{action}"]'
        if key is not None:
            sel += f'[data-id="{key}"]'
        page.locator(sel).first.click()

    def send(text, n):
        page.fill("#question", text)
        click("send")
        page.locator(".answer .line-head b").nth(n-1).wait_for()
        page.locator("#live-text").wait_for(state="detached")

    def command(text):
        page.fill("#question", text)
        page.wait_for_selector('#suggestions [aria-selected="true"]')
        page.press("#question", "Enter")

    command("/mem")
    click("edit-memory")
    assert not page.is_checked("#pin-note")
    page.fill("#memory-text", "첫 기억")
    click("save-memory")
    page.wait_for_selector(".memory-entry")
    click("edit-memory", 1)
    page.fill("#memory-text", "출처와 날짜를 표시해 줘.")
    page.check("#pin-note")
    click("save-memory")
    page.locator(".memory-entry").filter(has_text="출처와 날짜").wait_for()
    for enabled in (False, True):
        page.click("#use-memory")
        page.wait_for_function("v=>S.prefs.memory===v", arg=enabled)
    click("close")
    command("/project")
    page.fill("#project-path", str(folder))
    click("connect-project")
    page.wait_for_selector(".linked")
    command("@mai")
    assert page.inner_text("#attachments").strip() == "main.py"
    page.fill("#question", "@main.py @항")
    page.wait_for_selector('#suggestions [aria-selected="true"]')
    page.press("#question", "Tab")
    assert "항구 정보.md" in page.inner_text("#attachments")

    source = png()
    page.set_input_files("#picture-file", dict(name="사진.png", mimeType="image/png",
                                               buffer=base64.b64decode(source.split(",")[1])))
    page.wait_for_selector(".preview img")
    click("remove-picture")
    for action in ("paste", "drop"):
        page.evaluate("""([method, uri])=>{
          const files=new DataTransfer();
          const bytes=Uint8Array.from(atob(uri.split(',')[1]), c=>c.charCodeAt(0));
          files.items.add(new File([bytes], '사진.jpg', {type:'image/jpeg'}));
          const ev=method==='paste'?new ClipboardEvent(method,{clipboardData:files,bubbles:true})
                                 :new DragEvent(method,{dataTransfer:files,bubbles:true});
          document.getElementById('question').dispatchEvent(ev);
        }""", [action, JPEG])
        page.wait_for_selector(".preview img")
        if action == "paste":
            click("remove-picture")
    page.select_option("#model", "glimmer")
    page.fill("#question", "이미지 테스트")
    click("send")
    assert "이미지" in page.inner_text("#toast")
    assert not case.calls
    page.select_option("#model", "qwen")
    send("이미지와 두 파일 비교", 1)
    first = case.calls[-1][1]
    assert "출처와 날짜" in first[0]["content"]
    assert first[-1]["content"][0]["image_url"]["url"] == JPEG
    assert all(s in first[-1]["content"][1]["text"] for s in ("공개 항구 목록", "location ="))
    assert not page.locator(".preview").count()
    page.select_option("#model", "mistral")
    send("다른 관점", 2)
    assert case.calls[-1][0] == "mistral"
    assert any(m["role"] == "assistant" and m["content"] == "울산" for m in case.calls[-1][1])
    click("branch", 1)
    assert page.input_value("#question") == "다른 관점"
    page.fill("#question", "질문 수정본")
    click("send")
    page.wait_for_function("()=>thread===2 && !busy")
    assert case.desk.db.history(1)[-1]["question"] == "다른 관점"
    assert case.desk.db.history(2)[-1]["question"] == "질문 수정본"
    click("context-info")
    click("compact")
    click("web")
    assert page.input_value("#web-provider") == "searxng"
    page.wait_for_selector("[data-search-view=chat] .ready")
    with patch("web_tools.search") as lookup:
        send("이어서 요약", 3)
        lookup.assert_not_called()
    assert case.desk.db.history(2)[-1]["details"]["compacted"]

    page.fill("#web-query", "외부 공개 검색어")
    page.select_option("#web-provider", "wiki")
    assert not page.locator("[data-search-view=chat] .ready").count()
    page.select_option("#web-provider", "searxng")
    with patch("web_tools.search", return_value=[dict(
            title="<태그>", text="검증 문장", url="https://example.org/source")]) as search:
        send("질문 본문은 로컬에 유지", 4)
        search.assert_called_once()
        assert search.call_args.args[:3] == ("외부 공개 검색어", "searxng", service["endpoint"])
    page.locator(".evidence summary").last.click()
    assert page.locator(".evidence a").last.get_attribute("href") == "https://example.org/source"
    assert "외부 공개 검색어" in dialogs[-1] and "질문 본문" not in dialogs[-1]
    click("memories")
    click("delete-memory", 1)
    page.wait_for_selector(".memory-example")
    click("close")
    buf = BytesIO()
    with wave.open(buf, "wb") as audio:
        audio.setparams((1, 2, 8000, 0, "NONE", "PCM"))
        audio.writeframes(b"\0" * 1600)
    sample = "data:audio/wav;base64," + base64.b64encode(buf.getvalue()).decode()
    with patch.object(case.desk.integrations, "run", return_value=dict(text="음성", audio=sample)) as tool:
        click("listen")
        assert page.input_value("#speech") == "울산"
        click("run-tool", "piper")
        page.wait_for_selector("audio")
        assert tool.call_args.args[0]["text"] == "울산"
        with page.expect_download() as download:
            click("save-audio")
        assert download.value.path().read_bytes() == buf.getvalue()
        click("close")
    click("nav", "settings")
    assert page.is_checked("#managed-search")
    assert not page.is_visible("#searxng")
    assert service["endpoint"] in page.inner_text(".search-panel")
    for status in ("starting", "error", "missing", "ready"):
        service["status"] = status
        service["detail"] = "서버 <상태> " + status
        click("refresh-search")
        page.wait_for_selector(".search-panel ." + status)
        assert service["detail"] in page.inner_text(".search-panel")
    page.uncheck("#managed-search")
    page.select_option("#default-provider", "duckduckgo")
    page.fill("#searxng", "http://127.0.0.1:8889")
    click("save-prefs")
    page.wait_for_function("()=>S.prefs.provider==='duckduckgo'")
    assert case.desk.prefs["searxng"] == "http://127.0.0.1:8889"
    assert not case.desk.prefs["managed_search"]
    page.wait_for_selector(".search-panel .external")
    assert case.desk.prefs["searxng"] in page.inner_text(".search-panel")
    page.check("#managed-search")
    page.select_option("#default-provider", "searxng")
    click("save-prefs")
    page.wait_for_selector(".search-panel .ready")
    assert case.desk.prefs["managed_search"]
    assert not page.is_visible("#searxng")
    click("nav", "tools")
    page.wait_for_selector("[data-search-view=tile] .ready")
    click("tool", "searxng")
    with patch("web_tools.search", return_value=[dict(
            title="자료", text="검색한 내용", url="https://example.org/search")]) as lookup:
        page.wait_for_selector("dialog .search-panel .ready")
        click("run-tool", "searxng")
        page.wait_for_selector("dialog .warning")
        lookup.assert_not_called()
        page.fill("#query", "  도구 전용 문구  ")
        click("run-tool", "searxng")
        page.wait_for_selector("dialog .read")
        lookup.assert_called_once()
        assert lookup.call_args.args[:3] == ("도구 전용 문구", "searxng", service["endpoint"])
    click("close")
    for tool in ("whisper", "docling", "playwright", "crawl4ai", "mem0"):
        click("tool", tool)
        page.wait_for_selector(".dialog-body input")
        click("close")
    click("nav", "chat")
    for width in (1440, 1090, 730, 570, 390, 320):
        page.set_viewport_size(dict(width=width, height=830))
        page.wait_for_timeout(90)
        page.fill("#question", "/")
        page.wait_for_selector("#suggestions")
        assert page.evaluate("document.body.scrollWidth<=innerWidth"), width
        assert page.evaluate("document.querySelector('#suggestions').getBoundingClientRect().right<=innerWidth")
        page.press("#question", "Escape")
    assert not errors, errors
    print("Shared memory, slash commands, project mentions, images, fork, compact, managed and external search, audio and layout passed.")


if __name__ == "__main__":
    fixture = DeskTests()
    fixture.setUp()
    server = center.make_server(fixture.desk, 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=os.environ.get("CHROMIUM") or shutil.which("chromium"))
            tab = browser.new_page(viewport=dict(width=1440, height=900))
            try:
                check(tab, fixture, server.server_port)
            except Exception:
                print(tab.inner_text("body")[-1200:])
                raise
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()
        fixture.doCleanups()
