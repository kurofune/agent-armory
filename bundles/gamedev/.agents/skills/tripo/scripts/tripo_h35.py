#!/usr/bin/env python3
# tool-scope: stage=3 route=tripo
"""Raw Tripo v3 HTTP client for H3.5 (v3.5-20261108) multiview & single-image generation.

tripo-cli's client-side whitelist rejects v3.5-20261108; the international v3 API
(https://openapi.tripo3d.ai/v3) accepts it directly on /v3/generation/multiview-to-model
and /v3/generation/image-to-model.

Usage:
  python3 scripts/art/tripo_h35.py --test
  python3 scripts/art/tripo_h35.py multiview --front f.png --left l.png --back b.png --right r.png -o out_dir --dry-run
  TRIPO3D_API_KEY=... python3 scripts/art/tripo_h35.py image --input part.png -o out_dir
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

API_BASE = "https://openapi.tripo3d.ai"
DEFAULT_MODEL = "v3.5-20261108"
DEFAULT_TEXTURE_VERSION = "v3.5-20260815"


def api_key() -> str:
    key = os.environ.get("TRIPO3D_API_KEY") or os.environ.get("TRIPO_API_KEY") or ""
    if not key:
        raise RuntimeError("Set TRIPO3D_API_KEY (or TRIPO_API_KEY) before calling the live Tripo API")
    return key


def _http_json(method: str, path: str, body: bytes | None = None, content_type: str | None = None) -> dict:
    headers = {"Authorization": f"Bearer {api_key()}"}
    if content_type:
        headers["Content-Type"] = content_type
    req = urllib.request.Request(f"{API_BASE}{path}", data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Tripo HTTP {exc.code} on {path}: {detail}") from exc


def upload_file(path: Path) -> str:
    boundary = f"----bp{uuid.uuid4().hex}"
    mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    file_bytes = path.read_bytes()
    parts = [
        f"--{boundary}\r\n".encode("utf-8"),
        f'Content-Disposition: form-data; name="file"; filename="{path.name}"\r\n'.encode("utf-8"),
        f"Content-Type: {mime}\r\n\r\n".encode("utf-8"),
        file_bytes,
        f"\r\n--{boundary}--\r\n".encode("utf-8"),
    ]
    res = _http_json("POST", "/v3/files", body=b"".join(parts), content_type=f"multipart/form-data; boundary={boundary}")
    data = res.get("data", res)
    token = data.get("file_token") or data.get("image_token")
    if not token:
        raise RuntimeError(f"Unexpected upload response for {path}: {res}")
    return str(token)


def build_multiview_payload(
    views: dict[str, str],
    model: str = DEFAULT_MODEL,
    texture_version: str = DEFAULT_TEXTURE_VERSION,
    texture_quality: str = "detailed",
    geometry_quality: str = "standard",
    delight: bool = True,
    pbr: bool = True,
) -> dict:
    if "front" not in views or len(views) < 2:
        raise ValueError("multiview requires 'front' and at least one additional view (left/back/right)")
    ordered = [k for k in ("front", "left", "back", "right") if k in views]
    return {
        "model": model,
        "texture": True,
        "pbr": pbr,
        "delight": delight,
        "texture_version": texture_version,
        "texture_quality": texture_quality,
        "geometry_quality": geometry_quality,
        "inputs": [{k: views[k]} for k in ordered],
    }


def build_image_payload(
    image_token: str,
    model: str = DEFAULT_MODEL,
    texture_version: str = DEFAULT_TEXTURE_VERSION,
    texture_quality: str = "detailed",
    geometry_quality: str = "standard",
    delight: bool = True,
    pbr: bool = True,
) -> dict:
    return {
        "model": model,
        "texture": True,
        "pbr": pbr,
        "delight": delight,
        "texture_version": texture_version,
        "texture_quality": texture_quality,
        "geometry_quality": geometry_quality,
        "input": image_token,
    }


def poll_task(task_id: str, timeout_s: int = 900, interval_s: float = 5.0) -> dict:
    deadline = time.monotonic() + timeout_s
    while True:
        res = _http_json("GET", f"/v3/tasks/{task_id}")
        data = res.get("data", res)
        status = data.get("status")
        progress = data.get("progress", 0)
        print(f"task {task_id}: status={status} progress={progress}%", flush=True)
        if status == "success":
            return res
        if status in ("failed", "cancelled", "banned", "expired"):
            raise RuntimeError(f"Tripo task {task_id} ended with status={status}: {res}")
        if time.monotonic() > deadline:
            raise TimeoutError(f"Tripo task {task_id} timed out after {timeout_s}s")
        time.sleep(interval_s)


def download_url(url: str, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    with urllib.request.urlopen(url, timeout=180) as resp:
        dst.write_bytes(resp.read())


def run_self_tests() -> None:
    mv = build_multiview_payload({"front": "file_f", "back": "file_b", "left": "file_l"})
    assert mv["model"] == DEFAULT_MODEL
    assert mv["texture_version"] == DEFAULT_TEXTURE_VERSION
    assert mv["delight"] is True and mv["pbr"] is True
    assert mv["inputs"] == [{"front": "file_f"}, {"left": "file_l"}, {"back": "file_b"}]

    im = build_image_payload("file_single", geometry_quality="detailed")
    assert im["input"] == "file_single" and im["geometry_quality"] == "detailed"

    try:
        build_multiview_payload({"left": "file_l", "back": "file_b"})
    except ValueError:
        pass
    else:
        raise AssertionError("multiview without front must fail")
    print("tripo_h35.py self-tests PASS")


def main() -> int:
    parser = argparse.ArgumentParser(description="Submit Tripo H3.5 (v3.5-20261108) generation tasks.")
    parser.add_argument("--test", action="store_true", help="Run offline unit tests (0 credits)")
    sub = parser.add_subparsers(dest="cmd")

    def add_common(p: argparse.ArgumentParser) -> None:
        p.add_argument("-o", "--out-dir", type=Path, required=True)
        p.add_argument("--model", default=DEFAULT_MODEL)
        p.add_argument("--texture-version", default=DEFAULT_TEXTURE_VERSION)
        p.add_argument("--texture-quality", default="detailed", choices=["fast", "standard", "detailed", "extreme"])
        p.add_argument("--geometry-quality", default="standard", choices=["standard", "detailed"])
        p.add_argument("--no-delight", action="store_true")
        p.add_argument("--no-pbr", action="store_true")
        p.add_argument("--dry-run", action="store_true", help="Validate files and print payload without uploading or spending credits")

    p_mv = sub.add_parser("multiview")
    p_mv.add_argument("--front", type=Path, required=True)
    p_mv.add_argument("--left", type=Path)
    p_mv.add_argument("--back", type=Path)
    p_mv.add_argument("--right", type=Path)
    add_common(p_mv)

    p_im = sub.add_parser("image")
    p_im.add_argument("--input", type=Path, required=True)
    add_common(p_im)

    args = parser.parse_args()
    if args.test:
        run_self_tests()
        return 0
    if not args.cmd:
        parser.print_help()
        return 2

    if args.cmd == "multiview":
        raw_views = {k: getattr(args, k) for k in ("front", "left", "back", "right") if getattr(args, k) is not None}
        for k, p in raw_views.items():
            if not p.is_file():
                raise FileNotFoundError(f"Missing {k} view: {p}")
        tokens = {k: f"<upload:{p}>" if args.dry_run else upload_file(p) for k, p in raw_views.items()}
        endpoint = "/v3/generation/multiview-to-model"
        payload = build_multiview_payload(
            tokens,
            model=args.model,
            texture_version=args.texture_version,
            texture_quality=args.texture_quality,
            geometry_quality=args.geometry_quality,
            delight=not args.no_delight,
            pbr=not args.no_pbr,
        )
    else:
        if not args.input.is_file():
            raise FileNotFoundError(f"Missing input image: {args.input}")
        token = f"<upload:{args.input}>" if args.dry_run else upload_file(args.input)
        endpoint = "/v3/generation/image-to-model"
        payload = build_image_payload(
            token,
            model=args.model,
            texture_version=args.texture_version,
            texture_quality=args.texture_quality,
            geometry_quality=args.geometry_quality,
            delight=not args.no_delight,
            pbr=not args.no_pbr,
        )

    if args.dry_run:
        print(json.dumps({"dry_run": True, "endpoint": f"{API_BASE}{endpoint}", "payload": payload}, indent=2))
        return 0

    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "request.json").write_text(json.dumps(payload, indent=2) + "\n")
    submit = _http_json("POST", endpoint, body=json.dumps(payload).encode("utf-8"), content_type="application/json")
    (args.out_dir / "submit.json").write_text(json.dumps(submit, indent=2) + "\n")
    task_id = submit.get("data", submit).get("task_id")
    if not task_id:
        raise RuntimeError(f"No task_id in submit response: {submit}")

    task = poll_task(str(task_id))
    (args.out_dir / "task.json").write_text(json.dumps(task, indent=2) + "\n")
    out = task.get("data", task).get("output", {})
    model_url = out.get("pbr_model") or out.get("model_url") or out.get("model")
    if model_url:
        download_url(model_url, args.out_dir / "model.glb")
    preview_url = out.get("rendered_image_url") or out.get("rendered_image")
    if preview_url:
        download_url(preview_url, args.out_dir / "preview.webp")
    print(f"DONE task_id={task_id} out={args.out_dir} credits={task.get('data', {}).get('credits_consumed')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
