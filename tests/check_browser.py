"""Optional interaction test. Requires Playwright + Chromium. No GPU or network needed."""
from pathlib import Path
import os
import sys
import threading
import shutil
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import center
from test_desk import DeskTests
from playwright.sync_api import sync_playwright


def test_ui(page, url):
    failures=[]
    page.set_default_timeout(5500)
    page.on('pageerror', lambda e: failures.append(str(e)))
    page.on('dialog', lambda d:d.accept())
    page.goto(url,wait_until='networkidle')
    def click(name,k=None):
        el = '[data-action="'+name+'"]'
        if k is not None:
            el+='[data-id="'+k+'"]'
        page.locator(el).first.click()
    click('start','qwen')
    page.wait_for_selector('.qwen .status.on')
    click('attach')
    click('note')
    page.fill('#note-title','항구 자료')
    page.fill('#note-body','항구는 울산에 있습니다.')
    click('save-note')
    page.wait_for_selector('.chip')
    for k in ['qwen','mistral','glimmer']:
        page.select_option('#model',k)
        page.fill('#question',f'{k} 항구의 위치는?')
        click('send')
        page.wait_for_selector('.line-head.'+k)
        assert '울산' in page.locator('.answer').last.text_content()
    assert page.locator('.answer').count()==3
    click('nav','stats')
    assert page.locator('tbody tr').count()==3
    click('nav','tools')
    for tool in ['qmd_search','qmd_index','kordoc','repomix','serena','bge','evaluate','bench']:
        click('tool',tool)
        page.wait_for_selector('dialog[open]')
        if tool in ('qmd_search', 'qmd_index'):
            page.locator('#index-scope').filter(has_text='연결한 색인 없음').wait_for()
        if tool=='repomix':
            page.fill('#tool-path','C:/example')
            click('run-tool',tool)
            page.wait_for_selector('.read')
            click('keep')
            page.wait_for_selector('dialog[open]',state='hidden')
        else:
            click('close')
    click('nav','library')
    assert page.locator('.lib-row').count()==2
    page.fill('#find','항구')
    page.locator('.lib-row').nth(1).wait_for(state='detached')
    click('read')
    assert '울산' in page.locator('.read').text_content()
    click('close')
    click('nav','settings')
    page.fill('#max-tokens','6500')
    click('save-settings')
    page.wait_for_timeout(200)
    page.reload(wait_until='networkidle')
    click('nav','settings')
    assert page.input_value('#max-tokens')=='6500'
    click('nav','home')
    click('thread')
    page.wait_for_selector('.line-head.glimmer')
    assert page.locator('.answer').count()==3
    click('delete-thread','1')
    page.wait_for_selector('.empty')
    click('nav','home')
    click('stop','glimmer')
    page.wait_for_selector('.glimmer .status.on',state='hidden')
    for width in (1440,1050,800,390,360):
        page.set_viewport_size({'width':width,'height':840})
        page.wait_for_timeout(250)
        assert page.evaluate('document.body.scrollWidth<=innerWidth'),width
    assert not failures,failures


if __name__=='__main__':
    case = DeskTests()
    case.setUp()
    server = center.make_server(case.desk,0)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=os.environ.get('CHROMIUM') or shutil.which('chromium'))
            page = browser.new_page(viewport={'width':1440,'height':900})
            try:
                test_ui(page,'http://127.0.0.1:'+str(server.server_port)+'/')
                assert [i[0] for i in case.calls]==['qwen','mistral','glimmer']
                for _, messages, *_ in case.calls:
                    assert '항구는 울산에' in messages[1]['content']
                    assert sum(row['content'].count('항구는 울산에') for row in messages) == 1
                assert all('[앞에서 제공한 자료 재사용]' in call[1][-1]['content'] for call in case.calls[1:])
                print('Desktop UI, 3 engine switches, shared sources, storage and responsive layout passed.')
            except Exception:
                print(page.locator('body').inner_text()[:850])
                raise
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()
        case.doCleanups()
