# Model Desk 통합 설치 프로그램

[Windows 11 x64용 설치 파일](https://github.com/Ulsancl/model-desk/releases/download/v2.2.0/ModelDesk-Setup-windows-x64.exe)을 실행하고 **모두 설치**를 누르면 Model Desk 2.2, 내장 SearXNG와 세 모델이 현재 Windows 계정에 설치된다. 최초 설치에는 인터넷 연결이 필요하다. 일부만 설치하려면 모델 이름 옆 체크를 해제한다. 나중에 같은 설치 파일로 원하는 모델만 추가할 수 있다.

**2.0 또는 2.1을 사용하고 있다면** 기존 센터를 먼저 종료한다. 모델 3개를 이미 설치했을 때는 각 모델의 체크를 해제하고 **Model Desk만 설치**를 선택한다. 새 버전은 2.2.0 폴더에 따로 설치된다. 이전 바로가기가 남아 있는 경우 **Model Desk 2.2** 및 **Model Desk Terminal 2.2**을 사용한다.

**Model Desk만 설치**에도 내장 검색이 포함된다. 설치 프로그램이 받는 제어센터 ZIP에 SearXNG와 실행 라이브러리가 들어 있어 Docker나 관리자 권한 없이 제어센터와 함께 시작·종료된다. 별도로 실행 중인 서버는 건드리지 않는다. 이전 버전에서 직접 설정한 서버 주소가 있다면 [검색 설정](../README.md#내장-웹-검색)을 확인한다.

![모델 3개가 선택된 설치 화면 예시](../docs/installer.png)

*2.2 설치 화면이다. PC 사양, 경로와 여유 공간은 예시다. 항목별 최대 용량에는 공용 파일이 포함된다. 실제 다운로드 예정 용량은 중복분과 이미 저장한 파일을 제외해 계산한다.*

## 새 기기 준비

- 세 모델의 기본 엔진이 사용하는 AMD GPU 아키텍처는 **gfx1151**이다. Ryzen AI Max+ 395와 Radeon 8060S, 시스템 메모리 128GB 구성을 권장한다. AMD 그래픽 드라이버는 사용자가 기기에 맞게 미리 설치한다. GPU나 메모리 경고가 나오면 대용량 다운로드 전에 사양부터 확인한다.
- 전체 다운로드는 약 **140GB (130.3GiB)** 다. 한 드라이브에 처음 설치할 때 프로그램이 확인하는 최소 여유 공간은 약 **136.7GiB** 다. 모델별 실행 캐시, 선택 도구와 작업 자료를 고려해 200GB 이상을 권장한다.
- 문서 폴더가 OneDrive에 연결돼 있으면 모델 파일도 동기화될 수 있다. 먼저 Windows에서 문서 폴더 위치를 확인한다. 모델 설치 경로에는 정션, 심볼릭 링크, 클라우드 재분석 지점이나 네트워크 드라이브를 사용할 수 없다. 로컬 NTFS 드라이브를 권장한다.
- 이전 기기의 대화와 자료는 자동 전송되지 않는다. 기존 PC에서 센터를 종료한 다음 `%LOCALAPPDATA%\ModelDesk` 전체를 안전한 곳에 백업한다. 새 PC에서는 센터를 닫고 원본을 보관한 상태에서 빈 데이터 폴더에 복사한다. 사용자 이름이 바뀌었다면 제어센터에서 모델 경로와 프로젝트 폴더를 다시 확인한다. 연결해 둔 프로젝트 원본은 따로 옮긴다.

## 설치 파일 확인

설치 EXE는 코드 서명이 없어 SmartScreen이 경고할 수 있다. [같은 릴리스의 SHA-256 파일](https://github.com/Ulsancl/model-desk/releases/download/v2.2.0/ModelDesk-Setup-windows-x64.exe.sha256)도 같은 폴더에 받은 뒤 그 폴더에서 PowerShell로 확인할 수 있다.

```powershell
$file = 'ModelDesk-Setup-windows-x64.exe'
$expected = ((Get-Content "$file.sha256" -Raw) -split '\s+')[0]
(Get-FileHash $file -Algorithm SHA256).Hash -eq $expected
```

결과가 `False`이면 실행을 중단하고 다운로드 출처와 파일을 확인한다. 설치 프로그램은 관리자 권한을 요구하지 않으며 Windows 드라이버, 레지스트리, 시스템 PATH를 변경하거나 브라우저 확장을 등록하지 않는다.

## 설치 경로와 복구

| 구성 | 기본 위치 |
|---|---|
| 제어센터 | `%LOCALAPPDATA%\Programs\ModelDesk\2.2.0` 안의 `Start.cmd`와 `Terminal.cmd` |
| Qwen4 35B | `%LOCALAPPDATA%\AtomicChat-Qwen4` |
| Mistral 5 Nano 95B | 문서 폴더의 `ChatGPT\로컬 모델` 아래 `Mistral-5-Nano-Fast`와 `Mistral-5-Nano-95B-Uncensored` |
| Glimmer 1.5 Turbo 30B | 문서 폴더의 `ChatGPT\로컬 모델\Glimmer-1.5-Turbo` |
| 공용 도구 | Qwen4 폴더 아래 `agent`, 사용자 홈의 `Tools\codex-io\v1.0.0`, 문서의 `ChatGPT\로컬 모델\Glimmer-Qwen4-벤치마크\engine` 등 |
| 설치 로그 및 다운로드 캐시 | `%LOCALAPPDATA%\ModelDeskSetup\install.log`와 같은 폴더의 `packages` |

- 중단한 다운로드는 대상 파일 옆의 `.part`에 남는다. 다시 실행하면 저장한 부분부터 검증하므로 진행률이 처음부터 올라갈 수 있다. 분할된 가중치는 조각마다 SHA-256을 확인하고 전체 검증까지 마친 뒤 최종 이름으로 저장한다.
- 이름이 같은 다른 가중치나 런타임이 있으면 해당 경로를 알려 주고 중단한다. 모델과 센터를 닫고 해당 파일을 다른 폴더에 백업한 뒤 다시 시도한다. 실행기와 사용자 설정은 충돌 시 기존 파일을 유지하거나 변경 전 `.bak`을 남긴다. Chrome IO 경로를 현 PC에 맞추며 최초 설치에도 백업 안내가 나올 수 있다.
- 로그에는 사용자 폴더 경로가 포함될 수 있다. 공유하기 전에 개인 정보를 확인한다. 설치를 마치고 모든 창을 닫으면 `packages` 안의 다운로드 캐시를 비워도 된다. 다음 설치 때 필요한 파일을 다시 받는다.
- 바로가기가 이미 있으면 덮어쓰지 않는다. 새 버전이 열리지 않으면 위 경로의 `Start.cmd`를 직접 실행한다. [모델 시작과 웹·터미널 사용법](../README.md)을 참고한다.

## 공급 파일과 빌드

[versions.json](versions.json)에 세 모델의 소스 커밋, 파일 트리 해시, 제어센터 ZIP과 AMD 장치 데이터 해시를 고정했다. [Qwen4](https://github.com/Ulsancl/qwen4-local-setup), [Mistral](https://github.com/Ulsancl/mistral-5-nano-setup), [Glimmer](https://github.com/Ulsancl/glimmer-1.5-setup)의 실행기와 릴리스 목록을 설치 프로그램에 넣고 대용량 파일은 설치 시 각 저장소의 v1.0.0 릴리스에서 받는다. 제어센터는 model-desk v2.2.0 ZIP을 사용한다.

Glimmer의 기존 개발 PC 전용 경로를 로컬 설치 경로로 바꾸고 [AMD ROCm 10.1.0 장치 패키지](https://stable.repo.amd.com/rocm/core/whl-next/rocm-sdk-device-gfx1151/)에서 gfx1151용 BLAS 데이터만 추출한다. Mistral의 Python 모듈 경로를 보완하고 누락된 Visual C++ 라이브러리는 검증한 런타임에서 가져온다. Mistral만 선택해도 공용 파일을 얻기 위해 Qwen4의 엔진 ZIP을 받는다. 선택하지 않은 모델의 가중치는 받지 않는다.

Windows x64용 Python 3.12와 Tcl/Tk를 준비하고 저장소 최상위에서 실행한다.

```powershell
python -m pip install pyinstaller==6.16.0
python installer/package_desk.py
python installer/build.py --prepare-only
$env:MODELDESK_SETUP_SOURCES = 'build/payload'
$env:MODELDESK_TEST_UI = '1'
python -m unittest discover -s tests -p "test_installer*.py"
python tests/check_installation.py --desk-archive dist/ModelDesk-windows-x64.zip
python installer/build.py
Start-Process .\dist\ModelDesk-Setup-windows-x64.exe -ArgumentList '--self-test' -Wait -PassThru
```

`package_desk.py`는 v2.0.0의 검증된 실행 환경과 터미널 패키지 두 개, 내장 SearXNG와 현재 소스를 조합해 ZIP을 생성한다. 배포용 ZIP은 Linux에서 빌드한다. 소스를 바꿔 새 릴리스를 준비할 때는 빌드한 ZIP의 SHA-256과 크기, 배포할 태그를 `versions.json`에 반영한 다음 EXE를 빌드한다.

[package_search.py](package_search.py)는 SearXNG 소스와 [search-lock.json](search-lock.json)에 고정한 Windows x64용 wheel을 다운로드하고 파일별 SHA-256을 검증한다. `build/search`에 내려받은 원본을 캐시한다. Windows 호환 변경과 설정, 원본 소스 ZIP도 동봉한다. [오픈소스 고지](../THIRD_PARTY.md)를 참고한다. 소스 저장소 자체에는 실행용 런타임이 없다.

Windows에서 패키지를 새 폴더에 풀어 자동 시작, 인증, 기존 서버 전환, 정상 종료와 강제 종료를 확인할 수 있다. 마지막 명령에 `--live`를 추가하면 공개 검색어 `Python documentation`으로 실제 결과도 확인한다.

```powershell
python -m zipfile -e dist/ModelDesk-windows-x64.zip "한글 테스트"
python tests/check_bundled_search.py "한글 테스트/ModelDesk"
```

통합 테스트는 임시 폴더에 실제 배포 런타임과 작은 GGUF 대체 파일을 사용한다. Windows Server 테스트 환경에서는 Windows 11 버전 검사를 생략한다. 설치 후 제어센터 구동, Windows에서 내장 검색 시작과 종료, 모델 경로 인식, 재설치를 확인한다. EXE의 `--self-test`는 설치 화면을 열고 다운로드 전에 종료한다. 실제 140GB 전체 다운로드와 Radeon 8060S에서의 추론은 별도 실기 검증이 필요하다.
