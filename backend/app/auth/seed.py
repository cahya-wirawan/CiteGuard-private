"""Create the demo account for AUTH_MODE=dev (TDD §8):

    uv run python -m app.auth.seed [--password PASSWORD]

The account is researcher@citeguard.local, by default with the password
`citeguard-demo`. Running it again resets that password. Refused unless
AUTH_MODE=dev, which the settings in turn refuse in production.
"""

import argparse
import asyncio

from app.auth.passwords import hash_password
from app.db.models import User
from app.db.repositories import UserRepository
from app.db.session import create_engine, create_session_factory
from app.factory import load_settings

DEMO_EMAIL = "researcher@citeguard.local"
DEMO_PASSWORD = "citeguard-demo"
DEMO_NAME = "Demo Researcher"


async def seed_demo_user(database_url: str, password: str = DEMO_PASSWORD) -> bool:
    """True if the account was created, False if its password was reset."""
    engine = create_engine(database_url)
    try:
        async with create_session_factory(engine)() as db:
            users = UserRepository(db)
            user = await users.get_by_email(DEMO_EMAIL)
            created = user is None
            if user is None:
                await users.add(
                    User(
                        email=DEMO_EMAIL,
                        display_name=DEMO_NAME,
                        auth_provider="dev_local",
                        password_hash=hash_password(password),
                    )
                )
            else:
                user.password_hash = hash_password(password)
            await db.commit()
            return created
    finally:
        await engine.dispose()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Create or reset the dev-mode demo account.")
    parser.add_argument("--password", default=DEMO_PASSWORD)
    args = parser.parse_args(argv)
    if len(args.password) < 8:
        raise SystemExit("The password needs at least 8 characters.")
    settings = load_settings()
    if settings.auth_mode != "dev":
        raise SystemExit("The demo account exists only with AUTH_MODE=dev.")
    created = asyncio.run(seed_demo_user(settings.database_url, args.password))
    print(f"{'Created' if created else 'Reset the password of'} {DEMO_EMAIL}.")


if __name__ == "__main__":
    main()
