#!/bin/sh
set -eu

main() {
  ORIG_PATH="${PATH:-}"
  REPO="${ARMORY_REPO:-https://github.com/kurofune/agent-armory.git}"
  TARGET_HOME="${ARMORY_HOME:-$HOME}"
  STORE="${AGENTS_STORE:-$TARGET_HOME/.agents}"

  if ! command -v git >/dev/null 2>&1; then
    echo "armory install: git is required. Install git and re-run (macOS: xcode-select --install)." >&2
    exit 1
  fi

  for d in "${UV_TOOL_BIN_DIR:-}" "$HOME/.local/bin" "$HOME/.cargo/bin"; do
    if [ -n "$d" ] && [ -d "$d" ]; then
      case ":$PATH:" in
        *":$d:"*) ;;
        *) PATH="$d:$PATH" ;;
      esac
    fi
  done
  export PATH

  if ! command -v uv >/dev/null 2>&1; then
    if ! command -v curl >/dev/null 2>&1; then
      echo "armory install: uv is missing and curl is not available to install it." >&2
      exit 1
    fi
    echo "armory install: installing uv..."
    curl -LsSf https://astral.sh/uv/install.sh | sh
    PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
    export PATH
  fi

  BACKUP=""
  if [ -d "$STORE/.git" ] && [ -f "$STORE/harnesses.toml" ]; then
    echo "armory install: using existing Agent Armory checkout at $STORE"
  elif [ -e "$STORE" ] || [ -L "$STORE" ]; then
    if [ -d "$STORE" ] && [ ! -L "$STORE" ] && [ -z "$(ls -A "$STORE")" ]; then
      rmdir "$STORE"
    else
      BACKUP="${STORE}.bak"
      if [ -e "$BACKUP" ] || [ -L "$BACKUP" ]; then
        BACKUP="${STORE}.bak-$(date +%Y%m%d-%H%M%S)"
      fi
      echo "armory install: moving existing $STORE -> $BACKUP"
      mv "$STORE" "$BACKUP"
    fi
  fi

  if [ ! -d "$STORE" ]; then
    echo "armory install: cloning $REPO -> $STORE"
    git clone "$REPO" "$STORE"
  fi

  uv tool install --editable --force "$STORE"
  uv tool update-shell

  BIN_DIR="$(uv tool dir --bin)"
  ARMORY_BIN="$BIN_DIR/armory"
  if [ ! -x "$ARMORY_BIN" ]; then
    ARMORY_BIN="$(command -v armory)"
  fi

  if [ -n "$BACKUP" ]; then
    "$ARMORY_BIN" migrate "$BACKUP"
  fi
  "$ARMORY_BIN" apply
  "$ARMORY_BIN" doctor

  case ":$ORIG_PATH:" in
    *":$BIN_DIR:"*) ;;
    *)
      printf '\nOpen a new terminal (or run: export PATH="%s:$PATH") to use armory in this shell.\n' "$BIN_DIR"
      ;;
  esac
}

main "$@"
