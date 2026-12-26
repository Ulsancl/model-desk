"""2.4 개발판의 브라우저 검증. 합성 자료·임시 DB·로컬 HTTP 외에는 접근하지 않는다."""
import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import sys
import threading
from unittest.mock import patch
import zlib

from playwright.sync_api import sync_playwright

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import center
from integrations import Integrations
from test_desk import DeskTests
from test_insights import silent_audio, turn
from test_vision import chunk


def picture():
    w,h=800,420
    row=b'\0'+b'\x49\x65\xaf'*400+b'\x7e\xdb\xc0'*400
    return (b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR',struct.pack('>IIBBBBB',w,h,8,2,0,0,0))+
            chunk(b'IDAT',zlib.compress(row*h))+chunk(b'IEND',b''))


def check(page,case,address):
    errors=[]
    dialogs=[]
    accept=[False]
    case.owned.add('qwen')
    request=turn(case.desk,question='울산 기본 배송비 확정 3000원')
    case.desk.db.commit_turn(1,'qwen','제주 추가 운임 예외 5000원',[],dict(text='모의 답변'),0.3,dict(summary='배송비 안내'))
    page.on('pageerror',lambda error:errors.append(str(error)))
    def confirm(dialog):
        dialogs.append(dialog.message)
        if accept[0]:
            dialog.accept()
        else:
            dialog.dismiss()
    page.on('dialog',confirm)
    page.set_default_timeout(12000)
    page.route('**/*',lambda route:route.continue_() if route.request.url.startswith(address) else route.abort())
    # No physical playback. Record when the application requests playback.
    page.add_init_script("""window.plays=[];
        HTMLMediaElement.prototype.play=function(){window.plays.push([this.currentTime,this.src.slice(0,10)]);return Promise.resolve()};""")
    page.goto(address,wait_until='networkidle')

    def click(action,k=None):
        sel=f'[data-action="{action}"]'
        if k is not None:
            sel+=f'[data-id="{k}"]'
        page.locator(sel).first.click()

    def snapshot(name):
        if os.environ.get('DESK_CAPTURE'):
            path=Path(os.environ['DESK_CAPTURE'])
            path.mkdir(parents=True,exist_ok=True)
            page.screenshot(path=str(path/f'{name}.png'))

    def layout():
        assert page.evaluate('()=>document.documentElement.scrollWidth<=innerWidth')
        assert page.evaluate('()=>{const d=document.querySelector("dialog[open] .dialog-body");return !d||d.scrollWidth<=d.clientWidth+1}')

    click('thread',1)
    page.locator('.answer').last.wait_for()
    click('handoff')
    page.wait_for_selector('[data-action=goto-turn]')
    assert '3000원' in page.inner_text('dialog')
    assert '5000원' in page.inner_text('dialog')
    snapshot('handoff')
    click('goto-turn',request['turn'])
    assert page.evaluate('document.activeElement.dataset.turn')==str(request['turn'])
    page.locator('.evidence summary').first.click()
    with patch('web_tools.read',return_value=dict(title='운임 안내',url=request['url'],
                                                text='울산 지역의 기본 배송비는 4000원입니다.')) as read:
        click('read-source')
        assert request['url'] in dialogs[-1]
        read.assert_not_called()
        accept[0]=True
        click('read-source')
        page.locator('.check-state').wait_for()
        read.assert_called_once()
        assert '3000원' in page.inner_text('.source-columns') and '4000원' in page.inner_text('.source-columns')
        assert '차이 발견' in page.inner_text('.check-state')
        snapshot('sources')
        page.set_viewport_size(dict(width=360,height=760))
        layout()
        click('close')
    page.set_viewport_size(dict(width=1280,height=860))
    click('new')
    page.set_input_files('#picture-file',dict(name='화면.png',mimeType='image/png',buffer=picture()))
    click('crop-picture')
    page.wait_for_selector('#detail-canvas')
    for key,value in [('x','100'),('y','110'),('w','360'),('h','160')]:
        page.fill('#crop-'+key,value)
    snapshot('crop')
    page.click('#apply-crop')
    assert page.evaluate('picture.photos.length')==2
    click('original-picture')
    assert page.evaluate('picture.photos.length')==1
    click('crop-picture')
    page.fill('#crop-w','9999')
    assert page.is_disabled('#apply-crop')
    page.fill('#crop-w','200')
    page.set_viewport_size(dict(width=320,height=730))
    layout()
    page.click('#apply-crop')
    click('enlarge')
    page.wait_for_function("()=>[...document.querySelectorAll('dialog img')].every(i=>i.naturalWidth)")
    assert page.evaluate("[...document.querySelectorAll('dialog img')].map(i=>i.naturalWidth)")==[512,200]
    click('close')
    page.set_viewport_size(dict(width=1280,height=860))
    click('remove-picture')
    release=threading.Event()
    def respond(*args,**kw):
        kw['on_event'](dict(delta='지금 첫 문장을 읽습니다. '))
        if not release.wait(10):
            raise TimeoutError('첫 본문 전달 확인 시간 초과')
        kw['on_event'](dict(delta='계속합니다.'))
        return dict(text='지금 첫 문장을 읽습니다. 계속합니다.',prompt_tokens=14,completion_tokens=10)
    spoken=[]
    audio=silent_audio()
    def speak(obj,req,*args):
        assert obj.piper_offline
        spoken.append(req['text'])
        return dict(audio='data:audio/wav;base64,'+base64.b64encode(audio).decode())
    with patch.object(case.hosts,'chat',side_effect=respond),patch.object(Integrations,'run',new=speak):
        try:
            click('speak-next')
            page.fill('#question','두 문장만 답해 주세요.')
            click('send')
            page.wait_for_function('()=>plays.length===1')
            assert case.desk.dispatch('job', {})['active'] is True
            page.wait_for_function('()=>busy?.active===true')
            with page.expect_response(lambda r:r.url==address+'api/voice' and
                                      bool(r.request.post_data_json.get('stop'))) as stopped:
                click('speak-next')
            assert stopped.value.ok and stopped.value.json()['done']
            assert case.desk.voice is None
            assert spoken==['지금 첫 문장을 읽습니다.']
        finally:
            release.set()
        page.wait_for_function('()=>thread>1&&!busy')
        assert len(spoken)==1
    page.locator('.activity summary').filter(has_text='응답 시간 분석').click()
    assert '생성 요청부터 첫 본문' in page.inner_text('.trace-grid')
    snapshot('trace')
    click('nav','tools')
    click('tool','whisper')
    wav=case.root/'임시.wav'
    wav.write_bytes(audio)
    page.fill('#tool-path',str(wav))
    segments=[dict(start_ms=0,end_ms=340,text='확정 안내'),dict(start_ms=500,end_ms=750,text='정정 사항')]
    mock=dict(text='안내',segments=segments,recording_sha256=hashlib.sha256(audio).hexdigest())
    with patch.object(case.desk.integrations,'run',return_value=mock):
        click('run-tool','whisper')
        page.wait_for_selector('[data-action=transcript]')
    click('transcript')
    page.set_input_files('#recording',dict(name='다른 음원.wav',mimeType='audio/wav',buffer=audio+b'1'))
    page.locator('#recording-state').filter(has_text='다른 파일').wait_for()
    assert page.is_disabled('[data-segment="0"]')
    page.set_input_files('#recording',str(wav))
    page.locator('#recording-state').filter(has_text='원본 확인 완료').wait_for()
    page.click('[data-segment="1"]')
    assert abs(page.evaluate('plays.at(-1)[0]')-.5)<.01
    page.fill('[data-edit="1"]','수정한 글')
    snapshot('transcript')
    page.set_viewport_size(dict(width=360,height=800))
    layout()
    with page.expect_download() as export:
        page.click('#transcript-export')
    saved=json.loads(export.value.path().read_text('utf8'))
    assert saved[1]==dict(**segments[1],correction='수정한 글')
    page.click('#transcript-apply')
    assert '수정한 글' in page.inner_text('dialog .read')
    assert not errors,errors
    print('원문 승인·수치 차이, 결정 이력, 확대·복원, 생성 도중 낭독·중지, 구간 이동·교정과 320/360px 통과')


if __name__=='__main__':
    case=DeskTests()
    case.setUp()
    server=center.make_server(case.desk,0)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    try:
        with sync_playwright() as pw:
            browser=pw.chromium.launch(executable_path=os.environ.get('CHROMIUM') or shutil.which('chromium'))
            page=browser.new_page(viewport=dict(width=1280,height=860))
            try:
                check(page,case,f'http://127.0.0.1:{server.server_port}/')
            except Exception:
                print(page.locator('body').inner_text()[-570:])
                raise
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()
        case.doCleanups()
