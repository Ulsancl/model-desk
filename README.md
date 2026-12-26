# Model Desk · 로컬 모델 통합 제어센터

**Windows 11 x64용** · Qwen4, Mistral 5 Nano, Glimmer 1.5 Turbo

**[Windows 실행 패키지 다운로드](https://github.com/Ulsancl/model-desk/releases/latest/download/ModelDesk-windows-x64.zip)** · [릴리스 및 변경 내역](https://github.com/Ulsancl/model-desk/releases)

일반 사용자는 릴리스의 `ModelDesk-windows-x64.zip`을 받으면 됩니다. GitHub에서 자동으로 만드는 소스 ZIP에는 실행용 런타임이 빠져 있습니다.

![Model Desk 통합 제어센터](docs/dashboard.png)

## 처음 실행하기

1. 배포판 ZIP을 `C:\AI`처럼 짧은 로컬 경로에 **모두 압축 해제**한다. `runtime`과 `static`은 그대로 둔다.
2. **Start.cmd**를 더블클릭한다. 실행 창은 열어 둔다. 기본 브라우저가 열리지 않으면 같은 PC에서 [제어센터 열기](http://127.0.0.1:18943/)를 누른다.
3. 모델 카드에 **경로 확인**이 표시되면 **경로 설정**을 누르고 아래 설치 폴더를 지정한다. GitHub에서 받은 소스만 있는 폴더와 실제 모델 설치 폴더를 구분한다. 카드를 눌러 설치 안내를 열 수 있다.
4. **모델 시작**을 누른다. 처음에는 하나만 실행한다. **빠른 대화**에서 모델을 골라 질문한다. Enter로 전송하고 Shift+Enter로 줄을 바꾼다.
5. 사용이 끝나면 왼쪽 아래 **전원 버튼**으로 종료한다. 브라우저 탭만 닫으면 센터가 계속 실행된다. 실행 중인 작업이 끝난 뒤 종료한다.

이 배포판에 제어센터 실행용 Python, Node.js와 npm, uv와 uvx가 들어 있다. 기존 설치본의 엔진·가중치·드라이버는 따로 필요하다. 선택한 도구의 패키지, 언어 서버, 임베딩 모델은 첫 실행 시 인터넷으로 내려받는다. 제어센터를 열거나 모델에 질문하는 데 클라우드 API 키는 필요 없다.

## 자동으로 찾는 폴더

| 모델 | 원본 설치본의 기본 위치 | 실행 방식 |
|---|---|---|
| [Qwen4](https://github.com/Ulsancl/qwen4-local-setup) | `%LOCALAPPDATA%\AtomicChat-Qwen4` | Gufo 8060S 원본 Q8_0 + DFlash2, 포트 18086 |
| [Mistral 5 Nano](https://github.com/Ulsancl/mistral-5-nano-setup) | 문서 아래 `ChatGPT\로컬 모델\Mistral-5-Nano-Fast` | 기존 host_code.py의 Turbo Long + MTP, 포트 18284 |
| [Glimmer 1.5](https://github.com/Ulsancl/glimmer-1.5-setup) | 문서 아래 `ChatGPT\로컬 모델\Glimmer-1.5-Turbo` | 설치본의 Python과 glimmer.py로 Q4_U + Gufo2-Long을 전용 세션에서 구동 |

- RAM을 함께 쓰는 8060S 환경을 고려해 센터가 직접 실행한 대형 모델은 한 번에 하나로 제한했다. 모델을 바꿀 때 기존 모델을 종료할지 확인한다. 추론 캐시는 종료하면 사라지지만 저장된 대화와 자료는 남는다.
- **이미 실행 중인 Qwen4와 미스트랄**은 모델 식별자를 확인한 뒤 연결할 수 있다. 다른 프로그램에서 시작한 모델은 그 프로그램에서 종료해야 한다. Qwen4의 LoRA를 쓰려면 원래 제어센터에서 먼저 적용한다. Qwen4의 직접 실행 경로는 원본 프로필을 사용한다.
- **Glimmer**는 외부 BF16 API를 요구하지 않는다. 기존 Glimmer 창이 켜져 있다면 먼저 종료한다. 다른 Gufo 또는 llama-server 프로세스가 남아 있으면 원본 Glimmer의 동시 실행 검사에 걸릴 수 있다.
- 공통 대화는 텍스트 입력과 도구가 추출한 자료를 사용한다. 기존 각 모델의 전용 코딩 터미널, 비전 화면, LoRA 관리 기능은 원래 프로그램에서 계속 쓸 수 있다.

## 세 모델로 같은 자료 검토하기

1. **도구함 → 문서 변환**에서 HWPX, 엑셀 또는 PDF를 선택한다. 스캔본은 필요할 때 OCR을 켠다.
2. 결과에서 표와 숫자가 맞는지 확인하고 **저장 후 첨부**를 누른다. 텍스트·Markdown은 공유 자료함에서 바로 추가할 수 있다.
3. Qwen4에 “이 문서에서 납기와 예외 조항을 찾아 원문과 함께 표로 만들어 줘”라고 요청한다.
4. 같은 대화 아래에서 미스트랄을 골라 “앞선 표와 원문을 비교해서 빠진 예외를 찾아 줘”라고 요청한다. 전환을 확인한다.
5. 모델 선택을 Glimmer로 바꾸고 “두 답변이 서로 다른 부분만 근거와 함께 정리해 줘”라고 요청한다.

대화 중에는 앞선 질문·답변과 현재 선택한 자료만 보낸다. 첨부는 칩의 ×로 해제하기 전까지 유지된다. 개별 자료 최대 8 MiB, 질문과 첨부 합계 최대 8 MiB, 최대 20개이다. 실제 문맥 한도와 토큰 수는 모델별로 다르다. 기본 출력은 추론 포함 8,192토큰이며 설정에서 늘릴 수 있다.

## 공통 도구

| 메뉴 | 동작과 사용 조건 |
|---|---|
| [문서 변환](https://github.com/chrisryugj/kordoc) | kordoc 4.26.15로 100 MiB 이하 문서를 Markdown으로 변환한다. |
| [폴더 색인·문서 검색](https://github.com/tobi/qmd) | QMD 2.9.0이 Markdown 폴더를 [Qwen3 Embedding Q8_0](https://huggingface.co/Qwen/Qwen3-Embedding-0.6B-GGUF)으로 색인한다. 첫 색인 시 약 610 MiB를 받는다. 최근 색인한 한 폴더를 검색하며 원문 변경 후 다시 색인한다. 자료함에 있는 자료는 Markdown으로 내려받아 폴더에 넣을 수 있다. |
| [코드 요약](https://github.com/yamadashy/repomix) | Repomix 1.19.0이 코드 구조를 뽑는다. 함수 본문이 생략될 수 있다. |
| [심볼 탐색](https://github.com/oraios/serena) | Serena MCP의 find_symbol을 호출해 함수·클래스 위치를 조회한다. 프로젝트 언어 서버가 필요할 수 있다. |
| [근거 재정렬](https://huggingface.co/BAAI/bge-reranker-v2-m3) | 선택한 자료를 [BGE-M3](https://huggingface.co/BAAI/bge-m3)로 검색하고 재정렬한다. CPU 사용, 첫 실행 시 모델 약 4.5 GB와 별도 환경 설치. 여유 디스크 10 GB 이상 권장. 32 MiB 이하, 최대 96개 구간을 뽑아 상위 12개를 재정렬해 최대 5개를 표시한다. |
| [도구 호출 평가](https://github.com/SeraphimSerapis/tool-eval-bench) | 3.3.0의 short 모의 도구 시나리오 15개를 실행한다. Qwen4는 top_p 0.90과 0.95를 선택할 수 있다. 모델이나 엔진이 도구 호출 규격을 지원하지 않으면 실패가 기록될 수 있다. |
| 질문 세트 평가 | `examples/check-ko.jsonl`을 불러오면 바로 세 문항을 시험할 수 있다. 한 번에 1~20문항, 앞뒤 공백을 제외한 문자열 일치를 본다. [KHAT](https://github.com/comsa33/khat) 문항은 수정·제외 목록을 반영하고 같은 bundle_id의 원문을 복원한 후 공통 근거 문서로 선택한다. 공식 채점기와 원문은 들어 있지 않다. |

도구는 사용자가 **실행**을 누를 때 동작한다. 대화 모델에 파일 수정이나 임의 명령 실행 권한을 주지 않는다. 외부 도구 결과는 직접 확인한 뒤 첨부한다. 문서 변환과 코드 요약 등 명령행 도구의 출력은 2 MiB 제한이 있다. 긴 작업은 완료될 때까지 앱을 열어 둔다.

## 성능과 저장 위치

- **성능 기록**에서 이 센터의 대화별 전체 응답 시간, 입력·출력·캐시 토큰, 엔진 생성 속도, 초안 채택률을 확인한다. 엔진이 보내지 않은 수치는 —로 표시한다. 최근 100건을 CSV로 받을 수 있다. Gufo Dashboard의 별도 프록시 없이 응답의 통계를 직접 읽는다.
- 모델별 상단 수치는 응답한 전체 시간에 대한 출력 토큰 비율이다. 캐시 상태와 추론 강도를 맞춘 뒤 비교한다. 도구 평가와 질문 세트 실험은 결과에서 따로 저장한다.
- 저장 위치는 `%LOCALAPPDATA%\ModelDesk`다. 대화와 자료는 암호화하지 않은 SQLite DB, QMD 색인과 도구 데이터는 tools 하위 폴더에 있다. 공유 자료를 삭제해도 별도 QMD 색인 또는 이미 생성된 답변에 해당 내용이 남을 수 있다. npm·uv·Hugging Face는 각자 캐시를 사용한다.
- 로컬 PC에서만 접속한다. 실행 파일과 스크립트는 신뢰하는 모델 설치본을 사용하고, 신뢰하는 코드 프로젝트만 분석한다. 네트워크 공개, 포트 포워딩, 외부 프록시는 피한다.

## 문제가 있을 때

**환경설정**에서 누락된 파일과 폴더를 확인하고 **진단 결과 저장**으로 모델과 도구 상태를 내보낸다. 설치 경로가 포함될 수 있으니 외부에 보내기 전에 확인한다.

- 시작 실패 시 Qwen4의 `gufo\state\center-launch.log`, 미스트랄의 `logs\center.log`와 `logs\fast.log`, Glimmer의 `logs\center-*.log`를 확인한다.
- 18943 포트가 사용 중이면 기존 창을 확인한다. 다른 포트가 필요하면 센터 폴더에서 `runtime\python.exe -I -B -X utf8 center.py --port 18944`로 실행한다.
- 대화가 비어 있으면 추론 강도를 낮추거나 최대 출력을 늘린다. 자료가 크면 먼저 발췌해 첨부한다.
- 원본 실행기에서 정상 구동되는지 먼저 확인한다. GPU 드라이버와 ROCm 의존성은 모델 설치본 설정을 따른다.

## 소스와 검증

Python 3.10 이상에서 `python center.py`로 실행할 수 있다. 모델 자동 시작은 Windows 기준이다. Python 표준 라이브러리 테스트는 `python -m unittest discover -s tests`로, Chromium과 Playwright가 준비된 경우 모의 모델 화면 테스트는 `python tests/check_browser.py`로 실행한다.

Linux에서 모의 모델 세 종류의 전환·대화·저장 및 HTTP 보호 검사를 통과했다. 실제 파일로 kordoc, QMD, Repomix, Serena를 확인했고 도구 평가는 모의 서버로 확인했다. Windows 8060S 실기, 실제 모델 3종 추론과 BGE 대형 가중치 추론은 검증하지 않았다.
