#!/bin/bash

# Drain stdin immediately to prevent blocking
cat > /dev/null &

# Kill any existing caffeinate process to prevent duplicates
pkill -f "caffeinate -is" 2>/dev/null || true

# Start caffeinate fully detached (nohup + redirect output + disown)
nohup caffeinate -is </dev/null >/dev/null 2>&1 &
disown

exit 0
