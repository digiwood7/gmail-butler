# gmail-butler

> **English summary:** gmail-butler is a small, local, rule-based Gmail cleaner. It sorts your inbox with deterministic keyword rules — no LLM, no cloud service, your mail body never leaves your machine — files ads/newsletters/finance mail under labels, and pings you (console or Telegram) the moment an important mail arrives. Point it at one or more Google accounts with a `gmail.modify` OAuth token, edit `rules.json`, and run `python cleanup.py` (once, on a schedule, or as a `--loop` daemon).

규칙 기반으로 Gmail 받은편지함을 자동 청소하는 작은 로컬 도구입니다. 광고·뉴스레터·금융 메일은 라벨로 격리하고, **중요한 메일이 오면 즉시 알림**을 보냅니다. 인공지능(LLM)을 쓰지 않으므로 비용이 0원이고, 메일 내용이 외부 서버로 나가지 않습니다.

---

## 왜 이걸 쓰나 (다른 도구와 비교)

| | gmail-butler | inbox-zero (AI 앱) | gmailctl (네이티브 필터) |
|---|---|---|---|
| 비용 | **0원** (LLM 안 씀) | LLM 토큰 비용 발생 | 무료 |
| 데이터 | **로컬 완결** (본문 유출 없음) | 메일을 AI 서버로 보냄 | 구글 안에서만 |
| 왜 격리됐나 설명 | **가능** (어떤 키워드에 걸렸는지 결정적) | 확률적(AI 판단이라 설명 어려움) | 필터 규칙으로 가능 |
| 기존 받은편지함 정리 | **된다** (이미 쌓인 메일도 소급 정리) | 앱마다 다름 | **안 됨** (필터는 앞으로 올 메일만) |
| 중요 메일 즉시 알림 | **있음** (콘솔/텔레그램) | 앱 기능에 의존 | 없음 |

한 줄 요약: **AI 없이도 충분히 잘 도는 결정적 규칙 청소기**입니다. "왜 이 메일이 정리 라벨로 갔지?"에 항상 답할 수 있고, 이미 받은편지함에 쌓여 있던 메일까지 청소합니다.

---

## 동작 원리 — 5단계 우선순위

메일 하나하나를 위에서부터 순서대로 판정합니다. **위 단계에서 걸리면 아래는 보지 않습니다.**

```
받은편지함의 메일 1개
        │
   ┌────▼─────────────────────────────────────┐
   │ 1. whitelist_emails 에 있는 발신자인가?   │──예──▶ 그냥 둔다 (절대 격리 안 함)
   └────┬─────────────────────────────────────┘
        │ 아니오
   ┌────▼─────────────────────────────────────┐
   │ 2. must_see 키워드가 있는가?              │──예──▶ 격리하지 않고 "중요 알림" 발송
   │    (광고 제외 키워드에 걸리면 무효)        │        (읽지 않은 메일이면 1번만 알림)
   └────┬─────────────────────────────────────┘
        │ 아니오
   ┌────▼─────────────────────────────────────┐
   │ 3. 발신자/광고 영업 패턴인가?             │──예──▶ Cleanup 라벨로 격리
   │    (cleanup_sender / ad_pitch)            │
   └────┬─────────────────────────────────────┘
        │ 아니오
   ┌────▼─────────────────────────────────────┐
   │ 4. junk_biz → newsletter → finance →      │──걸리면──▶ 해당 라벨로 격리
   │    cleanup(일반) 순서로 검사              │
   └────┬─────────────────────────────────────┘
        │ 아무것도 안 걸림
        ▼
     받은편지함에 그대로 둔다
```

- **whitelist**: 상사·거래처처럼 절대 놓치면 안 되는 발신자. 어떤 규칙에도 걸리지 않습니다.
- **must_see**: "견적", "계약", "urgent" 같은 핵심 단어. 이게 잡히면 설령 광고처럼 보여도 격리하지 않고 알림만 보냅니다. 단, `must_see_ad_exclusion_keywords`(무료견적·특가 등 광고 냄새)가 함께 있으면 무효가 됩니다.
- **conditional_cleanup_rules**: "이 발신자 + 이 제목/본문일 때만" 정리. 예) 쇼핑몰 일일 주문현황 알림만 걸러내고, 그 쇼핑몰의 진짜 문의 메일은 살립니다. 이 규칙은 must_see 도 이깁니다.

라벨은 받은편지함(INBOX)에서 빼서 붙일 뿐, **메일을 영구 삭제하지 않습니다.** 언제든 라벨을 열어 확인할 수 있습니다.

---

## 설치 (3단계)

### 준비: 파이썬 라이브러리

```bash
pip install -r requirements.txt
```

파이썬 3.8 이상을 권장합니다. 필요한 것은 구글 공식 SDK 3개뿐입니다.

### 1단계 — 구글 클라우드 OAuth 클라이언트 만들기 (client_secret.json)

구글 API를 쓰려면 "이 앱이 내 Gmail을 만질 수 있게 허락"하는 자격증명이 필요합니다. 스크린샷 없이 글로 안내합니다.

1. <https://console.cloud.google.com/> 에 접속해 로그인합니다.
2. 화면 위쪽 프로젝트 선택 → **새 프로젝트** 를 만듭니다. (이름은 아무거나, 예: `gmail-butler`)
3. 왼쪽 메뉴 **API 및 서비스 → 라이브러리** 로 가서 **Gmail API** 를 검색해 **사용 설정(Enable)** 합니다.
4. **API 및 서비스 → OAuth 동의 화면** 으로 가서:
   - User Type 은 **외부(External)** 선택 → 만들기.
   - 앱 이름, 사용자 지원 이메일, 개발자 연락처만 채우고 저장하며 진행합니다.
   - **테스트 사용자(Test users)** 에 **본인 Gmail 주소를 반드시 추가**합니다. (안 하면 인증이 막힙니다.)
5. **API 및 서비스 → 사용자 인증 정보(Credentials)** 로 가서 **사용자 인증 정보 만들기 → OAuth 클라이언트 ID** 를 누릅니다.
   - 애플리케이션 유형은 **데스크톱 앱(Desktop app)** 을 고릅니다. (중요: 웹/기타 아님)
   - 만들면 나오는 창에서 **JSON 다운로드** 를 누릅니다.
6. 내려받은 파일을 이 폴더에 **`client_secret.json`** 이라는 이름으로 둡니다.

> 참고: OAuth 동의 화면을 **Testing** 상태로 두면 인증 후 7일마다 토큰이 만료됩니다. 계속 쓰려면 동의 화면을 **Production(게시)** 상태로 올리세요. 개인용이면 만료될 때마다 2단계를 다시 하면 됩니다.

### 2단계 — 브라우저로 인증하기

```bash
python setup_auth.py
```

브라우저가 열리면 청소할 구글 계정으로 로그인하고 동의합니다. 끝나면 `data/token_main.json` 이 생깁니다.

**계정을 여러 개** 쓰려면 이름을 붙여 한 번씩 더 실행합니다:

```bash
python setup_auth.py work       # → data/token_work.json
python setup_auth.py personal   # → data/token_personal.json
```

`cleanup.py` 는 `data/` 안의 모든 토큰을 자동으로 찾아 계정별로 처리합니다.

### 3단계 — 규칙/설정 만들고 실행

예시 파일을 복사해 내 메일함에 맞게 고칩니다:

```bash
cp rules.example.json  rules.json
cp config.example.json config.json
# 편집기로 rules.json 을 열어 키워드/화이트리스트를 본인 상황에 맞게 수정
```

먼저 **실제로 옮기지 않고** 무엇이 분류될지 미리 봅니다(강력 권장):

```bash
python cleanup.py --dry-run
```

결과가 마음에 들면 진짜로 실행합니다:

```bash
python cleanup.py
```

---

## 설정 파일 두 가지

- **`rules.json`** — 분류 키워드와 화이트리스트. (`rules.example.json` 참고, 각 항목 설명은 그 파일 안 `_doc`/`_priority`)
- **`config.json`** — 라벨 이름, 한 번에 훑을 메일 개수(`scan_limit`), 알림 채널(`notifier`).
  - `notifier: "console"` → 터미널에 출력.
  - `notifier: "telegram"` → `telegram.bot_token` 과 `telegram.chat_id` 로 알림 발송. (표준 라이브러리만 쓰므로 추가 설치 불필요)

---

## 자동화 (주기 실행)

### 방법 A — `--loop` 상주 모드 (가장 간단)

30분마다 스스로 반복합니다. 터미널/서버를 켜두면 됩니다.

```bash
python cleanup.py --loop 30
```

### 방법 B — cron (리눅스/맥)

`crontab -e` 로 열어 아래 한 줄 추가 (10분마다). **절대 경로**로 적으세요.

```cron
*/10 * * * * cd /path/to/gmail-butler && /usr/bin/python3 cleanup.py >> data/cron.log 2>&1
```

### 방법 C — launchd (맥, 로그인 없이 상시)

`~/Library/LaunchAgents/com.user.gmailbutler.plist` 로 저장하고 `launchctl load` 합니다.

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
  "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.user.gmailbutler</string>
  <key>ProgramArguments</key>
  <array>
    <string>/usr/bin/python3</string>
    <string>/path/to/gmail-butler/cleanup.py</string>
  </array>
  <key>WorkingDirectory</key><string>/path/to/gmail-butler</string>
  <key>StartInterval</key><integer>600</integer>  <!-- 초 단위: 600 = 10분 -->
  <key>RunAtLoad</key><true/>
</dict>
</plist>
```

```bash
launchctl load ~/Library/LaunchAgents/com.user.gmailbutler.plist
```

### 방법 D — 윈도우 작업 스케줄러

1. **작업 스케줄러** 열기 → **기본 작업 만들기**.
2. 트리거: 매일 / 반복 간격(예: 10분) 설정.
3. 동작: **프로그램 시작** →
   - 프로그램: `python`
   - 인수 추가: `cleanup.py`
   - 시작 위치: `C:\path\to\gmail-butler`

---

## exe(단일 실행파일)로 만들기

파이썬을 모르는 사람에게 나눠주려면 PyInstaller 로 단일 exe 를 만들 수 있습니다. (지금 이 저장소는 exe 를 포함하지 않습니다.)

```bash
pip install pyinstaller
pyinstaller --onefile cleanup.py
# 결과물: dist/cleanup (맥/리눅스) 또는 dist\cleanup.exe (윈도우)
```

만든 exe 는 `client_secret.json`, `config.json`, `rules.json`, `data/` 폴더와 **같은 위치**에 두고 실행해야 합니다(경로를 실행파일 기준으로 찾기 때문).

> **코드 서명/SmartScreen 주의:** 서명하지 않은 exe 를 윈도우에서 처음 실행하면 SmartScreen 이 "알 수 없는 게시자" 경고를 띄우고, 백신이 오탐(false positive)할 수 있습니다. 널리 배포하려면 코드 서명 인증서로 서명하는 것이 좋습니다. 개인/소규모 배포라면 "추가 정보 → 실행"으로 넘길 수 있음을 받는 사람에게 미리 알려주세요.

---

## 안전장치

- **읽기 전용 미리보기**: `--dry-run` 은 라벨을 만들지도, 메일을 옮기지도 않고 분류 결과만 출력합니다.
- **최소 권한**: `gmail.modify` 스코프 하나만 요청합니다. 메일 영구 삭제 권한은 요청하지 않습니다.
- **비밀 파일 보호**: `.gitignore` 가 `data/`, `config.json`, `rules.json`, `client_secret.json`, 토큰 파일을 커밋에서 제외합니다.
- **중복 알림 방지**: 한 번 알린 중요 메일 id 는 `data/state_*.json` 에 기록해 다시 알리지 않습니다.

---

## 라이선스

MIT — 자유롭게 쓰고 고치세요. 자세한 내용은 [LICENSE](./LICENSE).
