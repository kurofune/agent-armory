#!/usr/bin/env bash
# Link the store's bd prime template to the place bd reads its global PRIME.md.
#
# bd finds that folder with Go's os.UserConfigDir: ~/Library/Application Support
# on macOS, $XDG_CONFIG_HOME or ~/.config elsewhere. A chezmoi `symlink_` source
# cannot follow XDG_CONFIG_HOME, so a script places this link.
set -euo pipefail

SRC="${HOME}/.agents/harness/beads/PRIME.md"
[ -f "${SRC}" ] || { echo "beads-prime: no ${SRC}; nothing to do"; exit 0; }

case "$(uname -s)" in
  Darwin) dir="${HOME}/Library/Application Support/beads" ;;
  *)      dir="${XDG_CONFIG_HOME:-${HOME}/.config}/beads" ;;
esac
mkdir -p "${dir}"
link="${dir}/PRIME.md"
if [ -e "${link}" ] && [ ! -L "${link}" ]; then
  mv "${link}" "${link}.before-armory"
  echo "beads-prime: kept the PRIME.md that was here as ${link}.before-armory"
fi
target="$(python3 -c 'import os, sys; print(os.path.relpath(*map(os.path.realpath, sys.argv[1:])))' "${SRC}" "${dir}")"
ln -sfn "${target}" "${link}"
echo "beads-prime: ${dir}/PRIME.md -> ${target}"
