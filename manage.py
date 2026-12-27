"""管理 API 的使用者和访问密钥，只能在本机运行。服务运行时也可以用，立即生效。

python manage.py add 张三 --role user
python manage.py rotate 张三
python manage.py disable 张三
python manage.py list
"""
import argparse
import sys

from app.core.config import load_settings
from app.repositories.store import Store, StoreError
from app.services.auth import hash_key, new_key


def show(key: str) -> None:
    print(f"访问密钥（只显示这一次，请妥善保存）：\n{key}")


def execute(store: Store, args: argparse.Namespace) -> None:
    if args.command == "list":
        for user in store.users():
            state = f"已停用 {user.disabled_at:%Y-%m-%d}" if user.disabled_at else "有效"
            print(f"{user.name} | {user.role} | {state}")
        return

    key = new_key()
    if args.command == "add":
        store.add_user(args.name, args.role, hash_key(key))
        show(key)
    elif args.command == "rotate":
        store.set_key(args.name, hash_key(key))
        print("旧密钥已失效。")
        show(key)
    else:
        store.disable_user(args.name)
        print(f"已停用 {args.name}，密钥立即失效。")


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="管理 API 的使用者和访问密钥")
    commands = parser.add_subparsers(dest="command", required=True)
    add = commands.add_parser("add", help="新增使用者并生成密钥")
    add.add_argument("name")
    add.add_argument("--role", choices=["user", "reviewer"], default="user",
                     help="user 只能看自己提交的；reviewer 能看全部")
    commands.add_parser("rotate", help="换一把新密钥，旧的失效；已停用的会重新启用").add_argument("name")
    commands.add_parser("disable", help="停用使用者").add_argument("name")
    commands.add_parser("list", help="列出使用者")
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
