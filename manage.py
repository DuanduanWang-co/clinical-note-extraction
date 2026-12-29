"""Manage API users and access keys. Local use only. Works while the service is running, effective at once.

python manage.py add alice --role user
python manage.py rotate alice
python manage.py disable alice
python manage.py list
"""
import argparse
import sys

from app.core.config import load_settings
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
    args = parser.parse_args()

    try:
        store = Store(load_settings().database_path)
        try:
            execute(store, args)
        finally:
            store.close()
    except StoreError as error:
        sys.exit(str(error))


if __name__ == "__main__":
    main()
