"""Create a local administrator with an interactively entered password."""

import argparse
from getpass import getpass
from pathlib import Path

from pydantic import ValidationError

from agent.api.accounts import Registration
from agent.config import Settings
from agent.domain import DomainError
from agent.persistence.accounts import Accounts
from agent.persistence.store import Store


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("email")
    parser.add_argument("--name", default="Администратор")
    args = parser.parse_args()
    password = getpass("Пароль (от 15 символов): ")
    if password != getpass("Повторите пароль: "):
        parser.error("Пароли не совпадают")
    try:
        body = Registration(email=args.email, password=password, display_name=args.name)
    except ValidationError:
        parser.error("Проверьте email, имя и длину пароля (15–128 символов)")
    store = Store(Settings().agent_db_path)
    Path(store.path).parent.mkdir(parents=True, exist_ok=True)
    accounts = Accounts(store)
    accounts.start()
    try:
        accounts.register(body.email, body.password, body.display_name, role="admin")
    except DomainError as exc:
        parser.error(str(exc))
    print("Аккаунт администратора создан. Войдите на /admin.")


if __name__ == "__main__":
    main()
