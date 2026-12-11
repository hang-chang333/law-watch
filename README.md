# 법규 모니터링 (삼우 당진공장)

국가법령정보센터 공공 API로 사업장에 적용되는 환경·안전 법령의 개정을 매일 아침 조회해,
우리 사업장 관련 개정만 골라 보여주는 사이트입니다. Claude 없이 돌아갑니다.

## 폴더 구성

| 파일 | 내용 |
|---|---|
| `law_watch.py` | 조회·변경 감지·관련도 분류·사이트 생성 프로그램 (파이썬 표준 라이브러리만 사용) |
| `config.json` | 감시 법령, 사업장 정보(종별·공정), 관련/무관 키워드 |
| `site/` | 사이트 화면 원본 (index.html, 로고) |
| `docs/` | 만들어진 사이트. 이 폴더가 웹에 올라감 |
| `state/state.json` | 어제까지의 조회 기록 (변경 감지용, 지우지 말 것) |
| `.github/workflows/daily.yml` | GitHub에서 매일 06:46 자동 실행 설정 |
| `run_daily.bat` | 회사 PC에서 돌릴 때 쓰는 실행 파일 |

## 방법 A. GitHub Pages (권장, PC 꺼져 있어도 됨)

1. github.com 가입 후 오른쪽 위 `+` > `New repository`
   - 이름: `law-watch`, **Public** 선택 (무료 Pages는 공개 저장소만 가능), Create
2. 저장소 화면의 `uploading an existing file` 클릭, 이 폴더 안의 내용을 전부 끌어다 놓고 `Commit changes`
   - `.github` 폴더는 탐색기에서 숨김일 수 있음. 보이지 않으면 아래 3-1 참고
3. `Settings` > `Secrets and variables` > `Actions` > `New repository secret`
   - Name: `LAW_OC`, Secret: `samwooehs`
   - 3-1. `.github` 폴더가 안 올라갔다면: `Add file` > `Create new file`, 이름 칸에 `.github/workflows/daily.yml` 입력, 내용 붙여 넣고 저장
4. `Settings` > `Pages` > Source: `Deploy from a branch`, Branch: `main`, 폴더: `/docs`, Save
5. `Settings` > `Actions` > `General` > Workflow permissions: `Read and write permissions` 선택, Save
6. `Actions` 탭 > `법규 모니터링 갱신` > `Run workflow` 로 한 번 실행해 시험
7. 1~2분 뒤 사이트 주소: `https://<GitHub 아이디>.github.io/law-watch/`

이후 매일 06:46(한국시간)에 자동 갱신됩니다. GitHub 예약 실행은 서버 사정으로 몇 분~수십 분 늦을 수 있습니다.

**공개 범위**: Public 저장소라 주소를 아는 사람은 누구나 볼 수 있습니다. 내용은 공개된 법령 정보이지만,
로고와 사업장 설명(종별·공정)이 보입니다. 원치 않으면 `config.json`의 `site_short`와 `site/index.html`의 로고를 빼면 됩니다.

## 방법 B. 회사 PC + 공유폴더

1. python.org 에서 Python 설치 ("Add python.exe to PATH" 체크)
2. 이 폴더를 PC에 복사, `run_daily.bat` 을 메모장으로 열어 `OUT_DIR` 을 팀 공유폴더로 지정 (예: `\\server\share\법규모니터링`)
3. 작업 스케줄러 > 기본 작업 만들기 > 매일 07:30 > `run_daily.bat` 선택
   - 속성에서 "예약된 시작 시간을 놓친 경우 가능한 대로 빨리 작업 시작" 체크
4. 공유폴더의 `index.html` 을 더블클릭하면 열립니다 (데이터가 페이지 안에 들어 있어 인터넷 없이도 열림)

## 설정 바꾸기 (`config.json`)

| 항목 | 설명 |
|---|---|
| `laws` | 감시 법률. `query`로 시작하는 법령(법률·시행령·시행규칙)을 모두 감시 |
| `admin_rules` | 감시 고시. 이 단어가 이름에 들어간 행정규칙을 감시 |
| `relevance.class_rules` | 종별 규칙. 우리 종별(대기 2종, 수질 3종)이 개정 대상에 없으면 무관 처리 |
| `relevance.include` / `exclude` | 관련/무관 키워드 |
| `site_short` | 사이트 상단에 표시할 판정 기준 한 줄 |
| `recent_days` | "최근 시행" 탭에 보여줄 기간 (기본 60일) |

예) 소음·진동 규제 추가: `laws`에 `{"query": "소음·진동관리법", "group": "환경", "note": "배출시설"}` 한 줄 추가.

## 유의사항

- 관련도는 개정 이유를 사업장 정보와 대조해 자동 분류한 참고값입니다. 적용 여부와 시기는 법령 원문과 부칙으로 확인하십시오.
- 법령정보센터 서버가 가끔 503 오류를 내므로 요청마다 최대 4회 재시도합니다. 실패한 법령은 사이트 하단에 표시되고 다음 날 다시 조회됩니다.
- `state/state.json` 을 지우면 다음 실행이 다시 "첫날"(기준점 저장)이 됩니다.
- 입법예고까지 보려면 국민참여입법센터 정보공개 OC를 받아 `LAWMAKING_OC` 로 등록하십시오.
