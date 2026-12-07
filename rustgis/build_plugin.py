#!/usr/bin/env python3
"""Build and validate dist/raster-optimizer-<version>.rgplugin for the RustGIS plugin registry.

Usage:
    python rustgis/build_plugin.py                    # validate and build .rgplugin + registry JSON
    python rustgis/build_plugin.py --tag v1.0.0       # verify git release tag matches plugin.json
    python rustgis/build_plugin.py --registry-check   # also run opengeos/rustgis-plugins build.py online
    python rustgis/build_plugin.py --install-dir DIR  # unpack into a local RustGIS plugins folder
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import io
import json
import os
import re
import shutil
import sys
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PLUGIN_SRC = ROOT / "rustgis" / "raster_optimizer"
CORE_SRC = ROOT / "rasteropt"
DIST_DIR = ROOT / "dist"

# Only bundle the shared pure-Python rules (zero osgeo.gdal / web UI / CLI dead code).
CORE_MODULES = ("__init__.py", "common.py", "cog_base.py")
DEFAULT_CATEGORIES = ["Raster", "Imagery", "Utilities"]

BUILD_PY_URL = "https://raw.githubusercontent.com/opengeos/rustgis-plugins/main/scripts/build.py"
ZIP_TIME = (2024, 1, 1, 0, 0, 0)
SKIP_RE = re.compile(r"(^|/)(__pycache__|\.pytest_cache|\.ruff_cache|\.venv|\.DS_Store)(/|$)|\.py[co]$")
DISALLOWED_BINARY_EXT = (".dll", ".so", ".dylib", ".exe", ".pyd", ".pyc", ".pyo")

# Validation rules mirrored from opengeos/rustgis-plugins scripts/build.py
ID_RE = re.compile(r"^[a-z][a-z0-9-]{0,63}$")
VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
EXTENSION_RE = re.compile(r"^[A-Za-z0-9]{1,16}$")
PYTHON_VERSION_RE = re.compile(r"^3\.\d{1,3}(\.\d{1,3})?$", re.ASCII)
PERMISSIONS = {"edit", "files", "network"}
PARAM_KINDS = {
    "layer", "vectorLayer", "polygonLayer", "pointLayer", "field", "numericField",
    "number", "text", "choice", "bool", "file",
}
FORM_KINDS = PARAM_KINDS | {"rasterLayer", "table"} - {"file"}
CATEGORIES = {
    "Analysis", "Basemaps", "Cartography", "Data", "Editing", "Example", "Hydrology",
    "Imagery", "Raster", "Sampling", "Terrain", "Utilities", "Vector", "Visualization",
}
RUN_PLATFORMS = {"windows", "macos", "linux", "default"}
PYTHONS = {"python", "python3", "python.exe"}
RESERVED_TABS = {
    "project", "map", "insert", "analysis", "view", "edit", "imagery", "share", "plugins",
    "help", "feature layer", "labeling", "data", "raster layer", "raster data", "layout",
}
MAX_PACKAGE = 64 * 1024 * 1024
MAX_ENTRIES = 4096
MAX_UNPACKED = 1024 * 1024 * 1024
MAX_MANIFEST = 512 * 1024
MAX_RUN_ARGS = 64
MAX_TEXT = 2000


def collect_package_files(
    plugin_dir: Path = PLUGIN_SRC,
    core_dir: Path = CORE_SRC,
    license_path: Path | None = None,
) -> dict[str, Path]:
    """Return a sorted mapping of archive entry path -> source Path."""
    entries: dict[str, Path] = {}
    for src in sorted(plugin_dir.rglob("*")):
        if not src.is_file():
            continue
        rel = src.relative_to(plugin_dir).as_posix()
        if SKIP_RE.search(rel):
            continue
        entries[rel] = src

    for mod in CORE_MODULES:
        src = core_dir / mod
        if not src.is_file():
            raise FileNotFoundError(f"Missing core module required for package: {src}")
        entries[f"rasteropt/{mod}"] = src

    lic = license_path if license_path is not None else ROOT / "LICENSE"
    if "LICENSE" not in entries:
        if not lic.is_file():
            raise FileNotFoundError(f"Missing LICENSE file: {lic}")
        entries["LICENSE"] = lic

    return dict(sorted(entries.items()))


def _read_core_version(core_dir: Path = CORE_SRC) -> str | None:
    init_file = core_dir / "__init__.py"
    if not init_file.is_file():
        return None
    m = re.search(r'__version__\s*=\s*["\']([^"\']+)["\']', init_file.read_text(encoding="utf-8"))
    return m.group(1) if m else None


def validate_manifest(
    manifest: dict,
    files: set[str],
    *,
    tag: str | None = None,
    core_version: str | None = None,
    categories: list[str] | None = None,
) -> list[str]:
    """Validate plugin.json and package contents against RustGIS registry rules."""
    problems: list[str] = []

    pid = manifest.get("id", "")
    name = manifest.get("name", "")
    version = manifest.get("version", "")
    if not isinstance(pid, str) or not ID_RE.match(pid):
        problems.append(f"invalid id '{pid}' (must match {ID_RE.pattern})")
    if not isinstance(name, str) or not name.strip():
        problems.append("name must be a non-empty string")
    if not isinstance(version, str) or not VERSION_RE.match(version):
        problems.append(f"version '{version}' must look like 1.0.0")
    if core_version and version != core_version:
        problems.append(f"plugin.json version '{version}' does not match rasteropt/__init__.py '{core_version}'")
    if tag and tag.removeprefix("v") != version:
        problems.append(f"tag '{tag}' does not match plugin.json version '{version}' (expected v{version})")

    if manifest.get("abi", 1) != 1:
        problems.append(f"abi must be 1, got {manifest.get('abi')!r}")

    homepage = manifest.get("homepage", "")
    if homepage and (not isinstance(homepage, str) or not homepage.startswith("https://")):
        problems.append(f"homepage must start with 'https://', got {homepage!r}")

    perms = manifest.get("permissions", [])
    if not isinstance(perms, list) or not all(isinstance(p, str) and p in PERMISSIONS for p in perms):
        problems.append(f"permissions must be a subset of {sorted(PERMISSIONS)}")
    perm_set = set(perms) if isinstance(perms, list) else set()

    if manifest.get("runtime", "wasm") != "process":
        problems.append(f"expected runtime 'process', got {manifest.get('runtime')!r}")
    if "entry" in manifest:
        problems.append("process plugins must not set 'entry'")

    run = manifest.get("run")
    if isinstance(run, dict):
        if not run or not set(run) <= RUN_PLATFORMS:
            problems.append(f"run dict keys must be a subset of {sorted(RUN_PLATFORMS)}")
        argvs = list(run.values())
    else:
        argvs = [run]

    uses_python = False
    for argv in argvs:
        if (
            not isinstance(argv, list)
            or not argv
            or len(argv) > MAX_RUN_ARGS
            or not all(isinstance(a, str) and a and len(a) <= MAX_TEXT and "\0" not in a for a in argv)
        ):
            problems.append('run must be a non-empty argv list like ["python", "main.py"]')
            continue
        prog = argv[0]
        if os.path.isabs(prog) or ":" in prog:
            problems.append(f"run executable must not be an absolute/drive path: {prog!r}")
        if prog in PYTHONS:
            uses_python = True
            if len(argv) >= 2 and (argv[1].endswith(".py") or "/" in argv[1]):
                if argv[1] not in files:
                    problems.append(f"run script '{argv[1]}' is missing from package")

    py_cfg = manifest.get("python")
    if py_cfg is not None:
        if not isinstance(py_cfg, dict):
            problems.append("python must be an object")
        else:
            py_ver = str(py_cfg.get("version", "3.12"))
            if not PYTHON_VERSION_RE.match(py_ver):
                problems.append(f"invalid python.version '{py_ver}'")
            req_file = py_cfg.get("requirements")
            if req_file and req_file not in files:
                problems.append(f"python.requirements '{req_file}' is missing from package")
            if not uses_python:
                problems.append("python declared in manifest, but run does not invoke python")

    commands = manifest.get("commands") or []
    tools = manifest.get("tools") or []
    if not commands and not tools:
        problems.append("manifest must declare at least one command or tool")

    cmd_ids: set[str] = set()
    for c in commands:
        cid = c.get("id", "")
        if not isinstance(cid, str) or not ID_RE.match(cid):
            problems.append(f"invalid command id '{cid}'")
        elif cid in cmd_ids:
            problems.append(f"duplicate command id '{cid}'")
        else:
            cmd_ids.add(cid)
        if not c.get("label"):
            problems.append(f"command '{cid}' missing label")
        for f in c.get("form") or []:
            fkind = f.get("kind")
            if fkind not in FORM_KINDS:
                problems.append(f"command '{cid}' form param '{f.get('name')}' has invalid kind '{fkind}'")

    tool_ids: set[str] = set()
    for t in tools:
        tid = t.get("id", "")
        if not isinstance(tid, str) or not ID_RE.match(tid):
            problems.append(f"invalid tool id '{tid}'")
        elif tid in tool_ids:
            problems.append(f"duplicate tool id '{tid}'")
        else:
            tool_ids.add(tid)
        if not t.get("name"):
            problems.append(f"tool '{tid}' missing name")
        for p in t.get("params") or []:
            pkind = p.get("kind")
            pname = p.get("name", "")
            if pkind not in PARAM_KINDS:
                problems.append(f"tool '{tid}' param '{pname}' has invalid kind '{pkind}'")
            if pkind == "file":
                if "files" not in perm_set:
                    problems.append(f"tool '{tid}' param '{pname}' uses kind 'file' without 'files' permission")
                if p.get("mode") == "path":
                    min_ver = manifest.get("minRustgisVersion")
                    parsed_min: tuple[int, ...] | None = None
                    if isinstance(min_ver, str) and VERSION_RE.match(min_ver.strip()):
                        parsed_min = tuple(int(part) for part in min_ver.strip().split("."))
                    if parsed_min is None or parsed_min < (0, 7, 0):
                        problems.append(
                            f"tool '{tid}' param '{pname}' uses mode 'path' which requires minRustgisVersion >= 0.7.0 "
                            f"(got {min_ver!r})"
                        )
                exts = p.get("extensions", [])
                if not isinstance(exts, list) or len(exts) > 16:
                    problems.append(f"tool '{tid}' param '{pname}' extensions must be a list of <= 16 items")
                else:
                    for ext in exts:
                        if not isinstance(ext, str) or not EXTENSION_RE.match(ext):
                            problems.append(
                                f"tool '{tid}' param '{pname}' invalid extension '{ext}' "
                                "(must be 1-16 alphanumerics with no leading dot)"
                            )
            if pkind == "choice":
                choices = p.get("choices")
                if not isinstance(choices, list) or not (1 <= len(choices) <= 64):
                    problems.append(f"tool '{tid}' param '{pname}' choices must have 1-64 items")

    tab = manifest.get("tab")
    if tab is not None:
        tlabel = tab.get("label", "")
        if not isinstance(tlabel, str) or not (1 <= len(tlabel) <= 32) or "\n" in tlabel:
            problems.append(f"tab.label must be 1-32 chars with no newline, got {tlabel!r}")
        elif tlabel.lower() in RESERVED_TABS:
            problems.append(f"tab.label '{tlabel}' conflicts with a reserved RustGIS tab name")
        groups = tab.get("groups") or []
        if not (1 <= len(groups) <= 8):
            problems.append("tab.groups must contain 1-8 groups")
        for g in groups:
            if not g.get("label"):
                problems.append("tab group missing label")
            items = g.get("items") or []
            if not (1 <= len(items) <= 16):
                problems.append(f"tab group '{g.get('label')}' must contain 1-16 items")
            for item in items:
                refs = item.get("items") or [] if isinstance(item, dict) else [item]
                for ref in refs:
                    if isinstance(ref, str) and ref.startswith("tool:"):
                        if ref[5:] not in tool_ids:
                            problems.append(f"tab references unknown tool '{ref}'")
                    elif ref == "panel":
                        if not isinstance(manifest.get("panel"), dict):
                            problems.append("tab references 'panel', but no panel is declared")
                    elif ref not in cmd_ids:
                        problems.append(f"tab references unknown command '{ref}'")

    if "LICENSE" not in files:
        problems.append("LICENSE file is missing from package")

    if categories is not None:
        if not (1 <= len(categories) <= 4) or not set(categories) <= CATEGORIES:
            problems.append(f"categories must be 1-4 items from {sorted(CATEGORIES)}")

    return problems


def run_online_registry_checks(manifest: dict) -> list[str]:
    """Optionally download and run opengeos/rustgis-plugins scripts/build.py checks."""
    cache = DIST_DIR / ".registry-build.py"
    with urllib.request.urlopen(BUILD_PY_URL, timeout=30) as resp:
        DIST_DIR.mkdir(exist_ok=True)
        cache.write_bytes(resp.read())
    spec = importlib.util.spec_from_file_location("registry_build", cache)
    if spec is None or spec.loader is None:
        raise RuntimeError("Could not load downloaded scripts/build.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    where = f"{manifest.get('id', '')} {manifest.get('version', '')}"
    module.problems.clear()
    module.check_manifest(manifest, where)
    for fn_name in ("check_tab", "check_panel"):
        if hasattr(module, fn_name):
            getattr(module, fn_name)(manifest, where)
    found = list(module.problems)
    module.problems.clear()
    return found


def build_package(
    plugin_dir: Path = PLUGIN_SRC,
    core_dir: Path = CORE_SRC,
    dist_dir: Path = DIST_DIR,
    *,
    tag: str | None = None,
    url: str | None = None,
    categories: list[str] | None = None,
    registry_check: bool = False,
) -> tuple[Path, Path, str, int, list[str]]:
    """Validate and build dist/<id>-<version>.rgplugin and dist/<id>.json."""
    manifest_path = plugin_dir / "plugin.json"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Missing plugin.json in {plugin_dir}")
    manifest_bytes = manifest_path.read_bytes()
    if len(manifest_bytes) > MAX_MANIFEST:
        raise ValueError(f"plugin.json exceeds {MAX_MANIFEST} bytes")
    manifest = json.loads(manifest_bytes.decode("utf-8"))

    entries = collect_package_files(plugin_dir, core_dir)
    for rel, src in entries.items():
        if src.name.lower().endswith(DISALLOWED_BINARY_EXT):
            raise ValueError(f"Disallowed binary file in package: {rel}")

    cats = list(categories) if categories is not None else list(DEFAULT_CATEGORIES)
    problems = validate_manifest(
        manifest,
        set(entries),
        tag=tag,
        core_version=_read_core_version(core_dir),
        categories=cats,
    )
    if registry_check:
        problems.extend(run_online_registry_checks(manifest))

    if len(entries) > MAX_ENTRIES:
        problems.append(f"package has {len(entries)} entries (limit {MAX_ENTRIES})")
    unpacked_bytes = sum(src.stat().st_size for src in entries.values())
    if unpacked_bytes > MAX_UNPACKED:
        problems.append(f"unpacked size {unpacked_bytes:,} exceeds 1 GiB limit")

    if problems:
        raise ValueError("Validation failed:\n  - " + "\n  - ".join(problems))

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for rel, src in entries.items():
            info = zipfile.ZipInfo(rel, ZIP_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, src.read_bytes())

    data = buf.getvalue()
    if len(data) > MAX_PACKAGE:
        raise ValueError(f"Package size {len(data):,} exceeds 64 MiB limit")

    pid = manifest["id"]
    version = manifest["version"]
    pkg_name = f"{pid}-{version}.rgplugin"
    dist_dir.mkdir(parents=True, exist_ok=True)
    pkg_path = dist_dir / pkg_name
    pkg_path.write_bytes(data)

    sha = hashlib.sha256(data).hexdigest()
    repo = os.environ.get("GITHUB_REPOSITORY")
    homepage = manifest.get("homepage", "")
    if not repo and re.match(r"^https://github\.com/[^/]+/[^/]+$", homepage):
        repo = homepage.removeprefix("https://github.com/")
    pkg_url = url or (
        f"https://github.com/{repo}/releases/download/v{version}/{pkg_name}"
        if repo
        else f"https://github.com/<your-username>/raster_optimizer/releases/download/v{version}/{pkg_name}"
    )

    registry_entry = {
        "id": pid,
        "source": {
            "url": pkg_url,
            "sha256": sha,
        },
        "categories": cats,
    }
    entry_path = dist_dir / f"{pid}.json"
    entry_path.write_text(json.dumps(registry_entry, indent=2) + "\n", encoding="utf-8")

    return pkg_path, entry_path, sha, len(data), sorted(entries)


def unpack_to_dir(pkg_path: Path, install_dir: Path, plugin_id: str) -> Path:
    dst = install_dir / plugin_id
    if dst.exists():
        shutil.rmtree(dst)
    dst.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(pkg_path) as zf:
        zf.extractall(dst)
    return dst


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Build and validate the Raster Optimizer RustGIS .rgplugin archive.")
    ap.add_argument("--tag", help="Git release tag (e.g. v1.0.0) that must match plugin.json version.")
    ap.add_argument("--url", help="Override package download URL written into dist/<id>.json.")
    ap.add_argument(
        "--registry-check",
        action="store_true",
        help="Also fetch and run opengeos/rustgis-plugins scripts/build.py checks (requires internet).",
    )
    ap.add_argument(
        "--install-dir",
        help="Unpack the built plugin into <DIR>/raster-optimizer for local RustGIS testing.",
    )
    args = ap.parse_args(argv)

    try:
        pkg_path, entry_path, sha, size, names = build_package(
            tag=args.tag,
            url=args.url,
            registry_check=args.registry_check,
        )
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    print(f"Built {pkg_path} ({size:,} bytes, {len(names)} files)")
    print(f"SHA-256: {sha}")
    print(f"Files:   {', '.join(names)}")
    print(f"Entry:   {entry_path}")

    if args.install_dir:
        manifest = json.loads((PLUGIN_SRC / "plugin.json").read_text(encoding="utf-8"))
        dst = unpack_to_dir(pkg_path, Path(args.install_dir).expanduser(), manifest["id"])
        print(f"Unpacked to {dst}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
