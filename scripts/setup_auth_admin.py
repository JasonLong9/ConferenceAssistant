"""Create or reset the local administrator using the configured MySQL database."""

import argparse
import getpass
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from meeting_rag.auth import AuthStore


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("username")
    args = parser.parse_args()
    load_dotenv(Path(__file__).resolve().parents[1] / ".env", override=False)
    password = getpass.getpass("Administrator password: ")
    if password != getpass.getpass("Confirm password: "):
        parser.error("passwords differ")
    store = AuthStore(os.environ["CONFERENCE_MYSQL_DSN"], os.environ["CONFERENCE_JWT_SECRET"])
    store.set_user(args.username, password, ["admin"], [])
    print("Administrator configured.")


if __name__ == "__main__":
    main()
