"""웹 개발판의 실제 이벤트·서버·SQLite를 사용한다. 엔진과 파일만 임시 자료다."""
from pathlib import Path
import base64
import json
import os
import shutil
import sys
import threading

from playwright.sync_api import sync_playwright

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import center
from test_desk import DeskTests
from test_vision import png
from test_table_import import package


def check(page,case,url):
    errors=[]
    page.set_default_timeout(10000)
    page.on('pageerror',lambda exc:errors.append(str(exc)))
    page.on('dialog',lambda dialog:dialog.accept())
    page.route('**/*',lambda route: route.continue_() if route.request.url.startswith(url) else route.abort())
    case.owned.add('qwen')
    case.hosts.qwen_adapters.return_value={'registered':[],'default':'stock'}
    d2=next(x for x in map(json.loads,(Path(center.ROOT)/'examples/check-ko.jsonl').read_text('utf-8-sig').splitlines()) if x['qa_id']=='d2')
    case.desk.db.save('주문.csv',d2['context'])
    page.goto(url,wait_until='networkidle')

    def click(name,key=None):
        selector=f'[data-action="{name}"]'
        if key is not None:
            selector+=f'[data-id="{key}"]'
        page.locator(selector).first.click()

    click('nav','settings')
    click('capabilities')
    page.locator('dialog').filter(has_text='GGUF').wait_for()
    def ignores_schema(*args,response_schema=None,**kwargs):
        return case.reply(*args,**kwargs)
    case.hosts.chat.side_effect=ignores_schema
    click('probe','qwen')
    page.locator('dialog[open]').filter(has_text='형식 제약 확인 실패').wait_for()
    case.hosts.chat.side_effect=case.reply
    assert case.desk.probes['qwen']['schema'] is False
    assert not case.desk.db.summary()['threads']
    click('close')
    click('nav','home')
    click('private-ask')
    page.fill('#temporary-input','일회용 질문')
    click('run-temporary')
    page.locator('#temporary-response').filter(has_text='울산').wait_for()
    assert not case.desk.db.summary()['threads']
    assert page.evaluate('()=>!sessionStorage.task')
    click('close')
    page.wait_for_selector('#temporary-response',state='detached')
    click('memories')
    click('edit-memory')
    page.fill('#memory-text','공통 기억 · 영수증 배송')
    page.uncheck('#pin-note')
    page.fill('#importance','3')
    click('save-memory')
    page.locator('.memory-entry').filter(has_text='관련 질문에만').wait_for()
    click('close')
    click('adapter')
    page.wait_for_selector('#q-adapter')
    click('close')
    click('mode','docs')
    click('attach')
    click('attach-one','1')
    click('close')
    page.fill('#question',d2['question'])
    click('table')
    assert '합계 25' in page.inner_text('#calc-result')
    page.fill('#sum-col','수량')
    page.fill('#where-col','상태')
    page.fill('#exact-val','접수')
    click('try-plan')
    page.locator('#calc-result[data-plan]').wait_for()
    assert '합계 25' in page.inner_text('#calc-result')
    click('use-plan')
    click('send')
    page.wait_for_function('()=>thread===1&&!busy')
    assert '합계 25' in case.calls[-1][1][-1]['content']
    assert '영수증 배송' not in str(case.calls[-1][1])
    page.locator('.activity summary').filter(has_text='선택 근거').click()
    click('locate-quote')
    assert '0081' in page.inner_text('dialog .read')
    click('close')
    click('new')
    page.fill('#question','입력 코드의 경계값 검토')
    click('recommend')
    page.wait_for_selector('[data-action=run-compare]')
    click('run-compare')
    page.wait_for_selector('dialog .read')
    report=page.inner_text('dialog .read')
    assert all(x in report for x in ('Qwen4','Mistral 5 Nano','Glimmer 1.5','교차 검토')),report
    assert case.owned=={'qwen'}
    click('keep')
    page.wait_for_function('()=>!document.querySelector("dialog").open && S.materials.length===2')
    assert len(case.desk.db.list_materials())==2
    click('new')
    raw=base64.b64decode(png().split(',')[1])
    page.set_input_files('#picture-file',[dict(name=f'합성{i}.png',mimeType='image/png',buffer=raw) for i in range(2)])
    page.locator('.preview').filter(has_text='외 1장').wait_for()
    click('enlarge')
    assert page.locator('dialog img').count()==2
    click('close')
    page.fill('#question','두 이미지 비교')
    click('send')
    page.wait_for_function('()=>thread===2&&!busy')
    assert len([x for x in case.calls[-1][1][-1]['content'] if x.get('type')=='image_url'])==2
    click('nav','library')
    page.set_input_files('#file',dict(name='시험 장부.xlsx',mimeType='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',buffer=package()))
    page.wait_for_selector('dialog [data-action=save-sheet]')
    assert page.locator('dialog [data-action=save-sheet]').count()==2
    click('save-sheet','0')
    page.wait_for_function('()=>S.materials.length===3&&!document.querySelector("dialog").open')
    item=case.desk.db.list_materials()[0]
    assert item['title'].endswith('울산 판매.tsv')
    assert '0007' in case.desk.db.material(item['id'])['body']
    click('nav','tools')
    click('tool','evaluate')
    page.fill('#cases',json.dumps([d2],ensure_ascii=False))
    page.select_option('#pathway','docs')
    click('queue-add')
    page.wait_for_selector('[data-action=queue-next]')
    assert '대기열' in page.inner_text('.dialog-head')
    click('queue-next')
    page.wait_for_selector('dialog .read')
    assert '합계 25' in page.inner_text('dialog .read')
    assert case.desk.dispatch('queue',{})['items'][0]['status']=='done'
    click('close')
    click('nav','chat')
    assert not errors,errors
    for width in (1440,800,390,320):
        page.set_viewport_size(dict(width=width,height=858))
        assert page.evaluate('document.documentElement.scrollWidth<=innerWidth'),width
    print('진단·임시 질문·기억·어댑터·조건 확인·자료 위치·독립 대조와 복원·결과 저장·두 이미지·엑셀·평가 대기열·4개 화면 폭 통과')


if __name__=='__main__':
    case=DeskTests()
    case.setUp()
    server=center.make_server(case.desk,0)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    try:
        with sync_playwright() as p:
            browser=p.chromium.launch(executable_path=os.environ.get('CHROMIUM') or shutil.which('chromium'))
            page=browser.new_page()
            try:
                check(page,case,f'http://127.0.0.1:{server.server_port}/')
            except Exception:
                print(page.locator('body').inner_text()[-750:])
                raise
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()
        case.doCleanups()
