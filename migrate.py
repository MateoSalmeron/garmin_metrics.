"""One-shot migration: move single-user data to multi-user layout.

Usage:
    python migrate.py <telegram_user_id>

Example:
    python migrate.py 123456789

This script moves:
  data/activities/     → data/users/<id>/activities/
  data/races/          → data/users/<id>/races/
  data/metrics/        → data/users/<id>/metrics/
  data/plans/          → data/users/<id>/plans/
  data/profile.json    → data/users/<id>/profile.json
  data/journal.json    → data/users/<id>/journal.json
  data/conversation.json → data/users/<id>/conversation.json

Safe to run multiple times — already-migrated files are skipped.
"""

import json
import shutil
import sys
from pathlib import Path

BASE_DIR = Path(__file__).parent
DATA_DIR = BASE_DIR / "data"


def migrate(user_id: int) -> None:
    user_dir = DATA_DIR / "users" / str(user_id)
    user_dir.mkdir(parents=True, exist_ok=True)
    print(f"Migrating data to {user_dir}")

    # Directories to move entirely
    dirs_to_move = [
        (DATA_DIR / "activities",  user_dir / "activities"),
        (DATA_DIR / "races",       user_dir / "races"),
        (DATA_DIR / "metrics",     user_dir / "metrics"),
        (DATA_DIR / "plans",       user_dir / "plans"),
        (DATA_DIR / "history",     user_dir / "history"),
    ]
    for src, dst in dirs_to_move:
        if src.exists():
            if dst.exists():
                print(f"  SKIP {src.name}/ — already at destination")
            else:
                shutil.copytree(src, dst)
                print(f"  OK   {src.name}/ → users/{user_id}/{dst.name}/")
        else:
            print(f"  -    {src.name}/ not found, skipping")

    # Individual files to move
    files_to_move = [
        (DATA_DIR / "profile.json",      user_dir / "profile.json"),
        (DATA_DIR / "journal.json",      user_dir / "journal.json"),
        (DATA_DIR / "conversation.json", user_dir / "conversation.json"),
    ]
    for src, dst in files_to_move:
        if src.exists():
            if dst.exists():
                print(f"  SKIP {src.name} — already at destination")
            else:
                shutil.copy2(src, dst)
                print(f"  OK   {src.name} → users/{user_id}/{dst.name}")
        else:
            print(f"  -    {src.name} not found, skipping")

    print()
    print("Migration complete.")
    print()
    print("Next steps:")
    print("  1. Create users.json from users.json.example and add your entry:")
    print(f'     {{ "{user_id}": {{ "name": "Your Name", "garmin_email": "...", "garmin_password": "..." }} }}')
    print("  2. Start the bot: make run")
    print()
    print("The old data/ directories are still in place — delete them manually once you've verified everything works:")
    print("  rm -rf data/activities data/races data/metrics data/plans data/history")
    print("  rm -f data/profile.json data/journal.json data/conversation.json")


if __name__ == "__main__":
    if len(sys.argv) != 2 or not sys.argv[1].isdigit():
        print("Usage: python migrate.py <telegram_user_id>")
        print("Example: python migrate.py 123456789")
        print()
        print("To find your Telegram user ID, start the bot and send /whoami")
        sys.exit(1)

    migrate(int(sys.argv[1]))
