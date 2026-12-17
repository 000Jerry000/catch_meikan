#!/usr/bin/env python3
"""Commands for the directory web app.

  python manage.py create-admin              make an administrator account
  python manage.py import freelancers.csv    load profiles gathered earlier
  python manage.py serve                     start the app on http://127.0.0.1:8000
  python manage.py set-password EMAIL        give someone a new password
"""

import argparse
import getpass
import sys
from pathlib import Path

from webapp import auth, create_app, db


def ask_password():
    password = getpass.getpass(f"Password (at least {auth.MIN_PASSWORD} characters): ")
    problem = auth.check_password(password)
    if problem:
        sys.exit(problem)
    if getpass.getpass("Same password again: ") != password:
        sys.exit("The two passwords are not the same.")
    return password


def create_admin(args):
    name, email = input("Name: ").strip(), input("Email: ").strip()
    password = ask_password()
    problem = auth.check_account(name, email, password)
    if problem:
        sys.exit(problem)
    if not auth.create_user(db.connect(), name, email, password, is_admin=True):
        sys.exit("An account with this email already exists.")
    print(f"Administrator {email} created.")


def set_password(args):
    if not auth.set_password(db.connect(), args.email, ask_password()):
        sys.exit("No account with this email.")
    print("Password changed. That person has been logged out everywhere.")


def import_file(args):
    try:
        saved, skipped = db.import_csv(db.connect(), args.file.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as e:
        sys.exit(str(e))
    print(f"{saved} profiles imported, {skipped} skipped (newer data already there).")


def serve(args):
    from waitress import serve as run
    if not db.connect().execute("SELECT 1 FROM users WHERE is_admin = 1").fetchone():
        print("There is no administrator yet. Create one with: python manage.py create-admin")
    print(f"Open http://{'127.0.0.1' if args.host == '0.0.0.0' else args.host}:{args.port}  (Ctrl+C stops the server)")
    run(create_app(https=args.https), host=args.host, port=args.port, ident=None)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command")
    sub.add_parser("create-admin").set_defaults(run=create_admin)
    p = sub.add_parser("import")
    p.add_argument("file", type=Path)
    p.set_defaults(run=import_file)
    p = sub.add_parser("serve")
    p.add_argument("--host", default="127.0.0.1", help="0.0.0.0 lets other computers on the network connect")
    p.add_argument("--port", type=int, default=8000)
    p.add_argument("--https", action="store_true", help="use this behind an HTTPS reverse proxy")
    p.set_defaults(run=serve)
    p = sub.add_parser("set-password")
    p.add_argument("email")
    p.set_defaults(run=set_password)
    args = ap.parse_args()
    if not args.command:
        ap.print_help()
        return
    db.init()
    try:
        args.run(args)
    except (KeyboardInterrupt, EOFError):
        print()


if __name__ == "__main__":
    main()
