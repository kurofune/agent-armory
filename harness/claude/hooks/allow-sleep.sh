#!/bin/bash

# Drain stdin immediately to prevent blocking
cat > /dev/null &

# Kill the caffeinate process when Claude stops
pkill -f "caffeinate -is" 2>/dev/null || true

exit 0
