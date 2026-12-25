from __future__ import annotations

import getpass
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.security import password_hash, VALID_ROLES


def main() -> None:
    username = input("Username: ").strip()
    role = input(f"Role {sorted(VALID_ROLES)}: ").strip().lower()
    if not username or role not in VALID_ROLES:
        raise SystemExit("Username is required and role must be one of the listed choices.")
    password = getpass.getpass("Password (at least 14 characters): ")
    confirmation = getpass.getpass("Confirm password: ")
    if len(password) < 14 or password != confirmation:
        raise SystemExit("Passwords must match and contain at least 14 characters.")
    print(json.dumps({"username": username, "role": role, "password_hash": password_hash(password)}, separators=(",", ":")))


if __name__ == "__main__":
    main()
