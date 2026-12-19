"""관리자 명령어 (클로즈 베타: 메일 발송 대신, docs/design/auth.md).

    uv run --project backend python backend/auth/admin.py create-admin --email you@example.com
    uv run --project backend python backend/auth/admin.py invite --note "friend from UBC"
    uv run --project backend python backend/auth/admin.py reset-password --email a@b.com
    uv run --project backend python backend/auth/admin.py set-plan --email a@b.com --plan unlimited
    uv run --project backend python backend/auth/admin.py disable --email a@b.com
    uv run --project backend python backend/auth/admin.py unlock --email a@b.com      # 로그인 5번 실패 잠금 풀기
    uv run --project backend python backend/auth/admin.py adopt-answers --email you@example.com  # 로그인 전 답변 기록 가져오기
    uv run --project backend python backend/auth/admin.py users

Docker 안에서: docker compose exec app python backend/auth/admin.py users
"""

import argparse
import getpass
import sys
from contextlib import closing

import accounts


def user_or_exit(conn, email: str) -> dict:
    user = accounts.find_user(conn, email)
    if user is None:
        sys.exit(f"no user with email {email}")
    return user


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description="accounts admin")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("create-admin")
    p.add_argument("--email", required=True)
    p = sub.add_parser("invite")
    p.add_argument("--note")
    p.add_argument("--days", type=int, default=accounts.INVITE_DAYS)
    for name in ("reset-password", "disable", "unlock", "adopt-answers"):
        sub.add_parser(name).add_argument("--email", required=True)
    p = sub.add_parser("set-plan")
    p.add_argument("--email", required=True)
    p.add_argument("--plan", required=True, choices=accounts.PLANS)
    sub.add_parser("users")
    args = parser.parse_args(argv)

    with closing(accounts.connect()) as conn:
        try:
            if args.command == "create-admin":
                password = getpass.getpass("password (min 10 characters): ")  # 화면과 셸 기록에 남지 않게
                if password != getpass.getpass("again: "):
                    sys.exit("passwords do not match")
                uid = accounts.create_user(conn, args.email, password, is_admin=True, plan="unlimited")
                print(f"admin {args.email} created (id {uid})")
            elif args.command == "invite":
                admin = conn.execute("SELECT id FROM users WHERE is_admin = 1 ORDER BY id LIMIT 1").fetchone()
                code = accounts.create_invite(conn, admin["id"] if admin else None, args.note, args.days)
                print(f"invite code (shown once, valid {args.days} days): {code}")
            elif args.command == "reset-password":
                user = user_or_exit(conn, args.email)
                temp = accounts.temporary_password()
                accounts.set_password(conn, user["id"], temp)
                print(f"temporary password for {user['email']}: {temp}\n(all their sessions were ended)")
            elif args.command == "set-plan":
                user = user_or_exit(conn, args.email)
                accounts.set_plan(conn, user["id"], args.plan)
                print(f"{user['email']}: plan {args.plan}")
            elif args.command == "disable":
                user = user_or_exit(conn, args.email)
                accounts.disable(conn, user["id"])
                print(f"{user['email']} disabled (sessions ended)")
            elif args.command == "unlock":
                n = accounts.unlock(conn, args.email)
                print(f"{args.email}: cleared {n} failed sign-in(s)")
            elif args.command == "adopt-answers":
                user = user_or_exit(conn, args.email)
                print(f"{accounts.adopt_answers(conn, user['id'])} answer(s) now belong to {user['email']}")
            elif args.command == "users":
                for u in conn.execute("SELECT * FROM users ORDER BY id"):
                    flags = " admin" if u["is_admin"] else ""
                    flags += " DISABLED" if u["disabled_at"] else ""
                    print(f"{u['id']:>4}  {u['email']:<32} {u['plan']:<10}{flags}  since {u['created_at'][:10]}")
        except accounts.AuthError as e:
            sys.exit(str(e))


if __name__ == "__main__":
    main()