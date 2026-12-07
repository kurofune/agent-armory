#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Game-neutral blind art review packet builder, canary gate, rubric checker, and round recorder.

Implements Stage 7 (`art-review`) from a per-repo `rubric.json`. Works in two modes:
  1. Standalone CLI for directory-captured sheets (e.g. Godot/board captures or `--sheets-cmd` hooks).
  2. Importable library for engine-integrated wrappers (e.g. a game's studio page passing a provider object).

  uv run review.py --test
  uv run review.py packet --rubric art/reviews/rubric.json --candidate hero=dir/ [--settled settled.md] [--canary]
  uv run review.py record --rubric art/reviews/rubric.json <packet> <verdict.json>...
  uv run review.py status --rubric art/reviews/rubric.json <asset_id>
  uv run review.py freeze-canary --rubric art/reviews/rubric.json <asset_id> --sheets-dir <dir> --subject <subject> --why <text>
  uv run review.py gate --rubric art/reviews/rubric.json --catalog <catalog.json> [--res-root client]

`record --catalog <catalog.json>` stamps each round with the content hash of the asset's source files (every
`res://` path its catalog entry names). `gate` fails any catalog entry marked `"status": "ready"` whose latest
round is not a pass for exactly those files: an asset never reaches the user as ready on machine gates alone.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import shutil
import string
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

sys.dont_write_bytecode = True

DEFAULT_TEMPLATE = Path(__file__).resolve().parents[1] / "review-prompt.template.md"
SHEET_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp"}
SEVERITIES = ("blocking", "polish")


@dataclass(frozen=True)
class RubricLine:
    key: str
    label: str
    description: str
    min_score: int | None = None
    only_if_animated: bool = False


@dataclass(frozen=True)
class Rubric:
    game: str
    style: str
    sheets_description: str
    first_key: str
    first_question: str
    first_answers: tuple[str, ...]
    first_target: str
    lines: tuple[RubricLine, ...]
    reviewers: tuple[str, ...]
    substitutes: dict[str, tuple[str, ...]]
    advisors: tuple[str, ...]
    reviews_dir: str = "art/reviews"
    packets_dir: str = ".studio/reviews"
    prompt_template: str | None = None

    @property
    def line_keys(self) -> tuple[str, ...]:
        return tuple(line.key for line in self.lines)


class SheetProvider(Protocol):
    """Engine or directory provider supplying candidate sheets, fingerprints, and optional blind pairs."""

    def subject(self, asset_id: str) -> str | None: ...

    def render_sheets(
        self,
        asset_id: str,
        out_dir: Path,
        title: str,
        ref_from: str | None = None,
    ) -> dict[str, object]: ...

    def render_pair(
        self,
        asset_id: str,
        code: str,
        packet_dir: Path,
    ) -> dict[str, object] | None: ...


def load_rubric(path: Path) -> Rubric:
    """Load and validate a repo's `rubric.json`."""
    raw = json.loads(path.read_text())
    first = raw["first"]
    lines = tuple(
        RubricLine(
            key=entry["key"],
            label=entry.get("label", entry["key"]),
            description=entry.get("description", ""),
            min_score=entry.get("min"),
            only_if_animated=bool(entry.get("only_if_animated", False)),
        )
        for entry in raw["lines"]
    )
    if not lines:
        raise ValueError(f"{path}: rubric must declare at least one scored line")
    answers = tuple(first["answers"])
    if first["target"] not in answers:
        raise ValueError(f"{path}: first.target {first['target']!r} not in first.answers {answers!r}")
    substitutes = {k: tuple(v) for k, v in raw.get("substitutes", {}).items()}
    return Rubric(
        game=raw["game"],
        style=raw.get("style", ""),
        sheets_description=raw.get("sheets_description", ""),
        first_key=first.get("key", "first"),
        first_question=first.get("question", "From the game-size view alone, what does this render read as?"),
        first_answers=answers,
        first_target=first["target"],
        lines=lines,
        reviewers=tuple(raw["reviewers"]),
        substitutes=substitutes,
        advisors=tuple(raw.get("advisors", ())),
        reviews_dir=raw.get("reviews_dir", "art/reviews"),
        packets_dir=raw.get("packets_dir", ".studio/reviews"),
        prompt_template=raw.get("prompt_template"),
    )


def hash_sheet_dir(folder: Path) -> tuple[dict[str, str], str]:
    """Return `({filename: sha256}, combined_fingerprint)` for all image files in `folder`."""
    files = sorted(p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in SHEET_SUFFIXES)
    if not files:
        raise ValueError(f"no sheet images ({', '.join(sorted(SHEET_SUFFIXES))}) found in {folder}")
    hashes = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in files}
    combined = hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest()
    return hashes, combined


class DirectoryProvider:
    """Provider backed by pre-rendered sheet folders (plus frozen canary `sheets_dir` entries)."""

    def __init__(
        self,
        sources: dict[str, Path],
        *,
        root: Path,
        subject_map: dict[str, str | None] | None = None,
        animated_set: set[str] | None = None,
        canaries: dict[str, dict] | None = None,
    ) -> None:
        self.sources = dict(sources)
        self.root = root
        self.subject_map = dict(subject_map or {})
        self.animated_set = set(animated_set or ())
        self.canaries = dict(canaries or {})

    def subject(self, asset_id: str) -> str | None:
        if asset_id in self.subject_map:
            return self.subject_map[asset_id]
        entry = self.canaries.get(asset_id)
        if entry and entry.get("beside"):
            return str(entry["beside"][0])
        return None

    def render_sheets(
        self,
        asset_id: str,
        out_dir: Path,
        title: str,
        ref_from: str | None = None,
    ) -> dict[str, object]:
        src = self.sources.get(asset_id)
        if src is None and asset_id in self.canaries and self.canaries[asset_id].get("sheets_dir"):
            raw_dir = Path(self.canaries[asset_id]["sheets_dir"])
            src = raw_dir if raw_dir.is_absolute() else self.root / raw_dir
        if src is None or not src.is_dir():
            raise FileNotFoundError(f"no sheet directory for {asset_id!r} (checked {src})")
        out_dir.mkdir(parents=True, exist_ok=True)
        for old in out_dir.iterdir():
            if old.is_file() and old.suffix.lower() in SHEET_SUFFIXES:
                old.unlink()
        for f in sorted(src.iterdir()):
            if f.is_file() and f.suffix.lower() in SHEET_SUFFIXES:
                shutil.copy2(f, out_dir / f.name)
        sheets, combined_fp = hash_sheet_dir(out_dir)
        meta_path = src / "meta.json"
        meta = json.loads(meta_path.read_text()) if meta_path.is_file() else {}
        return {
            "fingerprint": str(meta.get("fingerprint", combined_fp)),
            "animated": bool(meta.get("animated", asset_id in self.animated_set)),
            "sheets": sheets,
        }

    def render_pair(self, asset_id: str, code: str, packet_dir: Path) -> dict[str, object] | None:
        return None


class CommandProvider:
    """Provider delegating sheet rendering to an external repo command (`--sheets-cmd`)."""

    def __init__(self, command_template: str, *, root: Path, subject_str: str | None = None) -> None:
        self.command_template = command_template
        self.root = root
        self.subject_str = subject_str

    def subject(self, asset_id: str) -> str | None:
        return self.subject_str

    def render_sheets(
        self,
        asset_id: str,
        out_dir: Path,
        title: str,
        ref_from: str | None = None,
    ) -> dict[str, object]:
        out_dir.mkdir(parents=True, exist_ok=True)
        cmd = self.command_template.format(
            asset=asset_id,
            out=str(out_dir),
            title=title,
            ref_from=ref_from or "",
        )
        proc = subprocess.run(cmd, shell=True, cwd=self.root, capture_output=True, text=True)
        if proc.returncode != 0:
            raise RuntimeError(f"sheets command failed ({proc.returncode}): {proc.stderr or proc.stdout}")
        sheets, combined_fp = hash_sheet_dir(out_dir)
        payload = {}
        for line in reversed(proc.stdout.splitlines()):
            line = line.strip()
            if line.startswith("{") and line.endswith("}"):
                payload = json.loads(line)
                break
        return {
            "fingerprint": str(payload.get("fingerprint", combined_fp)),
            "animated": bool(payload.get("animated", False)),
            "sheets": payload.get("sheets", sheets),
        }

    def render_pair(self, asset_id: str, code: str, packet_dir: Path) -> dict[str, object] | None:
        return None


def records_dir(rubric: Rubric, root: Path, asset_id: str) -> Path:
    return root / rubric.reviews_dir / asset_id


def existing_rounds(rubric: Rubric, root: Path, asset_id: str) -> list[int]:
    d = records_dir(rubric, root, asset_id)
    if not d.is_dir():
        return []
    out = []
    for p in d.glob("round-*.json"):
        suffix = p.stem.split("-", 1)[1]
        if suffix.isdigit():
            out.append(int(suffix))
    return sorted(out)


def load_canaries(rubric: Rubric, root: Path, canaries_path: Path | None = None) -> dict[str, dict]:
    path = canaries_path if canaries_path is not None else root / rubric.reviews_dir / "canaries.json"
    return json.loads(path.read_text()) if path.is_file() else {}


def format_settled_section(settled_text: str) -> str:
    """Wrap director's `settled.md` rulings for injection into `prompt.md`."""
    body = settled_text.strip()
    if not body:
        return ""
    return (
        "## Settled by the director\n\n"
        "The director has already decided these about the reference. They outrank the reference: "
        "never mark a candidate down, or ask for a change, against them.\n\n"
        f"{body}\n"
    )


def render_prompt(
    rubric: Rubric,
    *,
    settled_text: str = "",
    pair_text: str = "",
    root: Path | None = None,
) -> str:
    """Fill the repo's prompt template (or bundled `review-prompt.template.md`) from `rubric`."""
    if rubric.prompt_template and root is not None:
        tpl_path = Path(rubric.prompt_template)
        if not tpl_path.is_absolute():
            tpl_path = root / tpl_path
    else:
        tpl_path = DEFAULT_TEMPLATE

    text = tpl_path.read_text()
    settled_block = format_settled_section(settled_text)

    if "{GAME}" in text or "{LINES}" in text:
        answers_md = "\n".join(f'- `"{a}"`' for a in rubric.first_answers)
        lines_md = "\n".join(
            f"- `{line.key}` ({line.label}; "
            + (f"requires >= {line.min_score}" if line.min_score is not None else "non-blocking")
            + (", `null` if un-animated" if line.only_if_animated else "")
            + f"): {line.description}"
            for line in rubric.lines
        )
        text = (
            text.replace("{GAME}", rubric.game)
            .replace("{STYLE}", rubric.style)
            .replace("{SHEETS}", rubric.sheets_description)
            .replace("{SETTLED}", settled_block)
            .replace("{FIRST_QUESTION}", rubric.first_question)
            .replace("{FIRST_ANSWERS}", answers_md)
            .replace("{TARGET_ANSWER}", rubric.first_target)
            .replace("{LINES}", lines_md)
        )
        if rubric.first_key != "first":
            text = text.replace("`first`", f"`{rubric.first_key}`").replace('"first":', f'"{rubric.first_key}":')
    else:
        if settled_block:
            text = text.rstrip() + "\n\n" + settled_block

    if "{PAIR}" in text:
        text = text.replace("{PAIR}", pair_text or "There is no pair in this packet: answer `pair` with null.")
    elif pair_text:
        text = text.rstrip() + f"\n\n## Blind pair\n\n{pair_text}\n"
    return text


def _gen_code(rng: random.Random) -> str:
    return "".join(rng.choice(string.ascii_uppercase) for _ in range(2)) + rng.choice(string.digits)


def create_packet(
    rubric: Rubric,
    assets: list[str],
    *,
    root: Path,
    provider: SheetProvider,
    canary_mode: bool = False,
    canaries_path: Path | None = None,
    settled_path: Path | None = None,
    packets_dir: Path | None = None,
    seed: int | None = None,
) -> tuple[Path, Path]:
    """Assemble one blind review packet folder and its external `.key.json`; returns `(packet_dir, key_path)`."""
    if not assets:
        raise ValueError("at least one candidate asset is required")
    rng = random.Random(seed)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    packet_name = f"{assets[0] if len(assets) == 1 else 'batch'}-{stamp}"
    base_packets = packets_dir if packets_dir is not None else root / rubric.packets_dir
    packet_dir = base_packets / packet_name
    key_path = base_packets / f"{packet_name}.key.json"

    canaries_db = load_canaries(rubric, root, canaries_path)
    subject_ref = provider.subject(assets[0])
    matching_canaries = sorted(
        c
        for c, meta in canaries_db.items()
        if c not in assets and subject_ref is not None and subject_ref in meta.get("beside", [provider.subject(c)])
    )
    if canary_mode and not matching_canaries:
        raise SystemExit(
            f"no frozen canary shares {assets[0]}'s subject ({subject_ref!r}) in canaries.json: "
            "freeze a known-bad build of this subject first"
        )
    chosen_canaries = (
        matching_canaries
        if canary_mode
        else ([rng.choice(matching_canaries)] if matching_canaries and rng.random() < 1.0 / 3.0 else [])
    )

    subjects = list(assets) + chosen_canaries
    codes: list[str] = []
    while len(codes) < len(subjects):
        c = _gen_code(rng)
        if c not in codes:
            codes.append(c)

    order = list(range(len(subjects)))
    rng.shuffle(order)

    key: dict[str, object] = {
        "packet": packet_name,
        "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "candidates": {},
        "assets": {},
        "canaries": chosen_canaries,
    }

    for idx in order:
        asset_id, code = subjects[idx], codes[idx]
        is_subject = asset_id in assets
        rendered = provider.render_sheets(
            asset_id,
            packet_dir / "candidates" / code,
            title=f"Candidate {code}",
            ref_from=None if is_subject else assets[0],
        )
        fp = str(rendered["fingerprint"])
        if not is_subject and fp != canaries_db[asset_id]["fingerprint"]:
            raise SystemExit(
                f"the canary {asset_id} changed since it was frozen "
                f"(expected {canaries_db[asset_id]['fingerprint']}, got {fp}): restore or re-freeze it"
            )
        round_num = ((existing_rounds(rubric, root, asset_id)[-1] + 1) if existing_rounds(rubric, root, asset_id) else 1) if is_subject else None
        key["candidates"][code] = asset_id
        key["assets"][asset_id] = {
            "subject": is_subject,
            "round": round_num,
            "fingerprint": fp,
            "sheets": rendered["sheets"],
            "animated": bool(rendered["animated"]),
        }

    pair_text = ""
    if len(assets) == 1:
        subject_code = next(c for c, a in key["candidates"].items() if a == assets[0])
        pair_info = provider.render_pair(assets[0], subject_code, packet_dir)
        if pair_info:
            key["pair"] = {"new": pair_info["new"], "for": subject_code}
            pair_text = str(pair_info.get("prompt", ""))

    settled_text = ""
    if settled_path is not None and settled_path.is_file():
        settled_text = settled_path.read_text()
    elif subject_ref:
        auto_settled = root / subject_ref / "settled.md"
        if auto_settled.is_file():
            settled_text = auto_settled.read_text()

    packet_dir.mkdir(parents=True, exist_ok=True)
    (packet_dir / "prompt.md").write_text(
        render_prompt(rubric, settled_text=settled_text, pair_text=pair_text, root=root)
    )
    key_path.parent.mkdir(parents=True, exist_ok=True)
    key_path.write_text(json.dumps(key, indent=1) + "\n")
    return packet_dir, key_path


def verdict_passes(rubric: Rubric, verdict: dict, animated: bool) -> bool:
    """Return True iff `verdict` hits target first answer, all blocking line minimums, and has no blocking finding."""
    if verdict.get(rubric.first_key) != rubric.first_target:
        return False
    scores = verdict.get("scores", {})
    for line in rubric.lines:
        if line.min_score is None:
            continue
        if line.only_if_animated and not animated:
            continue
        score = scores.get(line.key)
        if not (isinstance(score, int) and not isinstance(score, bool) and score >= line.min_score):
            return False
    return not any(f.get("severity") == "blocking" for f in verdict.get("findings", []))


def check_verdict(rubric: Rubric, reviewer_name: str, data: dict, key: dict) -> list[str]:
    """Validate one reviewer's JSON response against `rubric` and the packet `key`."""
    problems: list[str] = []
    cands = data.get("candidates")
    if not isinstance(cands, dict) or set(cands) != set(key["candidates"]):
        return [f"{reviewer_name}: candidates {sorted(cands or [])} do not match packet {sorted(key['candidates'])}"]
    for code, verdict in cands.items():
        scores = verdict.get("scores", {})
        animated = bool(key["assets"][key["candidates"][code]].get("animated", False))
        for line in rubric.lines:
            val = scores.get(line.key)
            if line.only_if_animated and not animated:
                if val is not None:
                    problems.append(f"{reviewer_name}/{code}: {line.key} must be null for an un-animated asset")
            elif not (isinstance(val, int) and not isinstance(val, bool) and 0 <= val <= 3):
                problems.append(f"{reviewer_name}/{code}: {line.key} must be int 0..3, got {val!r}")
        if not (isinstance(verdict.get("betrays"), list) and len(verdict["betrays"]) == 3):
            problems.append(f"{reviewer_name}/{code}: betrays must name 3 items")
        if verdict.get(rubric.first_key) not in rubric.first_answers:
            problems.append(
                f"{reviewer_name}/{code}: {rubric.first_key} must be one of {', '.join(rubric.first_answers)}"
            )
        findings = verdict.get("findings")
        if not isinstance(findings, list):
            problems.append(f"{reviewer_name}/{code}: findings must be a list")
        elif any(not isinstance(f, dict) or f.get("severity") not in SEVERITIES for f in findings):
            problems.append(f"{reviewer_name}/{code}: every finding needs severity in {SEVERITIES}")
    if "pair" in key and data.get("pair") not in ("X", "Y"):
        problems.append(f"{reviewer_name}: pair must be 'X' or 'Y'")
    return problems


def _res_paths(node: object) -> list[str]:
    if isinstance(node, str):
        return [node] if node.startswith("res://") else []
    if isinstance(node, dict):
        return [p for v in node.values() for p in _res_paths(v)]
    if isinstance(node, list):
        return [p for v in node for p in _res_paths(v)]
    return []


def catalog_entry(catalog_path: Path, asset_id: str) -> dict | None:
    data = json.loads(catalog_path.read_text())
    assets = data.get("assets", data) if isinstance(data, dict) else data
    return next((a for a in assets if isinstance(a, dict) and a.get("id") == asset_id), None)


def source_hash(entry: dict, *, root: Path, res_root: str = "client") -> tuple[str, list[str]]:
    """Content hash over every `res://` file a catalog entry names (sorted, path-salted); missing files count."""
    h = hashlib.sha256()
    paths = sorted(set(_res_paths(entry)))
    for rp in paths:
        f = root / res_root / rp[len("res://") :]
        h.update(rp.encode())
        h.update(hashlib.sha256(f.read_bytes()).digest() if f.is_file() else b"<missing>")
    return h.hexdigest(), paths


def gate_catalog(rubric: Rubric, catalog_path: Path, *, root: Path, res_root: str = "client") -> list[str]:
    """Return one failure line per `ready` catalog asset lacking a passing round for its current sources."""
    data = json.loads(catalog_path.read_text())
    assets = data.get("assets", data) if isinstance(data, dict) else data
    failures: list[str] = []
    for entry in assets:
        if not isinstance(entry, dict) or entry.get("status", "study") != "ready":
            continue
        aid = str(entry.get("id"))
        rounds = existing_rounds(rubric, root, aid)
        if not rounds:
            failures.append(f"{aid}: marked ready but never reviewed")
            continue
        last = json.loads((records_dir(rubric, root, aid) / f"round-{rounds[-1]}.json").read_text())
        want, _ = source_hash(entry, root=root, res_root=res_root)
        if last.get("result") != "pass":
            failures.append(f"{aid}: marked ready but round {rounds[-1]} is {last.get('result')}")
        elif last.get("source_hash") != want:
            failures.append(f"{aid}: marked ready but its files changed since round {rounds[-1]} passed")
    return failures


def record_round(
    rubric: Rubric,
    packet_name: str,
    verdict_files: list[Path],
    *,
    root: Path,
    packets_dir: Path | None = None,
    catalog: Path | None = None,
    res_root: str = "client",
) -> list[dict[str, object]]:
    """Validate reviewer JSONs, void canary failures, and write `art/reviews/<asset>/round-N.json`."""
    base_packets = packets_dir if packets_dir is not None else root / rubric.packets_dir
    key_path = Path(packet_name)
    if key_path.is_dir():
        key_path = key_path.with_name(f"{key_path.name}.key.json")
    elif not key_path.is_file():
        key_path = base_packets / f"{packet_name}.key.json"
    if not key_path.is_file():
        raise SystemExit(f"no packet key {key_path}")

    key = json.loads(key_path.read_text())
    reviewers: list[tuple[str, dict]] = []
    problems: list[str] = []
    for f in verdict_files:
        data = json.loads(f.read_text())
        problems.extend(check_verdict(rubric, f.stem, data, key))
        reviewers.append((f.stem, data))
    if problems:
        raise SystemExit("verdicts do not fit the rubric:\n  " + "\n  ".join(problems))

    names = [n for n, _ in reviewers]
    seats = {n: n for n in names if n in rubric.reviewers}
    for sub in (n for n in names if n in rubric.substitutes):
        free = [seat for seat in rubric.substitutes[sub] if seat not in seats.values()]
        if free:
            seats[sub] = free[0]
    unseated = [n for n in names if n not in seats and n not in rubric.advisors]
    if sorted(seats.values()) != sorted(rubric.reviewers) or unseated:
        raise SystemExit(
            f"a round needs one verdict from each deciding reviewer: {', '.join(rubric.reviewers)} "
            f"(substitutes: {', '.join(rubric.substitutes) or 'none'}; "
            f"optional advisors: {', '.join(rubric.advisors) or 'none'})"
        )

    by_asset = {a: c for c, a in key["candidates"].items()}
    canaries = list(key.get("canaries", []))
    written: list[dict[str, object]] = []

    for asset_id, info in key["assets"].items():
        if not info["subject"]:
            continue
        out_reviewers = []
        blocking = []
        for rname, data in reviewers:
            verdicts = {key["candidates"][c]: v for c, v in data["candidates"].items()}
            canary_passed = any(
                verdict_passes(rubric, verdicts[c], bool(key["assets"][c].get("animated", False))) for c in canaries
            )
            own = verdict_passes(rubric, verdicts[asset_id], bool(info.get("animated", False)))
            pair_won = None if "pair" not in key else data["pair"] == key["pair"]["new"]
            advisory = rname not in seats
            entry: dict[str, object] = {
                "reviewer": rname,
                "seat": seats.get(rname),
                "advisory": advisory,
                "void": canary_passed,
                "passes": own,
                "pair_won": pair_won,
                "verdict": verdicts[asset_id],
            }
            if canaries:
                entry["canaries"] = {c: verdicts[c] for c in canaries}
            out_reviewers.append(entry)
            if not advisory and not canary_passed and (not own or pair_won is False):
                blocking.append(rname)

        valid_deciding = [r for r in out_reviewers if not r["void"] and not r["advisory"]]
        result = "block" if blocking else "pass" if len(valid_deciding) == len(rubric.reviewers) else "invalid"
        round_num = int(info["round"])
        record = {
            "asset": asset_id,
            "round": round_num,
            "at": key["at"],
            "packet": key["packet"],
            "code": by_asset[asset_id],
            "fingerprint": info["fingerprint"],
            "sheets": info["sheets"],
            "canaries": canaries,
            "judged_with": sorted(a for a in key["assets"] if a != asset_id),
            "reviewers": out_reviewers,
            "blocking": blocking,
            "result": result,
        }
        entry = catalog_entry(catalog, asset_id) if catalog is not None else None
        if entry is not None:
            record["source_hash"], record["sources"] = source_hash(entry, root=root, res_root=res_root)
        out_dir = records_dir(rubric, root, asset_id)
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / f"round-{round_num}.json").write_text(json.dumps(record, indent=1) + "\n")
        written.append(record)
        print(
            f"round {round_num} of {asset_id}: {result}"
            + (f" (blocked by {', '.join(blocking)})" if blocking else "")
            + "".join(f"\n  {r['reviewer']}: void (passed the canary)" for r in out_reviewers if r["void"])
        )
    return written


def freeze_canary(
    rubric: Rubric,
    asset_id: str,
    sheets_dir: Path,
    subject: str,
    why: str,
    *,
    root: Path,
    canaries_path: Path | None = None,
) -> dict[str, object]:
    """Record a known-bad asset's sheets folder and fingerprint in `art/reviews/canaries.json`."""
    path = canaries_path if canaries_path is not None else root / rubric.reviews_dir / "canaries.json"
    db = json.loads(path.read_text()) if path.is_file() else {}
    _, fp = hash_sheet_dir(sheets_dir)
    rel_sheets = str(sheets_dir.resolve().relative_to(root.resolve())) if sheets_dir.resolve().is_relative_to(root.resolve()) else str(sheets_dir)
    entry = {
        "fingerprint": fp,
        "kind": "bad",
        "why": why,
        "beside": [subject],
        "sheets_dir": rel_sheets,
    }
    db[asset_id] = entry
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(db, indent=1) + "\n")
    print(f"FROZEN canary {asset_id}: fingerprint={fp[:12]} subject={subject}")
    return entry


def print_status(rubric: Rubric, asset_id: str, *, root: Path) -> None:
    """Print every recorded round and approval state for `asset_id`."""
    d = records_dir(rubric, root, asset_id)
    for n in existing_rounds(rubric, root, asset_id):
        r = json.loads((d / f"round-{n}.json").read_text())
        print(f"round {n}: {r['result']}  blocked by {', '.join(r['blocking']) or 'nobody'}  fingerprint {r['fingerprint'][:12]}")
    approval = d / "approval.json"
    print(f"approved: {json.loads(approval.read_text())['fingerprint'][:12]}" if approval.exists() else "not approved")


def run_self_tests() -> None:
    with tempfile.TemporaryDirectory() as gtmp:
        groot = Path(gtmp)
        (groot / "client/m").mkdir(parents=True)
        (groot / "client/m/a.glb").write_bytes(b"one")
        cat = groot / "cat.json"
        entry = {"id": "hero", "status": "ready", "glb": "res://m/a.glb", "kit": [{"glb": "res://m/b.glb"}]}
        cat.write_text(json.dumps({"assets": [entry, {"id": "wip", "glb": "res://m/a.glb"}]}))
        grub = Rubric.__new__(Rubric)
        object.__setattr__(grub, "reviews_dir", "reviews")
        assert gate_catalog(grub, cat, root=groot) == ["hero: marked ready but never reviewed"]
        h, paths = source_hash(entry, root=groot)
        assert paths == ["res://m/a.glb", "res://m/b.glb"]
        (groot / "reviews/hero").mkdir(parents=True)
        (groot / "reviews/hero/round-1.json").write_text(json.dumps({"result": "pass", "source_hash": h}))
        assert gate_catalog(grub, cat, root=groot) == []
        (groot / "client/m/a.glb").write_bytes(b"two")
        assert gate_catalog(grub, cat, root=groot) == ["hero: marked ready but its files changed since round 1 passed"]
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        rubric_path = root / "art/reviews/rubric.json"
        rubric_path.parent.mkdir(parents=True)
        rubric_path.write_text(
            json.dumps(
                {
                    "game": "Test Game",
                    "style": "Stylized painted 3D.",
                    "sheets_description": "- `sheet-a.png`: compare board",
                    "first": {
                        "key": "first",
                        "question": "What style is this?",
                        "answers": ["stylized painted", "plastic"],
                        "target": "stylized painted",
                    },
                    "lines": [
                        {"key": "silhouette", "label": "Silhouette", "description": "Clear shape", "min": 3},
                        {"key": "surface", "label": "Surface", "description": "Good material", "min": 2},
                        {"key": "motion", "label": "Motion", "description": "Smooth action", "min": 2, "only_if_animated": True},
                    ],
                    "reviewers": ["fable-5.2", "astra-6.2"],
                    "substitutes": {"opus-5.5": ["fable-5.2"], "sol-6.2": ["astra-6.2"]},
                    "advisors": ["neon", "sol-6.2"],
                }
            )
        )
        rubric = load_rubric(rubric_path)
        hero_dir = root / "captures/hero"
        bad_dir = root / "captures/bad"
        hero_dir.mkdir(parents=True)
        bad_dir.mkdir(parents=True)
        (hero_dir / "sheet-a.png").write_bytes(b"fake-png-hero")
        (bad_dir / "sheet-a.png").write_bytes(b"fake-png-bad")
        settled = root / "art/plates/hero/settled.md"
        settled.parent.mkdir(parents=True)
        settled.write_text("- Keep helmet dark.\n")

        freeze_canary(rubric, "hero-bad", bad_dir, "art/plates/hero", "plastic test canary", root=root)
        canaries = load_canaries(rubric, root)
        provider = DirectoryProvider(
            {"hero": hero_dir},
            root=root,
            subject_map={"hero": "art/plates/hero"},
            canaries=canaries,
        )
        packet_dir, key_path = create_packet(rubric, ["hero"], root=root, provider=provider, canary_mode=True, seed=1)
        assert "Keep helmet dark." in (packet_dir / "prompt.md").read_text()
        key = json.loads(key_path.read_text())
        assert set(key["candidates"].values()) == {"hero", "hero-bad"}
        hero_code = next(c for c, a in key["candidates"].items() if a == "hero")
        bad_code = next(c for c, a in key["candidates"].items() if a == "hero-bad")

        good_verdict = {
            "first": "stylized painted",
            "scores": {"silhouette": 3, "surface": 2, "motion": None},
            "betrays": ["a", "b", "c"],
            "findings": [],
        }
        bad_verdict = {
            "first": "plastic",
            "scores": {"silhouette": 1, "surface": 1, "motion": None},
            "betrays": ["a", "b", "c"],
            "findings": [{"line": "silhouette", "sheet": "A", "view": "front", "what": "bad", "to_clear": "fix", "severity": "blocking"}],
        }
        fable_file = root / "fable-5.2.json"
        astra_file = root / "astra-6.2.json"
        neon_file = root / "neon.json"
        fable_file.write_text(json.dumps({"candidates": {hero_code: good_verdict, bad_code: bad_verdict}}))
        astra_file.write_text(json.dumps({"candidates": {hero_code: good_verdict, bad_code: good_verdict}}))
        neon_file.write_text(json.dumps({"candidates": {hero_code: good_verdict, bad_code: bad_verdict}}))

        written = record_round(rubric, key["packet"], [fable_file, astra_file, neon_file], root=root)
        assert len(written) == 1 and written[0]["result"] == "invalid"
        by_r = {r["reviewer"]: r for r in written[0]["reviewers"]}
        assert by_r["astra-6.2"]["void"] is True and by_r["fable-5.2"]["void"] is False and by_r["neon"]["advisory"] is True
        assert (root / "art/reviews/hero/round-1.json").is_file()

        sol_file = root / "sol-6.2.json"
        sol_file.write_text(json.dumps({"candidates": {hero_code: good_verdict, bad_code: bad_verdict}}))
        seated = record_round(rubric, key["packet"], [fable_file, sol_file, neon_file], root=root)
        by_r = {r["reviewer"]: r for r in seated[0]["reviewers"]}
        assert seated[0]["result"] == "pass" and by_r["sol-6.2"]["seat"] == "astra-6.2" and by_r["sol-6.2"]["advisory"] is False
        beside = record_round(rubric, key["packet"], [fable_file, astra_file, sol_file], root=root)
        assert {r["reviewer"]: r for r in beside[0]["reviewers"]}["sol-6.2"]["advisory"] is True
        opus_file = root / "opus-5.5.json"
        opus_file.write_text(sol_file.read_text())
        try:
            record_round(rubric, key["packet"], [fable_file, opus_file], root=root)
        except SystemExit:
            pass
        else:
            raise AssertionError("a same-family pair must not fill both deciding seats")
    print("review.py self-tests PASS")


def _parse_candidate(spec: str) -> tuple[str, Path]:
    name, sep, path = spec.partition("=")
    if not sep or not name or not path:
        raise ValueError(f"--candidate must be ASSET_ID=SHEETS_DIR, got {spec!r}")
    return name, Path(path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--test", action="store_true", help="Run self-tests")
    sub = parser.add_subparsers(dest="cmd")

    def add_common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--rubric", type=Path, required=True, help="Path to repo rubric.json")
        p.add_argument("--root", type=Path, default=Path("."), help="Repo root (default: cwd)")

    p_pkt = sub.add_parser("packet", help="Assemble a blind review packet")
    add_common(p_pkt)
    p_pkt.add_argument("--candidate", action="append", default=[], help="Candidate as ASSET_ID=SHEETS_DIR (repeatable)")
    p_pkt.add_argument("--asset", action="append", default=[], help="Asset ID when using --sheets-cmd (repeatable)")
    p_pkt.add_argument("--sheets-cmd", help="Command template using {asset}, {out}, {title}, {ref_from}")
    p_pkt.add_argument("--subject", help="Reference subject path (used for settled.md and canary matching)")
    p_pkt.add_argument("--settled", type=Path, help="Explicit settled.md path")
    p_pkt.add_argument("--animated", action="append", default=[], help="Asset ID that has animation sheets (repeatable)")
    p_pkt.add_argument("--canary", action="store_true", help="Include every frozen canary matching the subject")
    p_pkt.add_argument("--seed", type=int, help="Deterministic RNG seed for testing")

    p_rec = sub.add_parser("record", help="Validate reviewer JSONs and write round-N.json")
    add_common(p_rec)
    p_rec.add_argument("packet", help="Packet name or path to packet folder / .key.json")
    p_rec.add_argument("verdicts", nargs="+", type=Path, help="Reviewer JSON files named <reviewer>.json")
    p_rec.add_argument("--catalog", type=Path, help="Asset catalog JSON; stamps each round with its source-file hash")
    p_rec.add_argument("--res-root", default="client", help="Folder that res:// paths resolve under (default client)")

    p_gate = sub.add_parser("gate", help="Fail when a catalog asset marked ready lacks a passing round for its files")
    add_common(p_gate)
    p_gate.add_argument("--catalog", type=Path, required=True)
    p_gate.add_argument("--res-root", default="client")

    p_st = sub.add_parser("status", help="Show recorded rounds and approval state")
    add_common(p_st)
    p_st.add_argument("asset", help="Asset ID")

    p_frz = sub.add_parser("freeze-canary", help="Freeze a rejected build's sheets dir into canaries.json")
    add_common(p_frz)
    p_frz.add_argument("asset", help="Canary asset ID")
    p_frz.add_argument("--sheets-dir", type=Path, required=True)
    p_frz.add_argument("--subject", required=True)
    p_frz.add_argument("--why", required=True)

    args = parser.parse_args(argv)
    if args.test:
        run_self_tests()
        return 0
    if args.cmd == "packet":
        root = args.root.resolve()
        rubric = load_rubric(args.rubric)
        if args.sheets_cmd:
            if not args.asset:
                p_pkt.error("--sheets-cmd requires at least one --asset ID")
            provider: SheetProvider = CommandProvider(args.sheets_cmd, root=root, subject_str=args.subject)
            assets = args.asset
        else:
            if not args.candidate:
                p_pkt.error("provide either --candidate ASSET=DIR or --sheets-cmd with --asset ID")
            pairs = [_parse_candidate(c) for c in args.candidate]
            assets = [a for a, _ in pairs]
            canaries = load_canaries(rubric, root)
            provider = DirectoryProvider(
                {a: p for a, p in pairs},
                root=root,
                subject_map={a: args.subject for a in assets},
                animated_set=set(args.animated),
                canaries=canaries,
            )
        packet_dir, _ = create_packet(
            rubric,
            assets,
            root=root,
            provider=provider,
            canary_mode=args.canary,
            settled_path=args.settled,
            seed=args.seed,
        )
        print(packet_dir)
        return 0
    if args.cmd == "record":
        rubric = load_rubric(args.rubric)
        record_round(
            rubric, args.packet, args.verdicts, root=args.root.resolve(), catalog=args.catalog, res_root=args.res_root
        )
        return 0
    if args.cmd == "gate":
        rubric = load_rubric(args.rubric)
        fails = gate_catalog(rubric, args.catalog, root=args.root.resolve(), res_root=args.res_root)
        for f in fails:
            print(f"REVIEW_GATE FAIL {f}")
        print("REVIEW_GATE " + ("FAIL" if fails else "PASS"))
        return 1 if fails else 0
    if args.cmd == "status":
        rubric = load_rubric(args.rubric)
        print_status(rubric, args.asset, root=args.root.resolve())
        return 0
    if args.cmd == "freeze-canary":
        rubric = load_rubric(args.rubric)
        freeze_canary(rubric, args.asset, args.sheets_dir, args.subject, args.why, root=args.root.resolve())
        return 0

    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
