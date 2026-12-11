from argparse import ArgumentParser
from getpass import getpass

from pydantic import ValidationError

from app.core.config import Settings
from app.core.database import connect_database
from app.schemas.accounts import Credentials
from app.services.accounts import AccountExists, create_account


def main() -> None:
    parser = ArgumentParser(description="Provision a ColorReality pilot account.")
    parser.add_argument("email")
    args = parser.parse_args()
    password = getpass("Password: ")
    if password != getpass("Confirm password: "):
        parser.exit(1, "Passwords do not match.\n")
    try:
        credentials = Credentials(email=args.email, password=password)
    except ValidationError:
        parser.exit(1, "Invalid email or password length (12 to 128 characters).\n")
    with connect_database(Settings()) as db:
        try:
            create_account(db, credentials)
        except AccountExists:
            parser.exit(1, "Account already exists.\n")
    print("Pilot account created.")


if __name__ == "__main__":
    main()
