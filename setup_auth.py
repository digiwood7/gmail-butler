#!/usr/bin/env python3
"""setup_auth.py — Gmail OAuth 인증 마법사.

브라우저를 열어 구글 로그인/동의를 받고, 그 결과 토큰을 data/token_*.json 으로
저장한다. cleanup.py 는 이 토큰들을 자동으로 찾아 쓴다.

준비물:
  client_secret.json — 구글 클라우드 콘솔에서 만든 "데스크톱 앱" OAuth
  클라이언트를 내려받아 이 폴더에 둔다. (자세한 절차는 README 참고)

사용:
  python setup_auth.py          → data/token_main.json 생성 (기본 계정)
  python setup_auth.py work     → data/token_work.json 생성 (두 번째 계정)
  python setup_auth.py personal → data/token_personal.json (원하는 이름)

스코프는 gmail.modify 하나만 요청한다(라벨 붙이기/받은편지함에서 빼기).
메일을 영구 삭제하지는 않는다.
"""
import os
import sys

try:
    from google_auth_oauthlib.flow import InstalledAppFlow
except ImportError as _e:
    print(
        "⚠️ 구글 라이브러리가 설치돼 있지 않습니다. 먼저 설치하세요:\n"
        "   pip install -r requirements.txt\n"
        f"   (원인: {_e})"
    )
    sys.exit(1)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
CLIENT_SECRET = os.path.join(BASE_DIR, "client_secret.json")

# 라벨 붙이기/받은편지함에서 빼기에 필요한 최소 권한 하나만.
SCOPES = ["https://www.googleapis.com/auth/gmail.modify"]


def main():
    account = sys.argv[1] if len(sys.argv) > 1 else "main"
    # 파일명에 안전한 값만 허용
    if not account.replace("_", "").replace("-", "").isalnum():
        print(f"❌ 계정 이름은 영문/숫자/-/_ 만 쓸 수 있어요: {account!r}")
        sys.exit(1)

    if not os.path.exists(CLIENT_SECRET):
        print(
            "❌ client_secret.json 이 없습니다.\n"
            "   구글 클라우드 콘솔에서 'OAuth 클라이언트 ID(데스크톱 앱)' 를 만들고\n"
            "   JSON 을 내려받아 이 폴더에 client_secret.json 이라는 이름으로 두세요.\n"
            "   (자세한 절차는 README.md 의 '설치 1단계' 참고)"
        )
        sys.exit(1)

    os.makedirs(DATA_DIR, exist_ok=True)
    token_path = os.path.join(DATA_DIR, f"token_{account}.json")

    if os.path.exists(token_path):
        answer = input(f"⚠️ 이미 {os.path.basename(token_path)} 이 있습니다. 다시 인증할까요? [y/N] ")
        if answer.strip().lower() not in ("y", "yes"):
            print("취소했습니다.")
            return

    print(f"🌐 브라우저를 엽니다. 인증할 계정: '{account}'")
    print("   (로그인할 구글 계정이 이 계정으로 저장됩니다.)")

    flow = InstalledAppFlow.from_client_secrets_file(CLIENT_SECRET, SCOPES)
    # access_type=offline + prompt=consent → refresh_token 확실히 발급
    creds = flow.run_local_server(port=0, access_type="offline", prompt="consent")

    with open(token_path, "w") as f:
        f.write(creds.to_json())

    print(f"✅ 인증 완료 → {token_path}")
    print(f"   refresh_token 포함: {bool(creds.refresh_token)}")
    print("   이제 'python cleanup.py' 로 청소를 실행할 수 있습니다.")


if __name__ == "__main__":
    main()
