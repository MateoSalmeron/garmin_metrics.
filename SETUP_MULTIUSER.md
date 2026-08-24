# Multi-User Setup Guide

This guide explains how to configure the triathlon AI bot to serve multiple users from a single deployment.

---

## How it works

Each Telegram user is identified by their numeric user ID. A single `users.json` file (never committed to git) maps each ID to Garmin credentials. The bot reads this file at startup and on every command, routing each request to the correct Garmin account and data directory.

Data for each user lives under `data/users/<telegram_user_id>/`, completely isolated from other users.

---

## Step 1 — Find Telegram user IDs

Start the bot and have each future user send `/whoami`. The bot replies with their numeric Telegram user ID (e.g. `123456789`). Write these down — you'll need them in the next step.

If the bot isn't running yet, users can also find their ID via [@userinfobot](https://t.me/userinfobot) on Telegram.

---

## Step 2 — Create users.json

Copy the example file and fill it in:

```bash
cp users.json.example users.json
```

Edit `users.json`:

```json
{
  "123456789": {
    "name": "Mateo",
    "garmin_email": "mateo@garmin.com",
    "garmin_password": "my_garmin_password"
  },
  "987654321": {
    "name": "Laura",
    "garmin_email": "laura@garmin.com",
    "garmin_password": "lauras_garmin_password"
  }
}
```

- Keys are **strings** of the Telegram user ID
- `name` is used in bot messages
- Garmin credentials are the same ones used to log in to Garmin Connect

> `users.json` is in `.gitignore` — credentials are never committed.

---

## Step 3 — Migrate existing single-user data (if applicable)

If you've been using the bot as a single user, migrate your existing data:

```bash
# Find your Telegram ID first (send /whoami to the bot, or use @userinfobot)
python migrate.py 123456789
```

The script copies your existing data to `data/users/123456789/` and prints what it did. Your old data stays in place until you delete it manually (the script tells you the exact `rm` commands once it completes).

---

## Step 4 — Start the bot

```bash
make run
# or
python -m bot.telegram_bot
```

Each user can now use the bot independently. Their data, plans, and sync history are completely isolated.

---

## Adding a new user later

1. Have them send `/whoami` to get their Telegram ID.
2. Add an entry to `users.json` with their ID and Garmin credentials.
3. Restart the bot (or wait — it reads `users.json` on every command).
4. They can immediately run `/sync` to download their Garmin data.

No migration needed for new users — their directory is created automatically on first `/sync`.

---

## Data directory structure

```
data/
└── users/
    ├── 123456789/              # Mateo
    │   ├── activities/         # one JSON per Garmin activity
    │   ├── races/              # race results
    │   ├── metrics/
    │   │   └── current.json
    │   ├── plans/
    │   │   ├── training/
    │   │   │   ├── current.txt
    │   │   │   └── pending.txt
    │   │   ├── diet/
    │   │   │   └── current.txt
    │   │   └── analysis/
    │   │       └── current.txt
    │   ├── profile.json
    │   ├── journal.json
    │   └── conversation.json
    └── 987654321/              # Laura
        └── ...
```

---

## Running sync from the terminal

To sync a specific user's Garmin data from the command line (e.g. for a cron job):

```bash
python -m garmin.sync 123456789
python -m metrics.calculator 123456789
```

---

## Security notes

- `users.json` contains plaintext Garmin passwords — treat it like a `.env` file.
- It's added to `.gitignore` and should never be committed.
- If you're running the bot on a server, set appropriate file permissions: `chmod 600 users.json`.
- Only users whose Telegram ID appears in `users.json` can use the bot — everyone else gets a "not authorized" message.
