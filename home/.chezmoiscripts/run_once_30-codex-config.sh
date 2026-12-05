#!/usr/bin/env bash
# Seed ~/.codex/config.toml on a machine that does not have one yet.
#
# Codex WRITES this file continuously (project trust levels, hook trusted_hash
# entries, NUX counters, marketplace paths), so it is never symlinked and never
# overwritten. Fresh machine -> write the seed. Existing file -> report which
# durable keys are missing and let a human reconcile. Blindly merging TOML
# would either duplicate keys (parse error) or delete app-generated state.
set -euo pipefail

SEED="${HOME}/.agents/harness/codex/config.seed.toml"
LIVE="${HOME}/.codex/config.toml"

[ -f "${SEED}" ] || { echo "codex-config: no seed at ${SEED}"; exit 0; }

if [ ! -f "${LIVE}" ]; then
  mkdir -p "$(dirname "${LIVE}")"
  cp "${SEED}" "${LIVE}"
  chmod 600 "${LIVE}"
  echo "codex-config: seeded ${LIVE}"
  exit 0
fi

python3 - "${SEED}" "${LIVE}" <<'PY'
import sys, tomllib

seed_path, live_path = sys.argv[1], sys.argv[2]
with open(seed_path, "rb") as fh:
    seed = tomllib.load(fh)
with open(live_path, "rb") as fh:
    live = tomllib.load(fh)

drift = []
for key, want in seed.items():
    if isinstance(want, dict):
        have = live.get(key, {})
        for sub, val in want.items():
            if have.get(sub) != val:
                drift.append(f"  {key}.{sub} = {val!r}  (live: {have.get(sub)!r})")
    elif live.get(key) != want:
        drift.append(f"  {key} = {want!r}  (live: {live.get(key)!r})")

if drift:
    print("codex-config: config.toml exists; these durable prefs differ from the seed:")
    print("\n".join(drift))
    print("codex-config: reconcile by hand — not merging automatically.")
else:
    print("codex-config: live config.toml already matches the seed")
PY
