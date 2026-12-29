"""Manage users, usage and backups. Works while the service is running, except restore.

python manage.py add alice --role user
python manage.py rotate alice
python manage.py disable alice
python manage.py list
python manage.py usage --days 30
python manage.py backup --keep 14
python manage.py restore backups/app-....db
"""
import argparse
import sys
import time
from pathlib import Path

from app.core.config import ROOT, load_settings
from app.core.monitoring import configure_logging, log, log_error
from app.repositories.backup import backup, restore
from app.repositories.store import Store, StoreError
from app.services.auth import hash_key, new_key


def show(key: str) -> None:
    print(f"Access key (shown only once, keep it safe):\n{key}")


def execute(store: Store, args: argparse.Namespace) -> None:
    if args.command == "list":
        for user in store.users():
            state = f"disabled {user.disabled_at:%Y-%m-%d}" if user.disabled_at else "active"
            print(f"{user.name} | {user.role} | {state}")
        return

    if args.command == "usage":
        print("name | notes | questions | tokens sent | tokens received")
        for u in store.usage(args.days):
            print(f"{u.name} | {u.notes} | {u.questions} | {u.prompt_tokens} | {u.completion_tokens}")
        return

    key = new_key()
    if args.command == "add":
        store.add_user(args.name, args.role, hash_key(key))
        show(key)
    elif args.command == "rotate":
        store.set_key(args.name, hash_key(key))
        print("The old key no longer works.")
        show(key)
    else:
        store.disable_user(args.name)
        print(f"Disabled {args.name}. The key no longer works.")


def back_up(path: Path, args: argparse.Namespace) -> None:
    if not args.every:
        print(f"Backed up to {backup(path, args.folder, args.keep)}")
        return
    configure_logging()
    while True:
        try:
            log("backup", file=backup(path, args.folder, args.keep).name)
        except Exception as error:  # keep trying; a full disk or missing database may be fixed later
            log_error("backup_failed", error)
        time.sleep(args.every * 3600)


def positive(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return number


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Manage API users and access keys")
    commands = parser.add_subparsers(dest="command", required=True)
    add = commands.add_parser("add", help="add a user and create a key")
    add.add_argument("name")
    add.add_argument("--role", choices=["user", "reviewer"], default="user",
                     help="user sees only their own submissions; reviewer sees all")
    commands.add_parser("rotate", help="replace the key; also enables a disabled user").add_argument("name")
    commands.add_parser("disable", help="disable a user").add_argument("name")
    commands.add_parser("list", help="list users")
    usage = commands.add_parser("usage", help="show notes, questions and tokens per user")
    usage.add_argument("--days", type=positive, default=30)
    save = commands.add_parser("backup", help="copy the database; works while the service runs")
    save.add_argument("--folder", type=Path, default=ROOT / "backups")
    save.add_argument("--keep", type=positive, default=14, help="number of backups to keep")
    save.add_argument("--every", type=positive, metavar="HOURS", help="keep running and repeat")
    load = commands.add_parser("restore", help="replace the database with a backup; stop the service first")
    load.add_argument("file", type=Path)
    args = parser.parse_args()

    path = load_settings().database_path
    try:
        if args.command == "backup":
            back_up(path, args)
            return
        if args.command == "restore":
            previous = restore(args.file, path)
            print(f"Restored {path}. Users and keys are as they were then: check with list.")
            if previous:
                print(f"The previous database is now {previous}")
            return
        store = Store(path)
        try:
            execute(store, args)
        finally:
            store.close()
    except StoreError as error:
        sys.exit(str(error))


if __name__ == "__main__":
    main()
