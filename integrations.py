"""Optional open-source tools. Start only on user request, never from model output."""
from __future__ import annotations
import base64
import hashlib
from itertools import chain
import json
import platform
from pathlib import Path
import tempfile
import threading
from urllib.request import urlopen

from shared_tools import _kill, _native, _process
from workflows import check_cancel
from multimodal import checked_wav, SpeechBuffer

PACKAGES = {
    'mem0': ('mem0ai==2.2.1', 'fastembed==0.10.0'),
    'whisper': ('pywhispercpp==1.5.1', 'miniaudio==1.73'),
    'piper': ('piper-tts==1.9.2',),
    'docling': ('docling==2.159.2',),
}
ACTIONS = tuple(PACKAGES) + ('searxng', 'playwright', 'crawl4ai')
PREFS = dict(managed_search=True, memory=True, mem0=False, provider='auto', searxng='http://127.0.0.1:8888',
             whisper='', piper='')
PROVIDERS = ('auto', 'searxng', 'wiki', 'duckduckgo')
_VOICE = 'ko_KR-kss-medium.onnx'
_DOWNLOADS = {
    'ggml-base.bin': ('ggerganov/whisper.cpp/resolve/main/', 147951465,
                      '60ed5bc3dd14eea856493d334349b405782ddcaf0028d4b5df4088345fba2efe'),
    _VOICE: ('rhasspy/piper-voices/resolve/main/ko/ko_KR/kss/medium/', 63221984,
             '4c734a734ae97d708ef94f147ad920d92b625a8a195b2c045ab3064c29ee0281'),
    _VOICE+'.json': ('rhasspy/piper-voices/resolve/main/ko/ko_KR/kss/medium/', 6222,
                     'e48e17b31111ab49e1f2f22cd93954fb0cfdd22a5df338673ef776fd4d4d6508'),
}


def local_path(value, extensions, maximum=None):
    if not isinstance(value, str) or not value.strip():
        raise ValueError('로컬 파일 경로가 필요합니다.')
    path = Path(value.strip().strip('"'))
    if (not path.is_absolute() or str(path).startswith(('\\\\','//')) or
            path.suffix.lower() not in extensions or not path.is_file() or path.is_symlink()):
        raise ValueError('지원하는 로컬 파일을 선택하세요. ' + ', '.join(sorted(extensions)))
    if maximum and path.stat().st_size > maximum:
        raise ValueError('100 MiB 이하의 파일을 선택하세요.')
    return str(path)


def preferences(previous, updates):
    from web_tools import endpoint
    values = {**previous, **updates}
    if (values.keys() != PREFS.keys() or values['provider'] not in PROVIDERS or
            any(type(values[k]) is not bool for k in ('memory','mem0','managed_search'))):
        raise ValueError('기억과 검색 설정을 확인하세요.')
    values['searxng'] = endpoint(values['searxng'])
    for name,ext in (('whisper','.bin'),('piper','.onnx')):
        if name in updates and updates[name] != '':
            values[name] = local_path(updates[name], (ext,))
            if name == 'piper':
                local_path(values[name]+'.json',('.json',))
    return values


def _weights(root, name, cancel, *, offline=False):
    path = root / name
    base, size, expected = _DOWNLOADS[name]
    if path.is_file() and path.stat().st_size == size:
        digest = hashlib.sha256()
        with path.open('rb') as stream:
            for block in iter(lambda: stream.read(1024**2), b''):
                check_cancel(cancel)
                digest.update(block)
        if digest.hexdigest() == expected:
            return str(path)
    if offline:
        raise ValueError('로컬 Piper 음성 모델이 준비되지 않았습니다. 환경설정에서 모델을 선택하세요.')
    root.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    with tempfile.TemporaryDirectory(dir=root) as folder:
        temp = Path(folder)/name
        with urlopen('https://huggingface.co/'+base+name, timeout=90) as stream, temp.open('xb') as out:
            for block in iter(lambda: stream.read(1024**2), b''):
                check_cancel(cancel)
                if out.tell()+len(block)>size:
                    raise ValueError('음성 모델의 크기가 다릅니다.')
                out.write(block)
                digest.update(block)
        if digest.hexdigest() != expected or temp.stat().st_size != size:
            raise ValueError('음성 모델 SHA-256 확인 실패 · '+name)
        temp.replace(path)
    return str(path)


def _timecode(ms):
    minutes, rem = divmod(ms, 60000)
    seconds, millis = divmod(rem, 1000)
    return f'{minutes:02}:{seconds:02}.{millis:03}'


def transcript(raw):
    """Accept plain output from earlier workers, validate new frames before displaying them."""
    if not raw.startswith('WHISPER1'):
        return dict(text=raw)
    error = '받아쓰기 구간이 잘렸거나 올바르지 않습니다. 다시 시도하세요.'
    try:
        marker, body = raw.split('\n', 1)
        packet = json.loads(body)
    except (ValueError, RecursionError):
        raise ValueError(error) from None
    if (marker != 'WHISPER1' or not isinstance(packet, dict) or type(packet.get('count')) is not int
            or not isinstance(packet.get('segments'), list) or not packet['segments']
            or len(packet['segments']) != packet['count']):
        raise ValueError(error)
    rows, previous = [], 0
    for row in packet['segments']:
        if not isinstance(row, dict) or row.keys() != {'start_ms', 'end_ms', 'text'}:
            raise ValueError(error)
        start, end, text = row['start_ms'], row['end_ms'], row['text']
        if (type(start) is not int or type(end) is not int or not previous <= start <= end <= 1800000
                or not isinstance(text, str) or not text.strip()):
            raise ValueError(error)
        rows.append(f'[{_timecode(start)}–{_timecode(end)}] {text.strip()}')
        previous = start
    return dict(text='\n'.join(rows), segments=packet['segments'])


class Integrations:
    def __init__(self, root, *, piper_offline=False):
        self.root = Path(root).resolve()
        self.piper_offline = piper_offline

    def _worker(self, request, cancel=None):
        action = request['action']
        offline = action == 'piper' and self.piper_offline
        bundled = Path(__file__).resolve().parent / 'runtime/uv/uv.exe'
        uv = str(bundled) if offline and bundled.is_file() else _native('uv')
        if not uv:
            raise ValueError('uv를 포함한 Windows 실행 패키지를 확인하세요.')
        self.root.mkdir(parents=True, exist_ok=True)
        env = dict(MEM0_TELEMETRY='False', HF_HUB_DISABLE_TELEMETRY='1',
                   DO_NOT_TRACK='1', HF_HUB_DISABLE_XET='1', UV_NO_PROGRESS='1',
                   FASTEMBED_CACHE_PATH=str(self.root/'fastembed'), UV_SYSTEM_CERTS='true',
                   MEM0_DIR=str(self.root/'mem0'))
        argv = [uv, 'run', '--no-config','--isolated','--no-project','--python','3.12']
        if offline:
            argv += ['--offline', '--no-python-downloads']
        if action == 'docling' and platform.system() == 'Linux' and platform.machine() == 'x86_64':
            # Keep CUDA out of CPU-only Linux source runs.
            for wheel, digest in (
                ('torch-2.9.1', '7417d8c565f219d3455654cb431c6d892a3eb40246055e14d645422de13b9ea1'),
                ('torchvision-0.24.1', '48ff40694812292f1f75cddb517f9eef224a2e8388798a0aa191e27bf159fc5d')):
                argv += ['--with', 'https://download-r2.pytorch.org/whl/cpu/'+wheel+
                         '%2Bcpu-cp312-cp312-manylinux_2_28_x86_64.whl#sha256='+digest]
        for pkg in PACKAGES[action]:
            argv.extend(['--with',pkg])
        with tempfile.TemporaryDirectory(dir=self.root) as work:
            output = Path(work)/'result'
            argv += ['python','-I','-B','-X','utf8',str(Path(__file__).with_name('local_worker.py')),str(output)]
            with _process(argv, work, 1200, env, interactive=True) as proc:
                finished = threading.Event()
                def watch():
                    while not finished.wait(.2):
                        if cancel and cancel.is_set():
                            _kill(proc)
                            break
                threading.Thread(target=watch,daemon=True).start()
                try:
                    proc.stdin.write(json.dumps(request,ensure_ascii=False).encode())
                    proc.stdin.close()
                    while proc.stdout.read(16384):
                        pass
                    check_cancel(cancel)
                finally:
                    finished.set()
            if not output.is_file() or output.stat().st_size < 1:
                raise ValueError('결과가 없습니다. 입력 파일을 확인하세요.')
            if action == 'piper':
                if output.stat().st_size > 20*1024**2:
                    raise ValueError('생성된 음성이 너무 깁니다. 문장을 나눠 주세요.')
                return 'data:audio/wav;base64,'+base64.b64encode(checked_wav(output.read_bytes())).decode()
            if output.stat().st_size > 8*1024**2:
                raise ValueError('문서 변환 결과가 8 MiB를 넘습니다. 파일을 나눠 주세요.')
            return output.read_text('utf-8')

    def speak_sentences(self, deltas, prefs, cancel=None):
        """Explicit opt-in only. Yield each finished local WAV before asking for more text."""
        buf = SpeechBuffer()
        end = object()
        try:
            check_cancel(cancel)
            for delta in chain(deltas, (end,)):
                check_cancel(cancel)
                sentences = buf.feed('', final=True) if delta is end else buf.feed(delta)
                for sentence in sentences:
                    check_cancel(cancel)
                    packet = self.run(dict(action='piper', text=sentence), prefs, [], cancel)
                    check_cancel(cancel)
                    yield packet
                check_cancel(cancel)
        finally:
            buf.cancel()

    def recall(self, query, memories, cancel=None):
        if not memories:
            return []
        ids = json.loads(self._worker(dict(action='mem0',notes=memories,query=query[:1500]),cancel))
        lookup = {n['id']:n for n in memories}
        return [lookup[i] for i in ids if i in lookup][:8]

    def run(self, req, prefs, memories, cancel=None):
        action = req['action']
        check_cancel(cancel)
        if action in ('crawl4ai','playwright','searxng'):
            import web_tools
            if action=='searxng':
                rows = web_tools.search(req['query'],action,prefs['searxng'],cancel)
            else:
                rows = [web_tools.read(req['url'],action,self.root,cancel)]
            if not rows:
                raise ValueError('검색 결과가 없습니다.')
            return dict(text='\n\n'.join(f"{r['title']}\n{r['url']}\n{r['text']}" for r in rows))
        if action == 'mem0':
            if not memories or not req.get('query','').strip():
                raise ValueError('먼저 공통 기억을 저장하고 검색어를 입력하세요.')
            notes = self.recall(req['query'],memories,cancel)
            return dict(text='\n'.join(f"#{n['id']} · {n['text']}" for n in notes))
        data = dict(action=action)
        if action in ('docling','whisper'):
            exts = (('.wav','.flac','.ogg','.mp3') if action=='whisper' else
                    ('.docx','.xlsx','.pptx','.pdf','.png','.jpg','.jpeg','.md','.txt','.csv','.html'))
            data['path'] = local_path(req['path'],exts,100*1024**2)
        if action == 'whisper':
            data['model'] = (local_path(prefs['whisper'],('.bin',)) if prefs['whisper']
                             else _weights(self.root/'models','ggml-base.bin',cancel))
            # A reselected local recording must match the original before seeking.
            def fingerprint():
                h=hashlib.sha256()
                with Path(data['path']).open('rb') as source:
                    for block in iter(lambda:source.read(1024**2),b''):
                        check_cancel(cancel)
                        h.update(block)
                return h.hexdigest()
            if req.get('playback_metadata') is not True:
                return transcript(self._worker(data,cancel))
            original=fingerprint()
            answer=transcript(self._worker(data,cancel))
            if answer.get('segments'):
                if fingerprint()!=original:
                    raise ValueError('받아쓰기 중 녹음 파일이 바뀌었습니다. 다시 선택하세요.')
                answer['recording_sha256']=original
            return answer
        if action == 'piper':
            text = req['text'].strip()
            if not 1 <= len(text) <= 1500:
                raise ValueError('읽을 문장을 1~1,500자로 입력하세요.')
            if prefs['piper']:
                model = local_path(prefs['piper'],('.onnx',))
                local_path(model+'.json',('.json',))
            else:
                model = _weights(self.root/'models',_VOICE,cancel,offline=self.piper_offline)
                _weights(self.root/'models',_VOICE+'.json',cancel,offline=self.piper_offline)
            return dict(text='음성을 만들었습니다.',audio=self._worker(dict(data,model=model,text=text),cancel))
        return dict(text=self._worker(data,cancel))
