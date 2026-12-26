# 배포 파일과 라이선스

Windows 배포판의 실행 환경 구성은 다음과 같다. 소스 전용 ZIP에는 runtime 폴더가 없다.

| 구성 | 출처 | 배포판 내 라이선스 |
|---|---|---|
| CPython 3.14.11 embedded x64 | https://www.python.org/ftp/python/3.14.11/python-3.14.11-embed-amd64.zip | runtime/LICENSE.txt |
| Node.js 24.24.0 LTS x64 및 npm | https://nodejs.org/dist/v24.24.0/node-v24.24.0-win-x64.zip | runtime/node/LICENSE 및 node_modules 내부 |
| uv·uvx 0.14.0 win_amd64 | https://pypi.org/project/uv/0.14.0/#files | runtime/uv/LICENSE-MIT, LICENSE-APACHE |
| Pretendard Variable 1.3.9 | https://github.com/orioncactus/pretendard | licenses/Pretendard.txt |
| Lucide 아이콘 1.96.0 | https://github.com/lucide-icons/lucide | licenses/Lucide.txt |

공식 배포 원본 파일에 대한 SHA-256 대조값은 아래와 같다.

```text
52b9775fe08eb7344068fb2ea161482cd78fdccbbe921603271cd60aaaec5964  python-3.14.11-embed-amd64.zip
97cde0e6f2bfc44422cdb37ea507ca06f257b8bd70852ee532d44684e46561fc  node-v24.24.0-win-x64.zip
bf2aa77b0798ddc74520593c4a89f37deca603761eec08a792587a934f42ecb3  uv-0.14.0-py3-none-win_amd64.whl
```

모델 본체와 도구별 추가 패키지는 해당 프로젝트의 사용 조건을 따른다. 각 도구의 소스와 모델 카드 링크는 README.md에 있다.

## Model Desk 2.1

Windows ZIP의 `runtime/terminal`에는 [prompt_toolkit 3.0.52](https://pypi.org/project/prompt-toolkit/3.0.52/)와 [wcwidth 0.2.13](https://pypi.org/project/wcwidth/0.2.13/) 및 각 배포본의 LICENSE가 포함된다. 빌드 시 확인하는 해시는 `installer/package_desk.py`에 있다.

사용자가 선택하면 [Crawl4AI](https://github.com/unclecode/crawl4ai), [Playwright MCP](https://github.com/microsoft/playwright-mcp), [Docling](https://github.com/docling-project/docling), [pywhispercpp](https://github.com/absadiki/pywhispercpp), [Piper](https://github.com/OHF-Voice/piper1-gpl), [Mem0](https://github.com/mem0ai/mem0)와 종속 패키지를 별도 프로세스로 실행한다. 해당 패키지는 Windows ZIP에 포함되지 않는다.

- Whisper 기본 모델은 [ggml-base.bin](https://huggingface.co/ggerganov/whisper.cpp)이다.
- Piper 기본 모델은 [한국어 KSS medium](https://huggingface.co/rhasspy/piper-voices/blob/main/ko/ko_KR/kss/medium/MODEL_CARD)이다. 학습 데이터셋은 CC BY-NC-SA 4.0이다. 상업용으로 쓰기 전에 모델과 데이터셋 사용 조건을 확인한다.
- Mem0의 로컬 임베딩은 [다국어 MiniLM](https://huggingface.co/Qdrant/paraphrase-multilingual-MiniLM-L12-v2-onnx-Q)을 사용한다.

## Model Desk 2.2

Windows ZIP에 [SearXNG 351ea65e](https://github.com/searxng/searxng/tree/351ea65e19c2849dfb6538d44c242e0ac6a489d4)를 별도 프로세스로 포함한다. SearXNG 및 이를 구동하는 `search_worker.py`는 AGPL-3.0-or-later로 배포한다. 저작자와 라이선스 전문은 `runtime/search/AUTHORS.rst`와 `runtime/search/LICENSE`에 있다.

- `runtime/search/corresponding-source`에는 [원본 소스 ZIP](https://codeload.github.com/searxng/searxng/zip/351ea65e19c2849dfb6538d44c242e0ac6a489d4), 빌드 스크립트, 패키지 잠금 파일과 설정이 들어 있다. 실제 실행하는 수정 소스도 `runtime/search/searx`와 `search_worker.py`로 제공한다.
- Model Desk 변경 사항(2026-12-26)은 Windows에서 사용할 수 없는 Unix 계정 정보 로깅 제거, 버전 정보 고정, 검색 엔진과 JSON 출력 설정 및 로컬 전용 실행기다. [빌드 방법](https://github.com/Ulsancl/model-desk/blob/v2.2.0/installer/README.md)에서 같은 버전을 재구성할 수 있다.
- Waitress 등 동봉된 Python 라이브러리의 정확한 버전, PyPI 배포 경로와 SHA-256은 `installer/search-lock.json`에, 각 배포본의 메타데이터와 동봉 라이선스는 `runtime/search`의 해당 `.dist-info` 폴더 등에 있다.
