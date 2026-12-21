#!/usr/bin/env python3
"""tg_latest.py — code-only access to your Telegram chats (MTProto via Telethon).

Usage:
  tg_latest.py latest "长风分享频道" [-n 1]   # latest message(s) of a chat by title
  tg_latest.py find "长风"                    # fuzzy search chat titles
  tg_latest.py list                           # list all chats
  tg_latest.py login +8613800000000           # step 1: send login code
  tg_latest.py verify 12345 [--password PW]   # step 2: finish login

Credentials: env TG_API_ID / TG_API_HASH, or config.json next to this script
({"api_id": 123, "api_hash": "..."}) — get them at https://my.telegram.org -> API development tools.
"""
import argparse
import asyncio
import json
import os
import sys
from datetime import datetime
from pathlib import Path

from telethon import TelegramClient
from telethon.errors import SessionPasswordNeededError
from telethon.tl.functions.channels import GetFullChannelRequest
from telethon.tl.types import Channel, Chat, User

HERE = Path(__file__).resolve().parent
SESSION = str(HERE / "tg_latest")
PENDING = HERE / ".pending_login.json"


def load_creds():
    api_id = os.environ.get("TG_API_ID")
    api_hash = os.environ.get("TG_API_HASH")
    if not (api_id and api_hash):
        cfg = HERE / "config.json"
        if cfg.exists():
            data = json.loads(cfg.read_text())
            api_id, api_hash = data.get("api_id"), data.get("api_hash")
    if not (api_id and api_hash):
        sys.exit("Missing api_id/api_hash. Set TG_API_ID/TG_API_HASH or create config.json "
                 "(get them at https://my.telegram.org -> API development tools).")
    return int(api_id), str(api_hash)


def make_client():
    api_id, api_hash = load_creds()
    return TelegramClient(SESSION, api_id, api_hash)


def fmt_dt(dt):
    return dt.astimezone().strftime("%Y-%m-%d %H:%M:%S") if dt else "-"


def dialog_kind(d):
    if isinstance(d.entity, Channel):
        return "channel" if d.entity.broadcast else "supergroup"
    if isinstance(d.entity, Chat):
        return "group"
    if isinstance(d.entity, User):
        return "bot" if d.entity.bot else "user"
    return "?"


async def cmd_login(args):
    client = make_client()
    await client.connect()
    if await client.is_user_authorized():
        me = await client.get_me()
        print(f"Already logged in as {me.first_name or ''} @{me.username or me.id}")
        await client.disconnect()
        return
    sent = await client.send_code_request(args.phone)
    PENDING.write_text(json.dumps({"phone": args.phone,
                                   "phone_code_hash": sent.phone_code_hash}))
    PENDING.chmod(0o600)
    print("Code sent. Next: tg_latest.py verify <CODE>")
    await client.disconnect()


async def cmd_verify(args):
    if not PENDING.exists():
        sys.exit("No pending login — run: tg_latest.py login <phone> first")
    pend = json.loads(PENDING.read_text())
    client = make_client()
    await client.connect()
    try:
        await client.sign_in(phone=pend["phone"], code=args.code,
                             phone_code_hash=pend["phone_code_hash"])
    except SessionPasswordNeededError:
        if not args.password:
            sys.exit("2FA password required: tg_latest.py verify <CODE> --password <PW>")
        await client.sign_in(password=args.password)
    me = await client.get_me()
    PENDING.unlink(missing_ok=True)
    print(f"Logged in as {me.first_name or ''} @{me.username or me.id} — session saved to {SESSION}.session")
    await client.disconnect()


async def with_client(coro_fn):
    client = make_client()
    await client.connect()
    if not await client.is_user_authorized():
        sys.exit("Not logged in — run: tg_latest.py login <phone> then verify <CODE>")
    try:
        await coro_fn(client)
    finally:
        await client.disconnect()


async def cmd_list(client, args):
    async for d in client.iter_dialogs():
        print(f"{d.id}\t{dialog_kind(d):10}\t{fmt_dt(d.date)}\t{d.name}")


def match_dialogs(dialogs, query):
    q = query.strip().lower()
    exact = [d for d in dialogs if (d.name or "").strip().lower() == q]
    if exact:
        return exact
    return [d for d in dialogs if q in (d.name or "").lower()]


async def _find(client, query, limit=400):
    dialogs = [d async for d in client.iter_dialogs(limit=limit)]
    return match_dialogs(dialogs, query)


async def cmd_find(client, args):
    hits = await _find(client, args.query)
    if not hits:
        print("No chat title matched.")
        return
    for d in hits:
        print(f"{d.id}\t{dialog_kind(d):10}\t{fmt_dt(d.date)}\t{d.name}")


async def cmd_latest(client, args):
    hits = await _find(client, args.query)
    if not hits:
        sys.exit(f"No chat title matched: {args.query}")
    if len(hits) > 1:
        print(f"{len(hits)} chats matched — be more specific:")
        for d in hits:
            print(f"  {d.id}\t{dialog_kind(d):10}\t{d.name}")
        sys.exit(2)
    d = hits[0]
    print(f"Chat: {d.name}  (id={d.id}, {dialog_kind(d)})")
    msgs = [m async for m in client.iter_messages(d.entity, limit=args.n)]
    for i, m in enumerate(msgs):
        if i:
            print("-" * 60)
        print(f"[{fmt_dt(m.date)}]  id={m.id}  views={getattr(m, 'views', None)}")
        print(m.message or (f"<{type(m.media).__name__}>" if m.media else "<empty>"))


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("login", help="send login code to phone")
    s.add_argument("phone")
    s.set_defaults(run=cmd_login, needs_client=False)

    s = sub.add_parser("verify", help="submit login code")
    s.add_argument("code")
    s.add_argument("--password", default=None)
    s.set_defaults(run=cmd_verify, needs_client=False)

    s = sub.add_parser("list", help="list all chats")
    s.set_defaults(run=cmd_list)

    s = sub.add_parser("find", help="search chat titles")
    s.add_argument("query")
    s.set_defaults(run=cmd_find)

    s = sub.add_parser("latest", help="latest message(s) of a chat")
    s.add_argument("query")
    s.add_argument("-n", type=int, default=1)
    s.set_defaults(run=cmd_latest)

    args = p.parse_args()
    if getattr(args, "needs_client", True):
        asyncio.run(with_client(lambda c: args.run(c, args)))
    else:
        asyncio.run(args.run(args))


if __name__ == "__main__":
    main()