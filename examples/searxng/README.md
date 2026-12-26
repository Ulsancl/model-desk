# SearXNG를 내 PC에서 사용하기

Docker Desktop을 설치하고 실행한 뒤, 이 폴더에서 PowerShell을 여세요. 아래 명령은 현재 PowerShell 세션에서만 사용할 임의 키를 만들고 서비스를 시작합니다.

```powershell
$env:SEARXNG_SECRET = [guid]::NewGuid().ToString("N") + [guid]::NewGuid().ToString("N")
docker compose up -d
```

Model Desk의 검색 서비스에서 SearXNG를 선택하고 주소를 `http://127.0.0.1:8888`로 지정합니다. 처음 실행할 때는 컨테이너 이미지 다운로드와 서비스 준비에 시간이 걸립니다. 특정 버전을 쓰려면 시작 전에 `SEARXNG_TAG` 환경 변수에 공식 이미지 태그를 지정하세요.

이 예시는 호스트의 루프백에만 연결됩니다. Model Desk는 입력한 검색어를 로컬 서비스의 `/search`로 보냅니다. SearXNG는 검색어를 설정된 외부 검색 엔진으로 전달합니다. JSON 응답이 허용되어야 합니다.

같은 PowerShell에서 `docker compose down`을 실행하면 서비스를 종료하고 컨테이너를 제거합니다. 새 PowerShell에서는 먼저 위 키 생성 명령을 다시 실행하세요.
