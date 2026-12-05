#!/bin/bash

# Read JSON input from stdin
input=$(cat)

# Extract values from JSON
cwd=$(echo "$input" | jq -r '.workspace.current_dir')
project_dir=$(echo "$input" | jq -r '.workspace.project_dir')
model=$(echo "$input" | jq -r '.model.display_name')
context_max=$(echo "$input" | jq -r '.context_window.context_window_size // 200000')

used_percentage=$(echo "$input" | jq -r '.context_window.used_percentage // 0')
used_percent=$(echo "$used_percentage" | cut -d. -f1)
# Calculate tokens from percentage to match /context
total_tokens=$(echo "$used_percentage $context_max" | awk '{printf "%.0f", ($1 / 100) * $2}')

# Project name (last part of project directory)
project_name=$(basename "$project_dir")

# Git branch function
git_branch() {
  cd "$1" 2>/dev/null || return
  git rev-parse --is-inside-work-tree >/dev/null 2>&1 || return

  local branch dirty untracked
  branch=$(git symbolic-ref --quiet --short HEAD 2>/dev/null || git rev-parse --short HEAD 2>/dev/null)
  [[ -n $(git -c core.useBuiltinFSMonitor=false status --porcelain 2>/dev/null) ]] && dirty="*"
  [[ -n $(git ls-files --others --exclude-standard 2>/dev/null) ]] && untracked="?"
  echo "${branch}${dirty}${untracked}"
}

# Progress bar function with color based on percentage
progress_bar() {
  local percent=$1
  local width=10
  local filled=$((percent * width / 100))
  local empty=$((width - filled))
  local bar=""
  local color=""
  local blink=""

  # Determine color based on percentage
  if [[ $percent -ge 90 ]]; then
    color="31"  # Red
    blink="5"   # Blink
  elif [[ $percent -ge 70 ]]; then
    color="31"  # Red
  elif [[ $percent -ge 50 ]]; then
    color="38;5;208"  # Orange
  elif [[ $percent -ge 33 ]]; then
    color="33"  # Yellow
  else
    color="32"  # Green
  fi

  # Build the bar
  for ((i=0; i<filled; i++)); do bar+="█"; done
  for ((i=0; i<empty; i++)); do bar+="░"; done

  # Return the formatted bar with proper escape codes
  if [[ -n $blink ]]; then
    printf "\033[%s;%sm%s\033[0m" "$blink" "$color" "$bar"
  else
    printf "\033[%sm%s\033[0m" "$color" "$bar"
  fi
}

# Get git branch
git_info=$(git_branch "$cwd")

# Build progress bar
bar=$(progress_bar "$used_percent")

# Format tokens (always show K with decimal)
format_tokens() {
  local tokens=$1
  local k=$((tokens / 1000))
  local decimal=$(( (tokens % 1000) / 100 ))
  echo "${k}.${decimal}K"
}

used_fmt=$(format_tokens "$total_tokens")
max_fmt=$(format_tokens "$context_max")

# Extract rate limit fields (optional — absent until first API response)
five_pct=$(echo "$input" | jq -r '.rate_limits.five_hour.used_percentage // empty')
week_pct=$(echo "$input" | jq -r '.rate_limits.seven_day.used_percentage // empty')

# Format rate limit percentage as integer
fmt_rate_pct() {
  local pct=$1
  printf "%.0f" "$pct"
}

# Build the status line
# Model | Progress bar | Percentage | Tokens | Rate limits | Git branch | Project
printf "\033[36m%s\033[0m \033[90m│\033[0m " "$model"
printf "%s \033[90m│\033[0m " "$bar"
printf "\033[35m%s%%\033[0m \033[90m│\033[0m " "$used_percent"
printf "\033[32m%s / %s\033[0m" "$used_fmt" "$max_fmt"

if [[ -n $five_pct ]]; then
  five_int=$(fmt_rate_pct "$five_pct")
  printf " \033[90m│\033[0m \033[38;5;141m5h: %s%%\033[0m" "$five_int"
fi

if [[ -n $week_pct ]]; then
  week_int=$(fmt_rate_pct "$week_pct")
  printf " \033[90m│\033[0m \033[38;5;141m7d: %s%%\033[0m" "$week_int"
fi

if [[ -n $git_info ]]; then
  printf " \033[90m│\033[0m \033[33m%s\033[0m" "$git_info"
fi

printf " \033[90m│\033[0m \033[34m%s\033[0m" "$project_name"
