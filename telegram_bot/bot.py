#!/usr/bin/env python3
import hashlib
import json
import logging
import os
import re
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request

import psycopg

BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
DATABASE_URL = os.environ["DATABASE_URL"]
API_URL = f"{os.environ['TELEGRAM_API_BASE']}/bot{BOT_TOKEN}"
START_PATTERN = re.compile(r"^/start(?:@[\w_]+)?(?:\s+([A-Za-z0-9_-]{20,64}))?$")

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")


def token_hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def code_hash(challenge: str, code: str) -> str:
    return token_hash(f"{challenge}:{code}")


def telegram_call(method: str, payload: dict) -> dict:
    data = urllib.parse.urlencode({
        key: json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else value
        for key, value in payload.items()
    }).encode()
    request = urllib.request.Request(f"{API_URL}/{method}", data=data)
    with urllib.request.urlopen(request, timeout=70) as response:
        result = json.load(response)
    if not result.get("ok"):
        raise RuntimeError(f"Telegram API error in {method}: {result.get('description')}")
    return result["result"]


def send_message(chat_id: int, text: str) -> None:
    telegram_call("sendMessage", {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "reply_markup": {"remove_keyboard": True},
    })


def handle_start(message: dict) -> None:
    chat = message.get("chat") or {}
    sender = message.get("from") or {}
    chat_id = chat.get("id")
    if not chat_id:
        return

    match = START_PATTERN.match((message.get("text") or "").strip())
    challenge = match.group(1) if match else None
    if not challenge:
        send_message(
            chat_id,
            "Откройте страницу входа Kino API и нажмите <b>«Продолжить в Telegram»</b>. "
            "Бот выдаст одноразовый код для входа.",
        )
        return

    code = f"{secrets.randbelow(1_000_000):06d}"
    with psycopg.connect(DATABASE_URL) as connection:
        updated = connection.execute(
            """
            UPDATE telegram_login_challenges
               SET code_hash=%s,
                   telegram_id=%s,
                   telegram_username=%s,
                   telegram_first_name=%s,
                   telegram_last_name=%s,
                   attempts=0,
                   bot_started_at=NOW()
             WHERE challenge_hash=%s
               AND used_at IS NULL
               AND expires_at > NOW()
            RETURNING id
            """,
            (
                code_hash(challenge, code),
                sender.get("id"),
                sender.get("username"),
                sender.get("first_name"),
                sender.get("last_name"),
                token_hash(challenge),
            ),
        ).fetchone()

    if not updated:
        send_message(
            chat_id,
            "Эта ссылка уже использована или истекла. Вернитесь на сайт и запросите новую.",
        )
        return

    send_message(
        chat_id,
        "Вход в <b>Kino API</b>\n\n"
        f"Ваш одноразовый код: <code>{code}</code>\n\n"
        "Вернитесь на сайт и введите его в открывшееся поле. "
        "Код действует 10 минут и подходит только для одного входа.\n\n"
        "Никому не сообщайте этот код. Если вы не запрашивали вход — "
        "просто проигнорируйте это сообщение.",
    )


def process_update(update: dict) -> None:
    message = update.get("message")
    if not message or (message.get("chat") or {}).get("type") != "private":
        return
    if (message.get("text") or "").startswith("/start"):
        handle_start(message)


def main() -> None:
    telegram_call("deleteWebhook", {"drop_pending_updates": False})
    me = telegram_call("getMe", {})
    logging.info("Telegram bot @%s started", me.get("username"))
    offset = None
    while True:
        try:
            payload = {"timeout": 55, "allowed_updates": ["message"]}
            if offset is not None:
                payload["offset"] = offset
            updates = telegram_call("getUpdates", payload)
            for update in updates:
                offset = update["update_id"] + 1
                try:
                    process_update(update)
                except Exception:
                    logging.exception("Failed to process Telegram update %s", update.get("update_id"))
        except (urllib.error.URLError, TimeoutError, RuntimeError, psycopg.Error):
            logging.exception("Polling failed; retrying")
            time.sleep(3)


if __name__ == "__main__":
    main()
