"""Maintenance commands, run inside the container:
    docker compose exec -it app python -m app.cli reset-password [--username NAME]
"""
import argparse
import getpass
import sys

from . import auth, db


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    sub = parser.add_subparsers(dest="cmd", required=True)
    reset = sub.add_parser("reset-password", help="set a new password for the web login")
    reset.add_argument("--username", help="also change the username")
    args = parser.parse_args(argv)

    conn = db.connect()
    row = conn.execute("SELECT username FROM user").fetchone()
    username = args.username or (row["username"] if row else None)
    if not username:
        print("No user yet: open the web page to run the setup, or pass --username.", file=sys.stderr)
        return 1
    pw = getpass.getpass("New password: ")
    if len(pw) < 8:
        print("Password must be at least 8 characters.", file=sys.stderr)
        return 1
    if pw != getpass.getpass("Repeat password: "):
        print("Passwords do not match.", file=sys.stderr)
        return 1
    auth.set_user(conn, username, pw)
    db.set_setting(conn, "secret_key", None)  # new key on next start: logs out every session
    print(f"Password for {username!r} updated. Restart the container to log out open sessions.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
