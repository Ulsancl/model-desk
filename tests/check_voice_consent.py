"""승인 취소와 음성 종료를 재현한다. 스피커, 외부 모델과 네트워크를 사용하지 않는다."""
import base64
import os
from pathlib import Path
import shutil
import sys
import threading
from unittest.mock import patch

from playwright.sync_api import sync_playwright

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import center
from integrations import Integrations
from test_desk import DeskTests
from test_insights import silent_audio


def run(page,fixture,url):
    errors=[]
    page.on('pageerror',lambda exc:errors.append(str(exc)))
    page.on('dialog',lambda dialog:dialog.accept())
    page.set_default_timeout(12000)
    page.route('**/*',lambda route:route.continue_() if route.request.url.startswith(url) else route.abort())
    page.add_init_script("""window.controls={plays:0,stops:0,requests:0,wait:true};
        Object.defineProperty(window,'Audio',{value:class {
          constructor(src){this.src=src;}
          play(){controls.plays++;return Promise.resolve();}
          pause(){controls.stops++;}
          removeAttribute(){} load(){}
        }});
        const original=window.fetch.bind(window);
        window.fetch=async (url,init)=>{
          if(url==='/api/voice'&&JSON.parse(init.body).stop)controls.requests++;
          const reply=await original(url,init);
          if(url==='/api/chat'&&controls.wait){
            controls.wait=false;
            await new Promise(res=>{window.continueReply=res;});
          }
          return reply;
        };
    """)
    page.goto(url,wait_until='networkidle')
    def click(action):
        page.locator(f'[data-action="{action}"]').first.click()

    def send(index,read):
        if read:
            click('speak-next')
        page.fill('#question',f'합성 질문 {index}')
        click('send')

    send(1,True)
    page.wait_for_function('()=>!!window.continueReply')
    click('speak-next')
    page.evaluate('window.continueReply()')
    page.wait_for_function('()=>!busy && controls.requests===1')
    assert page.evaluate('controls.plays')==0
    send(2,True)
    page.wait_for_function('()=>!busy && controls.plays===1')
    send(3,False)
    page.wait_for_function('()=>!busy && controls.stops===1')
    assert page.evaluate('controls.plays')==1
    send(4,True)
    page.wait_for_function('()=>!busy && controls.plays===2')
    click('quit')
    page.wait_for_selector('.empty h2')
    assert page.evaluate('controls.stops')==2
    assert not errors,errors
    print('접수 전 낭독 취소 · 다음 질문과 종료 시 재생 중단 · 한 번의 명시적 동의 확인')


if __name__=='__main__':
    case=DeskTests()
    case.setUp()
    case.owned.add('qwen')
    server=center.make_server(case.desk,0)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    try:
        with patch.object(Integrations,'run',return_value={'audio':'data:audio/wav;base64,'+
                base64.b64encode(silent_audio()).decode()}),sync_playwright() as p:
            browser=p.chromium.launch(executable_path=os.environ.get('CHROMIUM') or shutil.which('chromium'))
            try:
                run(browser.new_page(),case,f'http://127.0.0.1:{server.server_port}/')
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()
        case.doCleanups()
