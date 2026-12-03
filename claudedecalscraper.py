#!/usr/bin/env python3
"""
Poll a page on an interval and alert when its content actually changes.
 
Usage:
    uv run watch_decal.py
    uv run watch_decal.py --url https://berkeleydecal.com --interval 600
    uv run watch_decal.py --selector "#course-list"   # only watch part of the page
 
Leave it running in a terminal, or detach it into the background:
    nohup uv run watch_decal.py > watch.log 2>&1 &
    # ... later, to stop it:
    jobs -l          # find the PID
    kill <PID>
 
State (last hash, timestamps) is kept in watch_state.json, and every
detected change is saved as a full HTML snapshot in snapshots/, so you can
diff before/after instead of just knowing "something changed."
 
Discord: every line this script would normally print — baseline capture,
"no change" checks, failed checks, and change detections — is mirrored
into a Discord channel, not just the change alerts. Only the actual
change-detected line carries a real @-ping; the routine status lines post
quietly (no ping) so you're not getting buzzed every 10 minutes.
 
    1. Create a webhook in your server: Channel Settings -> Integrations ->
       Webhooks -> New Webhook -> Copy Webhook URL.
    2. Get your Discord user ID: User Settings -> Advanced -> enable
       Developer Mode, then right-click your own name/avatar -> Copy User ID.
    3.
        export DISCORD_WEBHOOK_URL="https://discord.com/api/webhooks/..."
        export DISCORD_USER_ID="123456789012345678"
        uv run watch_decal.py
 
Both are read from the environment so you never have to put a secret URL
or your ID in your shell history or commit it to a repo. On macOS a native
notification banner also fires automatically on change, no setup needed —
that one's just a local pop-up on the machine running the script.
 
Heads up: mirroring every check to Discord means ~6 messages/hour landing
in the channel at the default 10-minute interval. If that's too noisy,
run with --quiet-discord to only send the change-detected line.
"""
 
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
 
from scrapling.fetchers import StealthyFetcher
from scrapling.parser import Selector
 
STATE_FILE = Path("watch_state.json")
SNAPSHOT_DIR = Path("snapshots")
 
 
def fetch_html(url: str) -> str:
    page = StealthyFetcher.fetch(url, headless=True, network_idle=True, wait=2000)
    return page.html_content
 
 
def normalize(html: str) -> str:
    """
    Strip the stuff that changes on every single request but has nothing to
    do with real page content: <script>/<style> blocks (Next.js embeds a
    __NEXT_DATA__ JSON blob here that can carry build ids/timestamps),
    nonce attributes, and incidental whitespace. Without this, comparing
    raw HTML length/hash on a Next.js site is noisy — two fetches of an
    *unchanged* page can still come back different sizes, which is exactly
    the "very inconsistent" behavior you ran into with the length check.
    """
    html = re.sub(r"<script\b[^>]*>.*?</script>", "", html, flags=re.DOTALL | re.IGNORECASE)
    html = re.sub(r"<style\b[^>]*>.*?</style>", "", html, flags=re.DOTALL | re.IGNORECASE)
    html = re.sub(r'\snonce="[^"]*"', "", html)
    html = re.sub(r"\s+", " ", html).strip()
    return html
 
 
def content_hash(html: str, selector: str | None) -> str:
    if selector:
        matches = Selector(html).css(selector).getall()
        html = "".join(matches)
    return hashlib.sha256(normalize(html).encode("utf-8")).hexdigest()
 
 
def notify_mac(title: str, message: str):
    """Best-effort macOS notification banner; silently does nothing if unavailable
    (e.g. when this is running on a Linux server instead of your Mac)."""
    try:
        subprocess.run(
            ["osascript", "-e", f'display notification "{message}" with title "{title}"'],
            check=False,
        )
    except FileNotFoundError:
        pass
 
 
def send_discord(webhook_url: str, content: str):
    """POST one plain-text message to a Discord channel via an incoming webhook."""
    payload = json.dumps({"content": content}).encode("utf-8")
    req = urllib.request.Request(
        webhook_url,
        data=payload,
        headers={
            "Content-Type": "application/json",
            # Discord/Cloudflare's edge sometimes 403s the default urllib
            # User-Agent ("Python-urllib/3.x") as looking bot-like. A normal
            # browser-style UA avoids that.
            "User-Agent": "Mozilla/5.0 (compatible; DecalWatcher/1.0)",
        },
        method="POST",
    )
    try:
        urllib.request.urlopen(req, timeout=10)
    except urllib.error.HTTPError as e:
        # HTTPError carries the actual response body, which is the real
        # reason ("Invalid Webhook Token", "Missing Access", a Cloudflare
        # challenge page, etc.) — print it instead of just the status code.
        body = e.read().decode("utf-8", errors="replace")[:500]
        print(f"Discord notification failed: HTTP {e.code} {e.reason} — {body}", file=sys.stderr)
    except urllib.error.URLError as e:
        print(f"Discord notification failed: {e}", file=sys.stderr)
 
 
def log(message: str, *, discord_webhook: str | None = None, mention_user_id: str | None = None,
        quiet_discord: bool = False, stream=sys.stdout):
    """Print a line locally and, unless suppressed, mirror it to Discord too.
 
    mention_user_id is only ever set on the actual change-detected call —
    that's the one line that should ping you. Every other status line (or
    all of them, if quiet_discord is set) posts without a mention.
    """
    print(message, file=stream)
    if not discord_webhook:
        return
    if quiet_discord and mention_user_id is None:
        return
    content = f"<@{mention_user_id}> {message}" if mention_user_id else message
    send_discord(discord_webhook, content)
 
 
def load_state():
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text())
    return None
 
 
def save_state(state):
    STATE_FILE.write_text(json.dumps(state, indent=2))
 
 
def main():
    parser = argparse.ArgumentParser(description="Watch a page for changes")
    parser.add_argument("--url", default="https://berkeleydecal.com")
    parser.add_argument("--interval", type=int, default=600, help="seconds between checks")
    parser.add_argument(
        "--selector",
        default=None,
        help="only watch this CSS selector's HTML instead of the whole page "
        "(recommended — e.g. the container that lists classes)",
    )
    parser.add_argument(
        "--discord-webhook",
        default=os.environ.get("DISCORD_WEBHOOK_URL"),
        help="Discord webhook URL to post change alerts to (default: DISCORD_WEBHOOK_URL env var)",
    )
    parser.add_argument(
        "--discord-user-id",
        default=os.environ.get("DISCORD_USER_ID"),
        help="Your Discord user ID to @-mention on the change-detected line (default: DISCORD_USER_ID env var)",
    )
    parser.add_argument(
        "--quiet-discord",
        action="store_true",
        help="Only send the change-detected alert to Discord, not every routine status line",
    )
    args = parser.parse_args()
 
    SNAPSHOT_DIR.mkdir(exist_ok=True)
    state = load_state()
 
    def say(message, mention=False, stream=sys.stdout):
        log(
            message,
            discord_webhook=args.discord_webhook,
            mention_user_id=args.discord_user_id if mention else None,
            quiet_discord=args.quiet_discord,
            stream=stream,
        )
 
    if args.discord_webhook:
        masked = args.discord_webhook[:45] + "..." if len(args.discord_webhook) > 45 else args.discord_webhook
        print(f"Discord webhook configured: {masked}")
    else:
        print("Discord webhook NOT configured (DISCORD_WEBHOOK_URL is empty/unset) — "
              "messages will only print locally, nothing gets sent.")
 
    say(f"Watching {args.url} every {args.interval}s. Ctrl+C to stop.")
 
    while True:
        timestamp = datetime.now().isoformat(timespec="seconds")
        try:
            html = fetch_html(args.url)
            new_hash = content_hash(html, args.selector)
 
            if state is None:
                say(f"[{timestamp}] Baseline captured ({len(html):,} chars).")
                (SNAPSHOT_DIR / "baseline.html").write_text(html, encoding="utf-8")
                state = {"hash": new_hash, "last_checked": timestamp, "length": len(html)}
                save_state(state)
            elif new_hash != state["hash"]:
                snapshot_path = SNAPSHOT_DIR / f"changed_{timestamp.replace(':', '-')}.html"
                snapshot_path.write_text(html, encoding="utf-8")
                notify_mac("berkeleydecal.com changed", f"New content detected — {snapshot_path.name}")
                say(
                    f"[{timestamp}] CHANGE DETECTED "
                    f"(was {state['length']:,} chars, now {len(html):,}) — {snapshot_path.name}",
                    mention=True,
                )
                state = {"hash": new_hash, "last_checked": timestamp, "length": len(html)}
                save_state(state)
            else:
                say(f"[{timestamp}] No change ({len(html):,} chars).")
                state["last_checked"] = timestamp
                save_state(state)
 
        except Exception as e:
            # A single failed fetch (site hiccup, network blip) shouldn't kill
            # the whole watcher — log it and keep going.
            say(f"[{timestamp}] Check failed: {e}", stream=sys.stderr)
 
        time.sleep(args.interval)
 
 
if __name__ == "__main__":
    main()