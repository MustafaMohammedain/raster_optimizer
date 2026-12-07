"""Download open-source production test rasters from URLs in sample_rasters.json.

    python tools/fetch_test_samples.py --list
    python tools/fetch_test_samples.py
    python tools/fetch_test_samples.py --only drone_ortho,usgs_dem

Uses only the Python standard library so test rasters stay out of Git and can be
fetched reproducibly with SHA-256 verification into a gitignored folder.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

USER_AGENT = "raster-optimizer-sample-fetcher/1.0"
CHUNK_SIZE = 1024 * 1024  # 1 MiB
MANIFEST_PATH = Path(__file__).resolve().parent / "sample_rasters.json"


def load_manifest(path: Path = MANIFEST_PATH) -> dict:
    """Load and validate the sample raster URL manifest."""
    with path.open("r", encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict) or not isinstance(data.get("samples"), list):
        raise ValueError(f"Invalid manifest format in {path}")
    return data


def compute_sha256(path: Path) -> tuple[int, str]:
    """Return (byte_size, lowercase_hex_sha256) for an existing file."""
    digest = hashlib.sha256()
    total = 0
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(CHUNK_SIZE)
            if not chunk:
                break
            digest.update(chunk)
            total += len(chunk)
    return total, digest.hexdigest()


def parse_only_ids(raw_values: list[str] | None, valid_ids: set[str]) -> list[str]:
    """Expand comma-separated --only values and validate sample IDs."""
    if not raw_values:
        return []
    chosen: list[str] = []
    seen: set[str] = set()
    for item in raw_values:
        for part in item.split(","):
            sample_id = part.strip()
            if not sample_id:
                continue
            if sample_id not in valid_ids:
                valid_list = ", ".join(sorted(valid_ids))
                raise ValueError(f"Unknown sample ID '{sample_id}'. Valid IDs: {valid_list}")
            if sample_id not in seen:
                chosen.append(sample_id)
                seen.add(sample_id)
    return chosen


def print_catalog(samples: list[dict], out_dir: Path) -> None:
    """Print an aligned table of all cataloged open-source sample rasters."""
    id_w = max(len("ID"), *(len(s["id"]) for s in samples))
    tier_w = max(len("TIER"), *(len(s.get("tier", "standard")) for s in samples))
    file_w = max(len("FILENAME"), *(len(s["filename"]) for s in samples))
    lic_w = max(len("LICENSE"), *(len(s["license"]) for s in samples))
    cat_w = max(len("CATEGORY"), *(len(s["category"]) for s in samples))

    print(f"Target folder: {out_dir}")
    print(
        f"{'ID':<{id_w}}  {'TIER':<{tier_w}}  {'FILENAME':<{file_w}}  {'SIZE':>7}  "
        f"{'LICENSE':<{lic_w}}  {'CATEGORY':<{cat_w}}  URL"
    )
    print(f"{'-' * id_w}  {'-' * tier_w}  {'-' * file_w}  {'-' * 7}  {'-' * lic_w}  {'-' * cat_w}  {'-' * 30}")
    for s in samples:
        size_mb = (s.get("size_bytes") or 0) / (1000 * 1000) or float(s.get("approx_mb", 0))
        tier = s.get("tier", "standard")
        print(
            f"{s['id']:<{id_w}}  {tier:<{tier_w}}  {s['filename']:<{file_w}}  {size_mb:5.1f}MB  "
            f"{s['license']:<{lic_w}}  {s['category']:<{cat_w}}  {s['url']}"
        )


def download_sample(url: str, dest: Path, expected_sha256: str, verify: bool) -> tuple[int, str]:
    """Stream url to a .part temp file, verify SHA-256 if requested, and rename atomically."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(f"{dest.name}.part")
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    digest = hashlib.sha256()
    total = 0

    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            content_length = resp.headers.get("Content-Length")
            expected_len = int(content_length) if content_length and content_length.isdigit() else None
            with part.open("wb") as out_fh:
                while True:
                    chunk = resp.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    out_fh.write(chunk)
                    digest.update(chunk)
                    total += len(chunk)
        if expected_len is not None and total != expected_len:
            raise IOError(f"Incomplete download: got {total} bytes, expected {expected_len}")
        actual_sha = digest.hexdigest()
        if verify and expected_sha256 and actual_sha.lower() != expected_sha256.lower():
            raise ValueError(
                f"SHA-256 mismatch for {dest.name}: expected {expected_sha256}, got {actual_sha}"
            )
        os.replace(part, dest)
        return total, actual_sha
    except Exception:
        if part.exists():
            try:
                part.unlink()
            except OSError:
                pass
        raise


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Fetch open-source production sample GeoTIFFs defined in tools/sample_rasters.json."
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Destination folder (default: <repo_root>/test_samples).",
    )
    parser.add_argument(
        "--tier",
        choices=("all", "standard", "ultra"),
        default="all",
        help="Filter by sample tier: standard, ultra, or all (default: all).",
    )
    parser.add_argument(
        "--only",
        action="append",
        help="Sample ID(s) to download (comma-separated or repeatable).",
    )
    parser.add_argument(
        "--list",
        action="store_true",
        help="List all cataloged samples and exit.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Re-download files even if they already exist.",
    )
    parser.add_argument(
        "--no-verify",
        action="store_true",
        help="Skip SHA-256 checksum verification.",
    )
    parser.add_argument(
        "--print-hashes",
        action="store_true",
        help="Print exact size_bytes and sha256 for each sample.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    manifest = load_manifest()
    samples = manifest["samples"]
    repo_root = Path(__file__).resolve().parent.parent
    out_dir = (args.out or (repo_root / manifest.get("default_output_dir", "test_samples"))).resolve()

    if args.list:
        listed = [s for s in samples if args.tier == "all" or s.get("tier", "standard") == args.tier]
        print_catalog(listed, out_dir)
        return 0

    valid_ids = {s["id"] for s in samples}
    try:
        selected_ids = parse_only_ids(args.only, valid_ids)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    if selected_ids:
        selected = [s for s in samples if s["id"] in selected_ids]
    else:
        selected = [s for s in samples if args.tier == "all" or s.get("tier", "standard") == args.tier]
    verify = not args.no_verify

    downloaded = 0
    skipped = 0
    failed = 0
    total_bytes = 0

    for idx, sample in enumerate(selected, start=1):
        sid = sample["id"]
        dest = out_dir / sample["filename"]
        expected_sha = (sample.get("sha256") or "").strip()

        if dest.exists() and not args.force:
            size_bytes, actual_sha = compute_sha256(dest)
            if verify and expected_sha and actual_sha.lower() != expected_sha.lower():
                print(
                    f"[{idx}/{len(selected)}] {sid}: checksum mismatch on existing {dest.name}; re-downloading..."
                )
            else:
                skipped += 1
                total_bytes += size_bytes
                status = "verified" if (verify and expected_sha) else "exists"
                print(
                    f"[{idx}/{len(selected)}] {sid}: skipped ({status}, {size_bytes / 1e6:.2f} MB) -> {dest.name}"
                )
                if args.print_hashes:
                    print(f"    size_bytes={size_bytes} sha256={actual_sha}")
                continue

        print(f"[{idx}/{len(selected)}] {sid}: downloading ~{sample.get('approx_mb', 0):.1f} MB from {sample['url']}")
        try:
            size_bytes, actual_sha = download_sample(sample["url"], dest, expected_sha, verify=verify)
        except (urllib.error.URLError, OSError, ValueError) as exc:
            failed += 1
            print(f"[{idx}/{len(selected)}] {sid}: FAILED ({exc})", file=sys.stderr)
            continue

        downloaded += 1
        total_bytes += size_bytes
        print(f"[{idx}/{len(selected)}] {sid}: saved {size_bytes / 1e6:.2f} MB -> {dest}")
        if args.print_hashes:
            print(f"    size_bytes={size_bytes} sha256={actual_sha}")

    print(
        f"\nSummary: downloaded={downloaded}, skipped={skipped}, failed={failed}, "
        f"total={total_bytes / 1e6:.2f} MB in {out_dir}"
    )
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
