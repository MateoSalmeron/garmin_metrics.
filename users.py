"""User registry — loads users.json and resolves Telegram IDs to user configs."""

import json
from config import USERS_FILE


def load_user(telegram_user_id: int) -> dict | None:
    """Return user config dict or None if not registered."""
    if not USERS_FILE.exists():
        return None
    try:
        users = json.loads(USERS_FILE.read_text())
        return users.get(str(telegram_user_id))
    except Exception:
        return None


def load_all_users() -> dict:
    """Return the full users dict keyed by telegram_user_id string."""
    if not USERS_FILE.exists():
        return {}
    try:
        return json.loads(USERS_FILE.read_text())
    except Exception:
        return {}
