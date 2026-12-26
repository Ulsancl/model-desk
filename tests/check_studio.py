"""Browser test of the 2.0 project/agent UI and terminal handoff with a local stub engine."""
from pathlib import Path
import os
import shutil
import sys
import threading
import time
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from playwright.sync_api import sync_playwright
import center
from desk_cli import Client, Terminal
from test_desk import DeskTests
from test_workflows import PATCH


def check(page, fixture, port):
    issues=[]
    page.set_default_timeout(8000)
    page.on('pageerror',lambda e:issues.append(str(e)))
    page.on('dialog',lambda d:d.accept())
    project=fixture.root/'프로젝트'
    project.mkdir()
    target=project/'main.py'
    target.write_text('x = 1\n')

    def reply(name,msgs,effort,max_tokens,*,on_event,cancel):
        if 'JSON 한 개' in msgs[0]['content']:
            return {'text':'{"plan":["원문 검사"],"files":["main.py"]}'}
        if '느리게' in msgs[-1]['content']:
            on_event({'delta':'스트리밍','decode_rate':42.0,'prompt_tokens':100,'cached_tokens':75})
            cancel.wait(12)
            return {'text':'취소 예정'}
        if '바꿔' in msgs[-1]['content']:
            assert 'x = 1' in msgs[-1]['content']
            assert '두 칸 들여쓰기' in msgs[0]['content']
            on_event({'delta':PATCH})
            return {'text':PATCH}
        content='**응답**\n<script>throw 42</script>\n\n|항목|수량|\n|---|---|\n|테스트|5|'
        on_event({'delta':content})
        return {'text':content}
    fixture.hosts.chat.side_effect=reply
    fixture.owned.add('qwen')
    page.goto(f'http://127.0.0.1:{port}/', wait_until='networkidle')
    def click(name, key=None):
        query=f'[data-action="{name}"]'
        if key is not None:
            query+=f'[data-id="{key}"]'
        page.locator(query).first.click()
    click('mode','deep')
    assert page.input_value('#effort')=='xhigh'
    click('profile')
    click('terminal-default')
    page.wait_for_selector('dialog[open]',state='hidden')
    assert page.input_value('#effort')=='high'
    page.fill('#question','느리게')
    click('send')
    page.locator('#live-text').filter(has_text='스트리밍').wait_for()
    assert '75%' in page.inner_text('#live-stats')
    click('cancel')
    page.wait_for_selector('#live-text',state='detached')
    assert page.input_value('#question')=='느리게'
    assert not fixture.desk.db.summary()['threads']
    click('mode','agent')
    click('project')
    page.fill('#project-path',str(project))
    click('connect-project')
    page.wait_for_selector('.linked')
    click('project')
    page.fill('#memory','두 칸 들여쓰기')
    click('remember')
    page.wait_for_selector('dialog[open]',state='hidden')
    page.fill('#question','main.py의 x를 2로 바꿔 줘')
    click('send')
    page.wait_for_selector('.review')
    click('review')
    page.wait_for_selector('.added')
    assert 'x = 2' in page.inner_text('.diff')
    assert target.read_text()=='x = 1\n'
    click('apply')
    page.wait_for_selector('[data-action=undo]')
    assert target.read_text()=='x = 2\n'
    click('test-dialog')
    click('test-run')
    page.wait_for_selector('.read')
    assert '검사 통과' in page.inner_text('.dialog-head')
    click('close')
    click('review')
    click('undo')
    page.locator('.dialog-foot').filter(has_text='복원 완료').wait_for()
    assert target.read_text()=='x = 1\n'
    click('close')
    cli=Terminal(Client(port))
    cli.resume(1)
    assert cli.project==str(project)
    cli.set_mode('chat')
    cli.chat('터미널에서 이어서 대화')
    click('refresh')
    page.wait_for_selector('.text table')
    assert page.locator('.answer').count()==2
    assert page.locator('.answer script').count()==0
    click('mode','research')
    page.fill('#web-query','검색 테스트')
    page.fill('#question','서로 다른 자료 비교')
    page.select_option('#web-provider','wiki')
    with patch('web_tools.search',return_value=[dict(title='위키백과',text='원문',url='https://example.org/한글')]) as wiki:
        click('send')
        page.wait_for_selector('.evidence a',state='attached')
        wiki.assert_called_once()
        assert wiki.call_args.args[:2]==('검색 테스트','wiki')
    assert page.locator('.answer').count()==3
    for w in [1440,1070,800,390,360,320]:
        page.set_viewport_size({'width':w,'height':850})
        for mode in ('agent','code','docs','deep','research','chat'):
            click('mode',mode)
            for k in ('mistral','glimmer','qwen'):
                page.select_option('#model',k)
                assert page.evaluate('document.body.scrollWidth<=innerWidth'),(w,mode,k)
    assert not issues, issues
    print('Browser stream, stop, agent, review, apply, test, undo, shared terminal history, research and layout passed.')


if __name__=='__main__':
    case=DeskTests()
    case.setUp()
    server=center.make_server(case.desk,0)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    try:
        with sync_playwright() as p:
            browser=p.chromium.launch(executable_path=os.environ.get('CHROMIUM') or shutil.which('chromium'))
            page=browser.new_page(viewport={'width':1440,'height':900})
            try:
                check(page,case,server.server_port)
            except Exception:
                print(page.locator('body').inner_text()[-850:])
                raise
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()
        case.doCleanups()
