#!/usr/bin/env bash
# Kill browsers left behind by `playwright-cli open`.
#
# `playwright-cli open` detaches the browser on purpose, so later commands
# (click, snapshot) can reach the same page. Nothing reaps it but an explicit
# `playwright-cli close`. An agent that errors or is interrupted never runs
# that line, so the browser survives for days. It also drives the installed
# Google Chrome, so a stray instance steals the dock icon: clicking Chrome
# activates the headless process instead of opening a window.
#
# Only processes older than MIN_AGE_SECONDS are killed. A parallel Claude
# session with a live browser is therefore never touched.
#
# Override the age with PLAYWRIGHT_STRAY_MIN_AGE (seconds).
# Set PLAYWRIGHT_STRAY_VERBOSE=1 to print what was killed.

set -uo pipefail

MIN_AGE_SECONDS="${PLAYWRIGHT_STRAY_MIN_AGE:-28800}" # 8 hours

# ps etime is [[DD-]HH:]MM:SS
etime_to_seconds() {
	local e="$1" d=0 h=0 m=0 s=0 a b c
	case "$e" in
	*-*)
		d="${e%%-*}"
		e="${e#*-}"
		;;
	esac
	IFS=: read -r a b c <<<"$e"
	if [ -n "${c:-}" ]; then
		h="$a" m="$b" s="$c"
	else
		m="$a" s="${b:-0}"
	fi
	echo $((10#${d:-0} * 86400 + 10#${h:-0} * 3600 + 10#${m:-0} * 60 + 10#${s:-0}))
}

# Never kill this script or anything that spawned it. A shell whose command
# line merely mentions the pattern below would otherwise match itself.
self_tree=" "
_p=$$
while [ "${_p:-0}" -gt 1 ]; do
	self_tree="${self_tree}${_p} "
	_p="$(ps -o ppid= -p "$_p" 2>/dev/null | tr -d ' ')"
done

killed=0
while read -r pid etime rest; do
	case "$self_tree" in
	*" $pid "*) continue ;;
	esac
	# Helper processes die with their root; only match the browser root.
	case "$rest" in
	*Helper*) continue ;;
	esac
	# Require the real flag, not a passing mention of the path. Matches
	# installed Chrome and bundled Chromium alike.
	case "$rest" in
	*--user-data-dir=*playwright_*_profile-*) ;;
	*) continue ;;
	esac
	age="$(etime_to_seconds "$etime")"
	[ "$age" -ge "$MIN_AGE_SECONDS" ] || continue
	if kill "$pid" 2>/dev/null; then
		killed=$((killed + 1))
		[ "${PLAYWRIGHT_STRAY_VERBOSE:-}" = "1" ] && echo "killed stray browser pid=$pid age=${age}s" >&2
	fi
done < <(ps -eo pid=,etime=,command= 2>/dev/null)

if [ "$killed" -gt 0 ]; then
	printf '{"systemMessage":"Cleaned up %d stray playwright browser(s)."}\n' "$killed"
fi

exit 0
