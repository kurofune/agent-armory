#!/bin/bash
# Hand the agent API keys to apps launched from the Dock/Finder, which never read
# ~/.zshenv. Run at login by ~/Library/LaunchAgents/com.agents.secrets-env.plist.
# Every GUI app in this login session can read these variables.
f="$HOME/.config/agents/secrets.env"
[ -r "$f" ] || exit 0
while IFS='=' read -r key value; do
  case "$key" in ''|\#*) continue ;; esac
  [ -n "$value" ] && launchctl setenv "$key" "$value"
done < "$f"
