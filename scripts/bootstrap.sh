#!/usr/bin/env bash
# Bring a fresh machine up to this store's agent config.
#
# Run it from a clone of armory, after the prerequisites it cannot do for
# you (it prints those at the end):
#
#     git clone https://github.com/kurofune/agent-armory.git ~/.agents
#     ~/.agents/scripts/bootstrap.sh
#
# The one thing that MUST happen before the first apply is writing
# ~/.config/chezmoi/chezmoi.toml. `chezmoi init --source=` does NOT persist
# sourceDir, so without this file chezmoi looks in ~/.local/share/chezmoi,
# finds nothing, and cheerfully applies an empty source — which reads as
# success. That trap is the whole reason this script exists.
#
# Idempotent: safe to re-run. It never overwrites an existing chezmoi.toml
# that already points somewhere; it reports and stops instead.
set -euo pipefail

AUTO_YES=0
for arg in "$@"; do
  case "${arg}" in
    -y|--yes) AUTO_YES=1 ;;
    -h|--help)
      echo "Usage: bootstrap.sh [--yes]"
      echo "  -y, --yes   Back up and replace any pre-existing harness config without prompting"
      exit 0
      ;;
    *)
      echo "bootstrap: unknown option: ${arg}" >&2
      exit 2
      ;;
  esac
done

# The store location is NOT configurable. Every .chezmoiscript resolves
# "${HOME}/.agents" directly, harnesses.toml records absolute harness homes, and
# the skill symlinks are relative paths computed against this depth. A STORE
# override here would only get as far as the first script and then fail on a
# missing Brewfile. If it ever needs to move, it moves in all of those places.
STORE="${HOME}/.agents"
CHEZMOI_CONFIG="${HOME}/.config/chezmoi/chezmoi.toml"

say() { printf '\n\033[1m==> %s\033[0m\n' "$1"; }
warn() { printf '    ! %s\n' "$1"; }
ok() { printf '    ok %s\n' "$1"; }

# ---------------------------------------------------------------- 1. the store

say "Checking the store"
[ -d "${STORE}" ] || {
  echo "bootstrap: no store at ${STORE}." >&2
  echo "  git clone https://github.com/kurofune/agent-armory.git ${STORE}" >&2
  exit 1
}
[ -f "${STORE}/.chezmoiroot" ] || {
  echo "bootstrap: ${STORE}/.chezmoiroot missing — wrong repo, or a shallow copy." >&2
  exit 1
}
ok "${STORE} (source root: ${STORE}/$(cat "${STORE}/.chezmoiroot"))"

# --------------------------------------------------------------- 2. chezmoi

say "Checking chezmoi"
if ! command -v chezmoi >/dev/null 2>&1; then
  if command -v brew >/dev/null 2>&1; then
    warn "chezmoi absent — installing via Homebrew"
    HOMEBREW_NO_AUTO_UPDATE=1 brew install chezmoi
  else
    echo "bootstrap: chezmoi absent and no Homebrew to install it." >&2
    echo "  Install Homebrew first: https://brew.sh" >&2
    exit 1
  fi
fi
ok "$(chezmoi --version | head -1)"

# ------------------------------------------------- 3. sourceDir, before apply

say "Setting chezmoi sourceDir"
ALREADY_CONFIGURED=0
if [ -f "${CHEZMOI_CONFIG}" ]; then
  current="$(chezmoi source-path 2>/dev/null || echo '')"
  if [ "${current}" = "${STORE}/$(cat "${STORE}/.chezmoiroot")" ] || [ "${current}" = "${STORE}" ]; then
    ok "already points at ${STORE}"
    ALREADY_CONFIGURED=1
  else
    warn "${CHEZMOI_CONFIG} exists and resolves to: ${current:-<unreadable>}"
    warn "Refusing to overwrite someone else's chezmoi config. Reconcile by hand."
    exit 1
  fi
fi

if [ "${ALREADY_CONFIGURED}" = "0" ]; then
  conflicts=()
  for rel in ".claude/settings.json" ".claude/CLAUDE.md" ".codex/AGENTS.md" ".gemini/GEMINI.md"; do
    target="${HOME}/${rel}"
    if [ -e "${target}" ] || [ -L "${target}" ]; then
      if [ -L "${target}" ]; then
        resolved="$(readlink "${target}" || true)"
        case "${resolved}" in *".agents/"*) continue ;; esac
      fi
      conflicts+=("${rel}")
    fi
  done
  if [ "${#conflicts[@]}" -gt 0 ]; then
    backup_dir="${HOME}/.agents-backup-$(date +%Y%m%d-%H%M%S)"
    warn "Existing harness config would be replaced by chezmoi apply:"
    for rel in "${conflicts[@]}"; do
      warn "  ${HOME}/${rel}"
    done
    if [ "${AUTO_YES}" != "1" ]; then
      if [ -t 0 ]; then
        printf '    Back up to %s and continue? [y/N] ' "${backup_dir}"
        read -r reply
        case "${reply}" in
          y|Y|yes|YES) ;;
          *) echo "bootstrap: aborted; no files changed." >&2; exit 1 ;;
        esac
      else
        echo "bootstrap: existing harness files would be overwritten; re-run interactively or with --yes to back them up and continue." >&2
        exit 1
      fi
    fi
    for rel in "${conflicts[@]}"; do
      mkdir -p "${backup_dir}/$(dirname "${rel}")"
      cp -R -P "${HOME}/${rel}" "${backup_dir}/${rel}"
    done
    ok "backed up ${#conflicts[@]} file(s) to ${backup_dir}"
  fi
  mkdir -p "$(dirname "${CHEZMOI_CONFIG}")"
  cat > "${CHEZMOI_CONFIG}" <<EOF
# Machine-local. The armory repo is the chezmoi source; .chezmoiroot
# inside it redirects the source root to ${STORE}/home, leaving skills/,
# docs/ and scripts/ unmanaged.
sourceDir = "${STORE}"
EOF
  ok "wrote ${CHEZMOI_CONFIG}"
fi

# ------------------------------------------------------------------ 4. apply

say "Applying"
chezmoi apply
ok "applied"

# ------------------------------------------------------------------ 5. beads

# A clone carries .beads/ config but no Dolt database; the issues live in
# refs/dolt/data on the git origin. `bd bootstrap` clones them and never
# deletes, so a re-run only validates. The hooks path is per-clone git config.
say "Restoring beads"
beads_fail=0
if [ ! -d "${STORE}/.beads" ]; then
  ok "no .beads in the store — nothing to restore"
elif ! command -v bd >/dev/null 2>&1; then
  warn "no bd on PATH — install beads (Brewfile), then: cd ${STORE} && bd bootstrap --yes"
  beads_fail=1
else
  if (cd "${STORE}" && bd bootstrap --yes); then
    ok "bd bootstrap"
  else
    warn "bd bootstrap failed — rerun: cd ${STORE} && bd bootstrap --yes"
    beads_fail=1
  fi
  hooks="$(git -C "${STORE}" config --get core.hooksPath || true)"
  if [ -z "${hooks}" ]; then
    git -C "${STORE}" config core.hooksPath .beads/hooks
    ok "core.hooksPath = .beads/hooks"
  else
    ok "core.hooksPath already ${hooks}"
  fi
fi

# ------------------------------------------------------- 6. Claude app state

# ~/.claude.json is app state Claude Code rewrites, so chezmoi cannot own it.
# Chrome costs ~2,460 prompt tokens per session; `claude --chrome` turns it on.
say "Claude in Chrome: off by default"
claude_json="${HOME}/.claude.json"
if command -v jq >/dev/null 2>&1; then
  [ -f "${claude_json}" ] || printf '{}\n' > "${claude_json}"
  jq '.claudeInChromeDefaultEnabled = false' "${claude_json}" > "${claude_json}.tmp" \
    && mv -f "${claude_json}.tmp" "${claude_json}"
  ok "claudeInChromeDefaultEnabled = false"
else
  warn "no jq — set claudeInChromeDefaultEnabled to false in ${claude_json} by hand"
fi

# ------------------------------------------------------------------ 7. verify

say "Verifying"
fail=${beads_fail}
for h in claude codex; do
  d="${HOME}/.${h}/skills"
  if [ -d "${d}" ]; then
    n=$(find "${d}" -maxdepth 1 -type l | wc -l | tr -d ' ')
    broken=$(find "${d}" -maxdepth 1 -type l ! -exec test -e {} \; -print | wc -l | tr -d ' ')
    if [ "${broken}" != "0" ]; then warn "${h}: ${broken} broken skill links"; fail=1
    else ok "${h}: ${n} skill links, all resolve"; fi
  else
    warn "${h}: no skills dir (harness not installed, or disabled in harnesses.toml)"
  fi
done

# The loop above judges each harness alone, so it cannot see the failure that
# matters most: two harnesses at DIFFERENT counts, every link resolving, both
# reported healthy. Parity compares each enabled harness's store-owned links
# to the set the registry says it should carry, and names any gap.
# tomllib needs python >= 3.11; the Brewfile installs one, and apply runs the
# Brewfile before this — so a machine that applied has it. Guard anyway.
if [ ! -f "${STORE}/harnesses.toml" ]; then
  ok "parity: skipped — no harnesses.toml to define the harness set"
elif ! python3 -c 'import tomllib' 2>/dev/null; then
  warn "parity: skipped — python3 lacks tomllib (need >= 3.11)"
  fail=1
else
  python3 - "${STORE}" <<'PY' || fail=1
import os, sys, tomllib

store = sys.argv[1]
skills_root = os.path.realpath(os.path.join(store, "skills"))

with open(os.path.join(store, "harnesses.toml"), "rb") as fh:
    harnesses = tomllib.load(fh)

available = sorted(
    d for d in os.listdir(skills_root)
    if os.path.isdir(os.path.join(skills_root, d)) and not d.startswith(".")
) if os.path.isdir(skills_root) else []

bad = False
for name, cfg in harnesses.items():
    if not cfg.get("enabled", False):
        continue
    link_dir = os.path.join(os.path.expanduser(cfg["home"]),
                            cfg.get("skills_dir", "skills"))
    if not os.path.isdir(link_dir):
        print(f"    ! parity: {name}: no skills dir to compare")
        continue

    wanted = available if cfg.get("skills", "*") == "*" else sorted(cfg["skills"])

    # Only links that point into the store are ours to judge. A real
    # directory or a foreign link is someone else's skill; leave it out.
    deployed = set()
    for entry in os.listdir(link_dir):
        link = os.path.join(link_dir, entry)
        if os.path.islink(link) and \
           os.path.realpath(link).startswith(skills_root + os.sep):
            deployed.add(entry)

    missing = [s for s in wanted if s not in deployed]
    extra = sorted(deployed - set(wanted))
    if missing:
        print(f"    ! parity: {name}: missing {', '.join(missing)}")
    if extra:
        print(f"    ! parity: {name}: not in the wanted set: {', '.join(extra)}")
    if missing or extra:
        bad = True
    else:
        print(f"    ok parity: {name}: matches the store ({len(wanted)} skills)")

sys.exit(1 if bad else 0)
PY
fi

# The harness config links, which the skills loop above does not see. Each
# `symlink_` file under home/ is one link chezmoi places; ask the same tree
# chezmoi reads, so a link added there is checked without touching this script.
# Only a whole path component named dot_x becomes .x — a blanket rewrite would
# mangle a filename that merely contains it, and then report the wrong path.
links="$(find "${STORE}/home" -name 'symlink_*' 2>/dev/null || true)"
n=0
broken=0
while IFS= read -r src; do
  [ -n "${src}" ] || continue
  rel="${src#"${STORE}/home/"}"
  deployed="${HOME}/$(printf '%s\n' "${rel}" \
    | sed -e 's|^dot_|.|' -e 's|/dot_|/.|g' -e 's|/symlink_|/|' -e 's|^symlink_||')"
  n=$((n + 1))
  # -e follows the link, so this catches "never placed" and "placed but
  # dangling" alike. Both leave the harness without the file.
  [ -e "${deployed}" ] || {
    broken=$((broken + 1))
    warn "config: missing or broken: ${deployed}"
    fail=1
  }
done <<EOF
${links}
EOF
if [ "${n}" = "0" ]; then
  ok "config: no links to place"
elif [ "${broken}" = "0" ]; then
  ok "config: ${n} links, all resolve"
fi
[ "${fail}" = "0" ] || warn "verification found problems above"

# ------------------------------------------------- 8. what this cannot do

cat <<'EOF'

==> Still manual — nothing here can clone these

  1. Claude Code login            `claude` and sign in
  2. Codex auth                   ~/.codex/auth.json (sign in via the Codex app)
  3. Antigravity CLI login        `agy` and sign in
  4. GitHub credentials           needed BEFORE cloning private repos
  5. Chrome extension permissions per-site, granted in the extension UI
  6. Herdr                        install separately; the SessionStart hook is
                                  guarded, so its absence is not an error
  7. Homebrew                     https://brew.sh
  8. GUI secrets (optional, Mac)  run `armory secrets-gui enable` if Dock-launched
                                  apps should read ~/.config/agents/secrets.env

Then open a fresh Claude Code session and confirm: the statusline renders, and
/output-style lists ste-concise.
EOF
