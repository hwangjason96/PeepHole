#!/usr/bin/env python3
"""One-time Telegram setup: find your chat ID and save it, then say hello.

Before running: TELEGRAM_BOT_TOKEN is in ~/.config/peephole/secrets.env,
and you've sent your bot any message in Telegram.

Run on the Pi:  python3 tools/telegram_setup.py
Prints neither the token nor the chat ID.
"""

import os
import sys

import requests

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from telegram_bot import API, Telegram  # noqa: E402

SECRETS = os.path.expanduser("~/.config/peephole/secrets.env")

lines = open(SECRETS).read().splitlines()
values = dict(l.split("=", 1) for l in lines if "=" in l and not l.lstrip().startswith("#"))
token = values.get("TELEGRAM_BOT_TOKEN", "").strip()
if not token:
    sys.exit("TELEGRAM_BOT_TOKEN is missing from secrets.env")

# Who has written to the bot? (Telegram keeps recent messages for 24 h.)
try:
    reply = requests.get(API.format(token=token, method="getUpdates"), timeout=30).json()
except (requests.RequestException, ValueError) as e:
    sys.exit(f"could not reach Telegram ({type(e).__name__})")
if not reply.get("ok"):
    sys.exit(f"Telegram refused: {reply.get('description')} (wrong or revoked token?)")
chats = [u["message"]["chat"] for u in reply["result"] if "message" in u]
private = [c for c in chats if c.get("type") == "private"]
if not private:
    sys.exit("no messages found: send your bot a message in Telegram, then run this again")
chat = private[-1]                                    # the most recent person
print(f"found a chat with: {chat.get('first_name', '?')}")

# Save (or replace) TELEGRAM_CHAT_ID in the secrets file
lines = [l for l in lines if not l.startswith("TELEGRAM_CHAT_ID=")]
lines.append(f"TELEGRAM_CHAT_ID={chat['id']}")
tmp = SECRETS + ".tmp"
with open(tmp, "w") as f:
    f.write("\n".join(lines) + "\n")
os.chmod(tmp, 0o600)
os.replace(tmp, SECRETS)
print("saved TELEGRAM_CHAT_ID to secrets.env")

ok = Telegram(token, str(chat["id"])).send_text(
    "👋 Peephole is connected. You'll get alerts here.")
print("test message sent - check your phone" if ok else "test message FAILED")
sys.exit(0 if ok else 1)
