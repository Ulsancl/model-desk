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
