"""Check the export owner's Telegram Desktop JSON messages locally."""

import argparse
import json
import re
from collections import Counter
from pathlib import Path

PATTERNS = {
    "email": re.compile(
        r"(?<![\w.+-])[\w.+-]{1,64}@[\w.-]{1,253}\.[a-z]{2,63}", re.IGNORECASE
    ),
    "phone": re.compile(r"(?<!\w)\+\d(?:[ ()-]*\d){7,14}(?!\d)"),
    "secret": re.compile(
        r"\b(?:api[_-]?key|access[_-]?token|token|password|пароль|токен)\s*[:=]\s*\S{4,}"
        r"|\b(?:gh[pousr]_|sk-)[\w-]{16,}|-----BEGIN [ A-Z]*PRIVATE KEY-----",
        re.IGNORECASE,
    ),
}


def user_id(value):
    digits = str(value).removeprefix("user")
    if not re.fullmatch(r"[1-9][0-9]*", digits):
        raise ValueError("Supply your numeric Telegram ID or user123 format.")
    return "user" + digits


def message_text(message):
    text = message.get("text", "")
    if isinstance(text, str):
        return text
    if not isinstance(text, list):
        raise TypeError("Unsupported Telegram message text.")
    parts = []
    for item in text:
        if isinstance(item, str):
            parts.append(item)
        elif isinstance(item, dict) and isinstance(item.get("text"), str):
            parts.append(item["text"])
            if isinstance(item.get("href"), str):
                parts.append(" " + item["href"] + " ")
        else:
            raise TypeError("Unsupported Telegram text entity.")
    return "".join(parts)


def audit(path, sender=None):
    data = json.loads(Path(path).expanduser().read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise TypeError("Expected a Telegram Desktop JSON export.")
    personal = data.get("personal_information") or {}
    owner = personal.get("user_id") if isinstance(personal, dict) else None
    if owner is None and sender is None:
        raise ValueError("Single-chat export requires your own --sender ID.")
    selected = user_id(owner if owner is not None else sender)
    if sender is not None and user_id(sender) != selected:
        raise ValueError("Sender differs from the export owner.")
    if "messages" in data:
        chats = [data]
    else:
        chats = []
        for key in ("chats", "left_chats"):
            if key in data:
                block = data[key]
                if not isinstance(block, dict) or not isinstance(
                    block.get("list"), list
                ):
                    raise ValueError("Invalid Telegram chat list.")
                chats.extend(block["list"])
    if not chats:
        raise ValueError("No chats in this export.")
    counts = Counter()
    checked = 0
    matches = []
    for number, chat in enumerate(chats, 1):
        if not isinstance(chat, dict) or not isinstance(chat.get("messages"), list):
            raise TypeError("Invalid Telegram chat.")
        for index, msg in enumerate(chat["messages"], 1):
            if not isinstance(msg, dict):
                raise TypeError("Invalid Telegram message.")
            if (
                msg.get("type", "message") != "message"
                or msg.get("from_id") != selected
            ):
                continue
            if "forwarded_from" in msg or "forwarded_from_id" in msg:
                continue
            checked += 1
            text = message_text(msg)
            categories = [
                key for key, pattern in PATTERNS.items() if pattern.search(text)
            ]
            if "location_information" in msg:
                categories.append("location")
            if "contact_information" in msg:
                categories.append("contact")
            if categories:
                counts.update(categories)
                matches.append(
                    {"chat_index": number, "message_index": index, "types": categories}
                )
    if not checked:
        raise ValueError(
            "No original messages matched the sender. Check export type and sender ID."
        )
    return {
        "checked": checked,
        "flagged": len(matches),
        "counts": dict(counts),
        "matches": matches,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("export", type=Path)
    parser.add_argument("--sender", help="Your own Telegram user ID for a single chat")
    args = parser.parse_args()
    try:
        print(json.dumps(audit(args.export, args.sender), indent=2))
    except (OSError, TypeError, ValueError) as error:
        parser.error(str(error))
