#!/bin/sh
# Starts the "has Notion changed?" check of the SANDBOX site. GitHub's cron runs only every few hours,
# so a LaunchAgent on the office Mac calls this every 10 minutes (cms/global.fastforward.sandbox-sync.plist).
# Installed copy: ~/Library/Application Support/sandbox-sync/trigger.sh (outside ~/Documents, which
# background jobs may not read).
GH=/opt/homebrew/bin/gh; [ -x "$GH" ] || GH="$HOME/.local/bin/gh"
LOG="$HOME/Library/Application Support/sandbox-sync/trigger.log"
out="$("$GH" workflow run site.yml -R SGX1992/sandbox-site -f only_if_changed=true 2>&1)"; code=$?
echo "$(date '+%Y-%m-%d %H:%M:%S') exit=$code $out" >> "$LOG"
tail -n 200 "$LOG" > "$LOG.tmp" && mv "$LOG.tmp" "$LOG"
