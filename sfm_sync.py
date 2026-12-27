#!/usr/bin/env python3
"""sfm_sync.py — keep SFM's "nodebuf" subscription pointed at the newest sing-box link from 长风分享频道,
and mirror the active config into this repo as nodebuf-singbox.json (commit + push when it changes).

  1. Telegram : newest message in the channel containing a "sing-box：" link
  2. SFM      : resolve profile "nodebuf" (profiles.path / profiles.remoteURL)
  3. sync     : if the URL or its config file is missing/stale — download the config,
                write configs/config_N.json, update/insert the profile row (with SFM
                quit/reopened around the write); otherwise no-op
  4. repo     : nodebuf-singbox.json == the active config → git commit + push if it changed

Reuses the Telethon session next to this file (tg_latest.session); credentials come from
TG_API_ID / TG_API_HASH env vars or config.json.
"""
import asyncio
import fcntl
import glob
import json
import logging
import os
import re
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, unquote, urlparse

from telethon import TelegramClient

HERE = Path(__file__).resolve().parent
SESSION = str(HERE / "tg_latest")
CHAT = "长风分享频道"
CHANNEL_ID = -1001516635885  # survives a channel rename; name match is the fallback
PROFILE = "nodebuf"
REPO_FILE = "nodebuf-singbox.json"
SINGBOX_URL = re.compile(r"sing-box\s*[：:]\s*(https?://[^\s<>\"'）】]+)", re.IGNORECASE)
# profiles.type used by SFM for URL subscriptions (same value as every existing remote profile)
REMOTE_PROFILE_TYPE = 2
AUTO_UPDATE_INTERVAL = 60  # minutes
RETRY_STATUS = {408, 425, 429, 500, 502, 503, 504}
TG_ATTEMPT_TIMEOUT = 30  # seconds per transport — a flapping proxy must not hang the run
TG_SWEEPS = 2            # extra sweep to ride out short blips (proxy/SFM restarting)

# Telethon logs its reconnect churn (e.g. endless "... Connection reset by peer") straight to
# stderr at WARNING; our CLI reports failures itself, so keep that logger quiet.
logging.getLogger("telethon").setLevel(logging.CRITICAL)


def credentials() -> tuple[int, str]:
    if os.environ.get("TG_API_ID") and os.environ.get("TG_API_HASH"):
        return int(os.environ["TG_API_ID"]), os.environ["TG_API_HASH"]
    try:
        cfg = json.loads((HERE / "config.json").read_text())
        return cfg["api_id"], cfg["api_hash"]
    except (OSError, KeyError, ValueError):
        sys.exit("missing Telegram credentials (config.json or TG_API_ID/TG_API_HASH)")


def sfm_db() -> Path:
    hits = glob.glob(os.path.expanduser("~/Library/Group Containers/*io.nekohasekai.sfamt/settings.db"))
    if not hits:
        sys.exit("SFM settings.db not found")
    return Path(hits[0])


def now_stamp() -> str:
    """Timestamp in the format SFM/GRDB stores (UTC, millisecond precision)."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]


def acquire_lock():
    """Prevent two overlapping runs (e.g. cron + manual) from racing on the DB / SFM restart."""
    f = open(HERE / ".sfm_sync.lock", "w")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        sys.exit("another sfm_sync run is in progress")
    return f


async def _fetch_from_chat(proxy, scan: int):
    """One attempt over a given proxy (None = direct). Returns (url, message)."""
    # auto_reconnect=False: with it on, a proxy that accepts TCP then resets loops forever
    # (each reconnect "succeeds" then immediately drops) instead of surfacing an error.
    client = TelegramClient(SESSION, *credentials(), proxy=proxy, connection_retries=2,
                            timeout=10, auto_reconnect=False)
    await client.connect()
    try:
        if not await client.is_user_authorized():
            sys.exit("Telegram session not logged in — run tg_latest.py login/verify first")
        chats = [
            d async for d in client.iter_dialogs(limit=400)
            if d.id == CHANNEL_ID or (d.name or "").strip() == CHAT
        ]
        if len(chats) != 1:
            sys.exit(f"could not uniquely resolve chat {CHAT!r} (found {len(chats)})")
        async for msg in client.iter_messages(chats[0].entity, limit=scan):
            if msg.message and (m := SINGBOX_URL.search(msg.message)):
                return m.group(1).rstrip(".,;，。；"), msg
        sys.exit(f"no sing-box link in the last {scan} messages of {CHAT!r}")
    finally:
        await client.disconnect()


def _proxy_from_url(value: str):
    u = urlparse(value if "://" in value else f"http://{value}")
    if not u.hostname or not u.port:
        return None
    kind = {"http": "http", "https": "http", "socks5": "socks5", "socks5h": "socks5", "socks": "socks5"}.get(u.scheme.lower())
    if not kind:
        return None
    p = {"proxy_type": kind, "addr": u.hostname, "port": u.port, "rdns": True}
    if u.username:
        p["username"], p["password"] = unquote(u.username), unquote(u.password or "")
    return p


def system_proxy():
    """macOS system proxy (scutil --proxy), e.g. set by SFM/ClashX."""
    try:
        out = subprocess.run(["scutil", "--proxy"], capture_output=True, text=True, timeout=5).stdout
    except Exception:
        return None

    def val(key):
        m = re.search(rf"^\s*{key}\s*:\s*(\S+)", out, re.M)
        return m.group(1) if m else None

    if val("HTTPEnable") == "1" and val("HTTPProxy") and val("HTTPPort"):
        return {"proxy_type": "http", "addr": val("HTTPProxy"), "port": int(val("HTTPPort")), "rdns": True}
    if val("SOCKSEnable") == "1" and val("SOCKSProxy") and val("SOCKSPort"):
        return {"proxy_type": "socks5", "addr": val("SOCKSProxy"), "port": int(val("SOCKSPort")), "rdns": True}
    return None


def _tcp_alive(proxy, timeout: float = 1.5) -> bool:
    """Cheap check that the proxy port accepts connections (skips a dead proxy instantly)."""
    try:
        with socket.create_connection((proxy["addr"], proxy["port"]), timeout=timeout):
            return True
    except OSError:
        return False


def proxy_candidates():
    """env proxies → macOS system proxy → direct, deduped, dropping any whose port is dead."""
    cands = []
    for var in ("https_proxy", "HTTPS_PROXY", "all_proxy", "ALL_PROXY", "http_proxy", "HTTP_PROXY"):
        if os.environ.get(var):
            p = _proxy_from_url(os.environ[var])
            if p and p not in cands:
                cands.append(p)
    p = system_proxy()
    if p and p not in cands:
        cands.append(p)
    cands = [p for p in cands if _tcp_alive(p)]
    cands.append(None)  # direct as the last resort
    return cands


async def newest_singbox_url(scan: int = 10):
    """Return (url, message) from the newest message of CHAT that carries a sing-box link.

    Tries the env/system proxies first (Telegram DCs are unreachable directly here), then
    direct. Each transport runs under a hard timeout so a flapping proxy (accepts, then
    resets) cannot hang the run; the whole walk is repeated once for short blips, with the
    candidate list re-probed each sweep (so a proxy that comes back mid-run is picked up)."""
    last = None
    for sweep in range(TG_SWEEPS):
        for proxy in proxy_candidates():
            try:
                async with asyncio.timeout(TG_ATTEMPT_TIMEOUT):
                    return await _fetch_from_chat(proxy, scan)
            except SystemExit:
                raise
            except Exception as e:  # timeout / connection errors → next candidate
                last = e
        if sweep + 1 < TG_SWEEPS:
            await asyncio.sleep(5)
    sys.exit(f"telegram failed: {last}")


def _opener(proxy):
    """urllib opener bound to an explicit transport: an HTTP proxy dict, or None = direct
    (ProxyHandler({}) makes urllib ignore the *_proxy env vars instead of insisting on them)."""
    if proxy is None:
        return urllib.request.build_opener(urllib.request.ProxyHandler({}))
    host = f"[{proxy['addr']}]" if ":" in proxy["addr"] else proxy["addr"]
    auth = ""
    if proxy.get("username"):
        auth = f"{quote(proxy['username'], safe='')}:{quote(proxy.get('password') or '', safe='')}@"
    url = f"http://{auth}{host}:{proxy['port']}"
    return urllib.request.build_opener(urllib.request.ProxyHandler({"http": url, "https": url}))


def download_config(url: str, attempts: int = 4) -> bytes:
    """GET the subscription, walking alive HTTP proxies then direct (urllib can't speak SOCKS).

    The nodebuf feed throws transient 429s ("Download temporarily busy."), so those and bad
    bodies are retried with backoff on the same transport; connection-level failures move on
    to the next transport immediately; other HTTP statuses are definitive → next transport."""
    last = None
    transports = [p for p in proxy_candidates() if p and p["proxy_type"] == "http"] + [None]
    for proxy in transports:
        for i in range(attempts):
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "SFM-sync/1.0"})
                with _opener(proxy).open(req, timeout=20) as r:
                    raw = r.read()
                data = json.loads(raw)
                if not isinstance(data, dict) or not data.get("outbounds"):
                    raise ValueError("response is not a sing-box config")
                return raw
            except urllib.error.HTTPError as e:
                last = e
                if e.code not in RETRY_STATUS:
                    break  # server answered definitively → next transport
            except Exception as e:
                last = e
                if not isinstance(e, ValueError):  # connection-level error → next transport right away
                    break
            if i + 1 < attempts:
                time.sleep(3 + 3 * i)
    sys.exit(f"download failed ({last}) — nothing changed")


def is_valid_config(path: Path) -> bool:
    try:
        data = json.loads(path.read_bytes())
        return isinstance(data, dict) and bool(data.get("outbounds"))
    except Exception:
        return False


def sfm_running() -> bool:
    return subprocess.run(["pgrep", "-x", "SFM"], capture_output=True).returncode == 0


def quit_sfm() -> None:
    try:
        subprocess.run(["osascript", "-e", 'tell application "SFM" to quit'], capture_output=True, timeout=10)
    except subprocess.TimeoutExpired:
        pass
    for _ in range(20):
        if not sfm_running():
            return
        time.sleep(0.5)
    sys.exit("SFM did not quit — nothing changed")


def free_config_path(con: sqlite3.Connection, db: Path) -> str:
    """Pick an unused configs/config_N.json (looking at both DB rows and files on disk)."""
    names = [r[0] or "" for r in con.execute("SELECT path FROM profiles")]
    names += [p.name for p in (db.parent / "configs").glob("config_*.json")]
    nums = [int(m.group(1)) for n in names if (m := re.search(r"config_(\d+)\.json$", n))]
    return f"configs/config_{max(nums, default=0) + 1}.json"


def git(*args, check: bool = True) -> subprocess.CompletedProcess:
    r = subprocess.run(["git", *args], cwd=HERE, capture_output=True, text=True, timeout=120)
    if check and r.returncode != 0:
        raise RuntimeError(f"git {args[0]} failed: {(r.stderr or r.stdout).strip()}")
    return r


def publish(raw: bytes) -> None:
    """Mirror the active nodebuf config into this repo as nodebuf-singbox.json; commit & push if needed."""
    dest = HERE / REPO_FILE
    changed = not dest.exists() or dest.read_bytes() != raw
    if changed:
        dest.write_bytes(raw)
        git("add", "--", REPO_FILE)
        git("commit", "-m", f"Update {REPO_FILE}", "--", REPO_FILE)

    git("fetch", "origin")
    behind = int(git("rev-list", "--count", "HEAD..@{u}").stdout.strip())
    if behind:
        r = git("pull", "--rebase", "--autostash", check=False)
        if r.returncode != 0:
            git("rebase", "--abort", check=False)
            raise RuntimeError(f"pull --rebase failed: {(r.stderr or r.stdout).strip()}")
    ahead = int(git("rev-list", "--count", "@{u}..HEAD").stdout.strip())
    if ahead:
        git("push", "origin", "HEAD")
        sha = git("rev-parse", "--short", "HEAD").stdout.strip()
        print(f"repo      pushed {REPO_FILE} ({sha})")
    else:
        print("repo      already up to date")


def _run_telegram(coro):
    """asyncio.run, minus the noise: Telethon leaves a failed Future behind when a connect is
    aborted, which spams 'Future exception was never retrieved' although we already caught it."""
    loop = asyncio.new_event_loop()

    def handler(loop, context):
        if "Future exception was never retrieved" in context.get("message", ""):
            return
        loop.default_exception_handler(context)

    loop.set_exception_handler(handler)
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def main() -> None:
    _lock = acquire_lock()

    try:
        url, msg = _run_telegram(newest_singbox_url())
    except SystemExit:
        raise
    except Exception as e:
        sys.exit(f"telegram failed: {e}")
    print(f"telegram  {msg.date.astimezone():%Y-%m-%d %H:%M}  {url}")

    db = sfm_db()
    raw = b""
    with closing(sqlite3.connect(db, timeout=15)) as con:
        row = con.execute("SELECT path, remoteURL FROM profiles WHERE name=?", (PROFILE,)).fetchone()
        action = None
        if row:
            path = (row[0] or "").strip() or free_config_path(con, db)
            old = (row[1] or "").strip()
            target = db.parent / path
            print(f"sfm       {PROFILE}            {old}")
            if old == url and is_valid_config(target):
                print("result    already up to date")
                raw = target.read_bytes()
            else:
                action = "updated" if old != url else "restored"
        else:
            path, old = free_config_path(con, db), None
            target = db.parent / path
            action = "created"

        if action is not None:
            raw = download_config(url)  # before touching SFM: if the feed is down, nothing is changed

            was_running = sfm_running()
            if was_running:
                quit_sfm()
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                tmp = target.with_name(target.name + ".tmp")
                tmp.write_bytes(raw)
                os.replace(tmp, target)
                stamp = now_stamp()
                if row is None:
                    order = con.execute('SELECT COALESCE(MAX("order"), -1) + 1 FROM profiles').fetchone()[0]
                    con.execute(
                        'INSERT INTO profiles (name, "order", type, path, remoteURL, autoUpdate, lastUpdated, autoUpdateInterval) '
                        "VALUES (?, ?, ?, ?, ?, 1, ?, ?)",
                        (PROFILE, order, REMOTE_PROFILE_TYPE, path, url, stamp, AUTO_UPDATE_INTERVAL),
                    )
                else:
                    con.execute(
                        "UPDATE profiles SET path=?, remoteURL=?, lastUpdated=? WHERE name=?",
                        (path, url, stamp, PROFILE),
                    )
                con.commit()
            finally:
                if was_running:
                    subprocess.run(["open", "-a", "SFM"])
            print(f"result    {action} -> {url}")

    try:
        publish(raw)
    except Exception as e:
        sys.exit(f"repo publish failed: {e}")


if __name__ == "__main__":
    main()