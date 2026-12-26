"""모델 시작·취소 응답 순서를 제어하는 오프라인 브라우저 회귀 시험."""
import os
from pathlib import Path
import shutil
import sys
import threading
from unittest.mock import patch

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import center
from test_desk import DeskTests


def check(page, case, port):
    page.set_default_timeout(12000)
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.on("dialog", lambda dialog: dialog.accept())
    case.owned.add("qwen")
    page.goto(f"http://127.0.0.1:{port}/", wait_until="networkidle")
    started, release = threading.Event(), threading.Event()

    def delayed_start(model, _folder):
        started.set()
        if not release.wait(10):
            raise TimeoutError("시작 대기 한도 초과")
        case.owned.add(model)

    with patch.object(case.hosts, "start", side_effect=delayed_start):
        page.select_option("#model", "mistral")
        page.fill("#question", "초안 보존")
        page.click("[data-action=send]")
        try:
            assert started.wait(5)
            page.select_option("#model", "glimmer")
        finally:
            release.set()
        page.wait_for_function("() => !busy")
        assert page.input_value("#model") == "glimmer", "시작 완료가 최신 선택을 덮었습니다."
        assert page.input_value("#question") == "초안 보존"
        assert not case.calls, "선택을 바꾼 뒤 전송됐습니다."

    # 이전 작업의 응답만 지연한다. 실제 폴링처럼 같은 ID의 새 객체도 허용한다.
    outcomes = page.evaluate("""async () => {
      const real = window.fetch, old = busy;
      const seen = [];
      try {
        for (const [id, active, saved, failed] of [
          ['B',true,false,false],[null,false,false,false],['A',false,false,false],
          ['A',true,true,false],['A',true,false,false],['B',true,false,true],
          ['A',true,false,true]
        ]) {
          let finish;
          busy={id:'A',op:'chat',active:true};
          window.fetch=(url,options)=>{
            if(url!=='/api/cancel')return real(url,options);
            if(JSON.parse(options.body).id!=='A')throw Error('다른 작업 요청');
            return new Promise(resolve=>{finish=resolve;});
          };
          const request=studioAction('cancel');
          busy=id?{id,op:'chat',active,saved}:null;
          finish(new Response(JSON.stringify(failed?{error:'통신 오류'}:{}),{status:failed?400:200}));
          try {await request;seen.push(busy?.cancelling?'중지':'유지');}
          catch(e) {seen.push(e.message);}
        }
      } finally {window.fetch=real;busy=old;paintJob();}
      return seen;
    }""")
    assert outcomes == ["유지"] * 4 + ["중지", "유지", "통신 오류"], outcomes
    assert not errors, errors
    print("모델 선택·초안 보존 및 취소 응답 7개 시나리오 통과")


if __name__ == "__main__":
    fixture = DeskTests()
    fixture.setUp()
    server = center.make_server(fixture.desk, 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=os.environ.get("CHROMIUM") or shutil.which("chromium"))
            try:
                check(browser.new_page(), fixture, server.server_port)
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()
        fixture.doCleanups()
