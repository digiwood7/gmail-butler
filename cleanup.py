#!/usr/bin/env python3
"""gmail-butler — 규칙 기반 Gmail 자동 분류/격리 엔진.

로컬에서 결정적(規則) 규칙으로 받은편지함을 청소한다. LLM/외부 API 없이
동작하며, 메일 본문은 어디로도 전송되지 않는다.

동작 요약 (우선순위 순):
  1) whitelist_emails      → 무조건 건너뜀 (절대 격리하지 않음)
  2) must_see_keywords     → 중요 메일. 격리하지 않고 알림만 발송
  3) cleanup(발신자/광고)   → 광고·영업 패턴은 즉시 정리 라벨로
  4) junk_biz / newsletter / finance / cleanup(일반) → 각 라벨로 격리

토큰·상태·설정은 모두 스크립트 옆 폴더에서 읽는다:
  ./data/token_*.json   OAuth 토큰(계정별). setup_auth.py 가 만든다.
  ./data/state_*.json   이미 알림 보낸 메일 id (중복 알림 방지)
  ./config.json         라벨명·스캔개수·알림 채널
  ./rules.json          분류 키워드/화이트리스트

사용:
  python cleanup.py                한 번 실행
  python cleanup.py --dry-run      이동하지 않고 분류 결과만 출력
  python cleanup.py --loop 30      30분마다 반복 (상주 모드)
"""
import os
import sys
import json
import glob
import html
import time
import argparse
import urllib.request
import urllib.error

# 구글 SDK 는 실제로 계정을 처리할 때만 필요하다. 아직 설치 전이어도
# --dry-run 파싱이나 "토큰 없음" 안내는 나와야 하므로 실패를 지연시킨다.
try:
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build
    from google.auth.transport.requests import Request
    _IMPORT_ERROR = None
except ImportError as _e:  # pragma: no cover - 환경 의존
    Credentials = build = Request = None
    _IMPORT_ERROR = _e

# 모든 경로는 이 스크립트 파일 기준(상대 실행 위치와 무관하게 동작)
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
CONFIG_PATH = os.path.join(BASE_DIR, "config.json")
RULES_PATH = os.path.join(BASE_DIR, "rules.json")

# config.json 이 없거나 값이 비어있을 때 쓰는 기본값
DEFAULT_CONFIG = {
    "labels": {
        "cleanup": "Cleanup",
        "newsletter": "Newsletter",
        "finance": "Finance",
    },
    "scan_limit": 90,
    "notifier": "console",  # "console" | "telegram"
    "telegram": {
        "bot_token": "",
        "chat_id": "",
    },
}


# ---------------------------------------------------------------------------
# 설정/규칙 로딩
# ---------------------------------------------------------------------------
def load_config():
    """config.json 을 읽어 기본값과 병합한다. 없으면 기본값만 반환."""
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))  # deep copy
    if os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            user_cfg = json.load(f)
        for key, value in user_cfg.items():
            if key == "_doc":
                continue
            if isinstance(value, dict) and isinstance(cfg.get(key), dict):
                cfg[key].update(value)
            else:
                cfg[key] = value
    return cfg


def load_rules():
    """rules.json 을 읽는다. 없으면 친절한 안내 후 종료."""
    if not os.path.exists(RULES_PATH):
        print(
            "⚠️ rules.json 이 없습니다.\n"
            "   rules.example.json 을 rules.json 으로 복사한 뒤 키워드를 고쳐주세요:\n"
            "   cp rules.example.json rules.json"
        )
        sys.exit(1)
    with open(RULES_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


# ---------------------------------------------------------------------------
# 계정 발견 / 인증
# ---------------------------------------------------------------------------
def discover_accounts():
    """data/token_*.json 을 자동 발견해 (라벨, 토큰경로, 상태경로) 목록 반환.

    token_main.json → 라벨 "main", 상태 state_main.json
    token_work.json → 라벨 "work", 상태 state_work.json
    """
    accounts = []
    pattern = os.path.join(DATA_DIR, "token_*.json")
    for path in sorted(glob.glob(pattern)):
        base = os.path.basename(path)
        name = base[len("token_"):-len(".json")]
        state_path = os.path.join(DATA_DIR, f"state_{name}.json")
        accounts.append((name, path, state_path))
    return accounts


def get_service(token_path):
    """토큰으로 Gmail 서비스 객체를 만든다. 만료 시 자동 갱신 후 저장."""
    if not os.path.exists(token_path):
        return None
    with open(token_path, "r") as token:
        creds_data = json.load(token)
        creds = Credentials.from_authorized_user_info(creds_data)
    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())
        with open(token_path, "w") as token:
            token.write(creds.to_json())
    return build("gmail", "v1", credentials=creds)


def ensure_label(service, name):
    """라벨명이 있으면 id를 반환, 없으면 새로 만들어 id 반환."""
    results = service.users().labels().list(userId="me").execute()
    for label in results.get("labels", []):
        if label["name"] == name:
            return label["id"]
    new_label = service.users().labels().create(
        userId="me", body={"name": name}
    ).execute()
    return new_label.get("id")


# ---------------------------------------------------------------------------
# 상태(이미 알림 보낸 id) 저장/로드
# ---------------------------------------------------------------------------
def load_state(state_path):
    if os.path.exists(state_path):
        try:
            with open(state_path, "r") as f:
                return set(json.load(f))
        except Exception:
            pass
    return set()


def save_state(state_path, sent_ids):
    os.makedirs(os.path.dirname(state_path), exist_ok=True)
    with open(state_path, "w") as f:
        json.dump(list(sent_ids), f)


# ---------------------------------------------------------------------------
# 한 계정 처리
# ---------------------------------------------------------------------------
def classify_message(full_msg, rules):
    """메일 하나를 규칙에 따라 판정. 판정 결과 dict 반환.

    반환:
      {"action": "skip"|"alert"|"cleanup"|"newsletter"|"finance",
       "subject": ..., "sender": ..., "snippet": ...}
    """
    headers = full_msg.get("payload", {}).get("headers", [])
    subject = next((h["value"] for h in headers if h["name"] == "Subject"), "").lower()
    sender = next((h["value"] for h in headers if h["name"] == "From"), "").lower()
    snippet = full_msg.get("snippet", "").lower()

    newsletter_kw = rules.get("newsletter_keywords", [])
    finance_kw = rules.get("finance_keywords", [])
    cleanup_kw = rules.get("cleanup_keywords", [])
    cleanup_sender_only_kw = rules.get("cleanup_sender_only_keywords", [])
    cleanup_brand_kw = rules.get("cleanup_brand_keywords", [])
    force_cleanup_sender_kw = rules.get("force_cleanup_senders", [])
    conditional_cleanup_rules = rules.get("conditional_cleanup_rules", [])
    ad_pitch_kw = rules.get("ad_pitch_keywords", [])
    junk_biz_kw = rules.get("junk_biz_keywords", [])
    must_see_kw = rules.get("must_see_keywords", [])
    must_see_ad_excl_kw = rules.get("must_see_ad_exclusion_keywords", [])
    whitelist_emails = [e["email"].lower() for e in rules.get("whitelist_emails", [])]

    is_whitelisted = any(email in sender for email in whitelist_emails)
    if is_whitelisted:
        return {"action": "skip", "subject": subject, "sender": sender, "snippet": snippet}

    is_news = any(k in subject or k in sender for k in newsletter_kw)
    is_finance = any(k in subject or k in sender for k in finance_kw)

    is_cleanup = any(k in subject or k in sender for k in cleanup_kw)
    is_cleanup_sender_only = any(k in sender for k in cleanup_sender_only_kw)
    is_cleanup_brand = any(k in sender or k in subject for k in cleanup_brand_kw)
    is_cleanup_sender = is_cleanup_sender_only or is_cleanup_brand
    is_force_cleanup_sender = any(k in sender for k in force_cleanup_sender_kw)
    is_conditional_cleanup = any(
        rule.get("sender_contains", "").lower() in sender
        and any(
            kw.lower() in subject or kw.lower() in snippet
            for kw in rule.get("keyword_any", [])
        )
        for rule in conditional_cleanup_rules
    )
    is_ad_pitch = any(k in subject or k in sender or k in snippet for k in ad_pitch_kw)
    is_cleanup = (
        is_cleanup or is_cleanup_sender or is_ad_pitch
        or is_force_cleanup_sender or is_conditional_cleanup
    )
    is_junk_biz = any(k in subject for k in junk_biz_kw)

    is_must_see_keyword = (
        any(k in subject for k in must_see_kw)
        or any(k in snippet for k in must_see_kw)
    )

    is_must_see = False
    if is_must_see_keyword and not is_force_cleanup_sender and not is_conditional_cleanup:
        is_ad_pattern = any(k in subject or k in snippet for k in must_see_ad_excl_kw)
        if not is_ad_pattern:
            is_must_see = True

    # must_see 가 잡히면 광고/발신자/일반 정리를 모두 무시(비즈니스 우선)
    if is_must_see:
        return {"action": "alert", "subject": subject, "sender": sender, "snippet": snippet}

    if is_cleanup_sender or is_ad_pitch:
        action = "cleanup"
    elif is_junk_biz:
        action = "cleanup"
    elif is_news:
        action = "newsletter"
    elif is_finance:
        action = "finance"
    elif is_cleanup:
        action = "cleanup"
    else:
        action = "skip"

    return {"action": action, "subject": subject, "sender": sender, "snippet": snippet}


def process_account(account_label, token_path, state_path, rules, config, dry_run=False):
    """한 계정의 받은편지함을 스캔해 분류/이동하고 결과 요약을 반환."""
    service = get_service(token_path)
    if not service:
        return {"label": account_label, "email": "", "moved": 0, "alerts": [], "error": "no_service"}

    try:
        email_address = service.users().getProfile(userId="me").execute().get("emailAddress", "")
    except Exception:
        email_address = ""

    labels_cfg = config["labels"]
    scan_limit = config.get("scan_limit", 90)

    # dry-run 에서는 라벨을 만들지 않는다 (읽기 전용 보장)
    if dry_run:
        id_cleanup = id_news = id_finance = None
    else:
        id_cleanup = ensure_label(service, labels_cfg["cleanup"])
        id_news = ensure_label(service, labels_cfg["newsletter"])
        id_finance = ensure_label(service, labels_cfg["finance"])

    sent_ids = load_state(state_path)

    results = service.users().messages().list(
        userId="me", q="is:inbox", maxResults=scan_limit
    ).execute()
    messages = results.get("messages", [])
    if not messages:
        return {"label": account_label, "email": email_address, "moved": 0, "alerts": [], "preview": []}

    full_messages = []

    def batch_callback(request_id, response, exception):
        if exception is None:
            full_messages.append(response)

    batch = service.new_batch_http_request()
    for msg in messages:
        batch.add(
            service.users().messages().get(
                userId="me", id=msg["id"], format="metadata",
                metadataHeaders=["Subject", "From"],
            ),
            callback=batch_callback,
        )
    batch.execute()

    # action(라벨) 별 이동 대상 id 모음
    action_to_labelid = {"cleanup": id_cleanup, "newsletter": id_news, "finance": id_finance}
    moves = {"cleanup": [], "newsletter": [], "finance": []}
    alerts = []
    preview = []  # dry-run 출력용

    for full_msg in full_messages:
        m_id = full_msg["id"]
        label_ids = full_msg.get("labelIds", [])
        verdict = classify_message(full_msg, rules)
        action = verdict["action"]

        if dry_run and action != "skip":
            preview.append({
                "action": action,
                "subject": verdict["subject"][:80],
                "sender": verdict["sender"][:60],
            })

        if action == "skip":
            continue

        if action == "alert":
            if "UNREAD" in label_ids and m_id not in sent_ids:
                raw_snippet = full_msg.get("snippet", "")
                clean_snippet = html.unescape(raw_snippet[:120])
                alerts.append(
                    f"📩 {verdict['subject']}\n"
                    f"👤 {verdict['sender']}\n"
                    f"📝 {clean_snippet}...\n"
                    f"🔗 https://mail.google.com/mail/u/0/#inbox/{m_id}"
                )
                sent_ids.add(m_id)
            continue

        # cleanup / newsletter / finance
        moves[action].append(m_id)

    total_moved = 0
    if not dry_run:
        for action, ids in moves.items():
            label_id = action_to_labelid[action]
            if ids and label_id:
                service.users().messages().batchModify(
                    userId="me",
                    body={"ids": ids, "addLabelIds": [label_id], "removeLabelIds": ["INBOX"]},
                ).execute()
                total_moved += len(ids)
        save_state(state_path, sent_ids)
    else:
        total_moved = sum(len(v) for v in moves.values())

    return {
        "label": account_label,
        "email": email_address,
        "moved": total_moved,
        "alerts": alerts,
        "preview": preview,
    }


# ---------------------------------------------------------------------------
# 알림
# ---------------------------------------------------------------------------
def send_telegram(bot_token, chat_id, text):
    """텔레그램 봇으로 메시지 발송. 표준 라이브러리(urllib)만 사용."""
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    payload = json.dumps({
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "Markdown",
        "disable_web_page_preview": True,
    }).encode("utf-8")
    req = urllib.request.Request(
        url, data=payload, headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status == 200
    except urllib.error.URLError as e:
        print(f"⚠️ 텔레그램 발송 실패: {e}")
        return False


def notify(config, lines):
    """알림 채널(console/telegram)로 요약 라인들을 내보낸다."""
    if not lines:
        return
    text = "\n".join(lines)
    channel = config.get("notifier", "console")
    if channel == "telegram":
        tg = config.get("telegram", {})
        bot_token = tg.get("bot_token", "")
        chat_id = tg.get("chat_id", "")
        if bot_token and chat_id:
            send_telegram(bot_token, chat_id, text)
            return
        print("⚠️ notifier=telegram 이지만 bot_token/chat_id 가 비어 콘솔로 출력합니다.")
    print(text)


def _friendly_error(label, err):
    """파이썬 예외 원문을 사람이 읽기 좋은 한글 안내로 변환."""
    text = str(err).lower()
    if "invalid_grant" in text or "invalid credentials" in text or "unauthorized" in text:
        acct = "" if label == "main" else f" {label}"
        return (
            "⚠️ 로그인이 만료됐어요(자동 재로그인 토큰 무효). 재인증이 필요합니다:\n"
            f"`python setup_auth.py{acct}`"
        )
    if err == "no_service":
        return "⚠️ 인증 파일이 없어요. `python setup_auth.py` 로 인증하세요."
    short = " ".join(str(err).split())[:120]
    return f"❌ 처리 중 오류가 났어요: {short}"


# ---------------------------------------------------------------------------
# 한 사이클 실행
# ---------------------------------------------------------------------------
def run_once(dry_run=False):
    # 토큰 확인이 가장 먼저. (구글 SDK 없이도 이 안내는 떠야 한다)
    accounts = discover_accounts()
    if not accounts:
        print(
            "📭 data/ 에 토큰이 없습니다. setup_auth.py 를 먼저 실행하세요.\n"
            "   인증:            python setup_auth.py\n"
            "   (두 번째 계정은:  python setup_auth.py work )"
        )
        return

    # 여기서부터는 구글 SDK 가 반드시 필요하다.
    if _IMPORT_ERROR is not None:
        print(
            "⚠️ 구글 라이브러리가 설치돼 있지 않습니다. 먼저 설치하세요:\n"
            "   pip install -r requirements.txt\n"
            f"   (원인: {_IMPORT_ERROR})"
        )
        return

    config = load_config()
    rules = load_rules()

    if dry_run:
        print("🔍 [DRY-RUN] 실제로 옮기지 않고 분류 결과만 보여줍니다.\n")

    summaries = []
    for account_label, token_path, state_path in accounts:
        try:
            result = process_account(
                account_label, token_path, state_path, rules, config, dry_run=dry_run
            )
            summaries.append(result)
        except Exception as e:
            summaries.append({
                "label": account_label, "moved": 0, "alerts": [], "error": str(e),
            })

    out_lines = []
    for s in summaries:
        email = s.get("email") or s["label"]
        label = s["label"]
        err = s.get("error")
        if err:
            out_lines.append(f"📬 *{email}* {_friendly_error(label, err)}")
            continue

        if dry_run:
            preview = s.get("preview", [])
            print(f"📬 {email} — 격리 대상 {len(preview)}개")
            for p in preview:
                print(f"   [{p['action']:10}] {p['subject']}  ({p['sender']})")
            if s["alerts"]:
                print(f"   🚨 중요 메일(알림 예정) {len(s['alerts'])}개")
            print()
            continue

        if s["moved"] > 0:
            out_lines.append(f"📬 *{email}* ✅ 이번 실행에서 {s['moved']}개의 메일을 분류 격리했습니다.")
        if s["alerts"]:
            out_lines.append(f"📬 *{email}* 🚨 *[중요 메일 알림]*")
            out_lines.append("\n---\n".join(s["alerts"]))

    if not dry_run:
        if out_lines:
            notify(config, out_lines)
        else:
            print("📭 이번 실행에서 옮길 메일도, 알릴 중요 메일도 없었습니다.")


# ---------------------------------------------------------------------------
# 진입점
# ---------------------------------------------------------------------------
def main():
    parser = argparse.ArgumentParser(
        description="규칙 기반 Gmail 자동 분류/격리 (로컬 완결, LLM 무사용)"
    )
    parser.add_argument("--dry-run", action="store_true",
                        help="이동하지 않고 무엇이 분류될지만 출력")
    parser.add_argument("--loop", type=int, metavar="N", default=0,
                        help="N분마다 반복 실행 (상주 모드). 기본은 1회 실행")
    args = parser.parse_args()

    if args.loop and args.loop > 0:
        print(f"🔁 상주 모드: {args.loop}분마다 반복합니다. (Ctrl+C 로 종료)")
        while True:
            try:
                run_once(dry_run=args.dry_run)
            except KeyboardInterrupt:
                print("\n👋 종료합니다.")
                break
            except Exception as e:
                print(f"❌ 사이클 중 오류(계속 진행): {e}")
            time.sleep(args.loop * 60)
    else:
        run_once(dry_run=args.dry_run)


if __name__ == "__main__":
    main()
