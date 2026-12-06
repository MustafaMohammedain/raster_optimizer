"""Tests for the Raster Optimizer RustGIS plugin: manifest, packager, COG, Compress, Inspect, Advisor, and protocol."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import rasterio
from affine import Affine
from rasterio.crs import CRS
from rasterio.enums import ColorInterp, MaskFlags

ROOT = Path(__file__).resolve().parent.parent.parent
PLUGIN_DIR = ROOT / "rustgis" / "raster_optimizer"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(PLUGIN_DIR) not in sys.path:
    sys.path.insert(0, str(PLUGIN_DIR))

from rustgis import build_plugin as packager  # noqa: E402
import main as plugin_main  # noqa: E402
import rio_engine  # noqa: E402
import rustgis_plugin as sdk  # noqa: E402


# --------------------------------------------------------------------------- raster fixtures

def _make_rgb(path: Path, size: int = 128, *, with_black_border: bool = False) -> Path:
    y, x = np.mgrid[0:size, 0:size]
    r = (60 + (x * 140) // max(1, size - 1)).astype(np.uint8)
    g = (50 + (y * 150) // max(1, size - 1)).astype(np.uint8)
    b = (80 + ((x + y) * 60) // max(1, 2 * (size - 1))).astype(np.uint8)
    arr = np.stack([r, g, b], axis=0)
    if with_black_border:
        arr[:, :12, :] = 0
    with rasterio.open(
        path, "w", driver="GTiff", width=size, height=size, count=3, dtype="uint8",
        crs=CRS.from_epsg(32610), transform=Affine(1.0, 0.0, 500000.0, 0.0, -1.0, 4200000.0),
    ) as dst:
        dst.write(arr)
    return path


def _make_rgba(path: Path, size: int = 128, *, fake_nir: bool = False) -> Path:
    rng = np.random.default_rng(7)
    arr = rng.integers(40, 200, size=(4, size, size), dtype=np.uint8)
    if not fake_nir:
        arr[3, :, :] = 255
        arr[3, :16, :16] = 0
    else:
        # Band 4 looks like continuous NIR data (not 0/255 transparency) even if GDAL tags it alpha
        arr[3, :, :] = rng.integers(60, 190, size=(size, size), dtype=np.uint8)
    with rasterio.open(
        path, "w", driver="GTiff", width=size, height=size, count=4, dtype="uint8",
        crs=CRS.from_epsg(32610), transform=Affine(1.0, 0.0, 500000.0, 0.0, -1.0, 4200000.0),
    ) as dst:
        dst.write(arr)
        dst.colorinterp = (ColorInterp.red, ColorInterp.green, ColorInterp.blue, ColorInterp.alpha)
    return path


def _make_dem(path: Path, size: int = 128) -> Path:
    y, x = np.mgrid[0:size, 0:size]
    arr = (100.0 + 0.5 * x + 0.25 * y).astype(np.float32)
    arr[0, 0] = -9999.0
    with rasterio.open(
        path, "w", driver="GTiff", width=size, height=size, count=1, dtype="float32", nodata=-9999.0,
        crs=CRS.from_epsg(32610), transform=Affine(10.0, 0.0, 500000.0, 0.0, -10.0, 4200000.0),
    ) as dst:
        dst.write(arr, 1)
    return path


class _MockTransport:
    def __init__(self, responses: dict[str, Any] | None = None) -> None:
        self.responses = responses or {}
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.sent: list[dict[str, Any]] = []

    def send(self, message: dict[str, Any]) -> None:
        self.sent.append(message)

    def call(self, op: str, params: dict[str, Any]) -> Any:
        self.calls.append((op, params))
        if op in self.responses:
            val = self.responses[op]
            if isinstance(val, Exception):
                raise val
            return val(params) if callable(val) else val
        return None


def _run_subprocess_protocol(
    script_path: Path,
    request_obj: dict[str, Any],
    host_replies: dict[str, dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    proc = subprocess.Popen(
        [sys.executable, str(script_path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        cwd=str(script_path.parent),
    )
    assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
    proc.stdin.write(json.dumps(request_obj) + "\n")
    proc.stdin.flush()

    events: list[dict[str, Any]] = []
    final: dict[str, Any] | None = None
    while True:
        line = proc.stdout.readline()
        if not line:
            break
        msg = json.loads(line)
        if "call" in msg:
            events.append(msg)
            op = msg["call"]["op"]
            reply = (host_replies or {}).get(op, {"ok": None})
            proc.stdin.write(json.dumps(reply) + "\n")
            proc.stdin.flush()
        elif "progress" in msg or "log" in msg:
            events.append(msg)
        else:
            final = msg
            break

    proc.stdin.close()
    stderr = proc.stderr.read()
    rc = proc.wait(timeout=60)
    assert rc == 0, f"Plugin process exited {rc}; stderr:\n{stderr}"
    assert final is not None, f"No final protocol message received; stderr:\n{stderr}"
    return events, final


# --------------------------------------------------------------------------- manifest & packaging

def test_manifest_passes_all_registry_rules():
    manifest = json.loads((PLUGIN_DIR / "plugin.json").read_text(encoding="utf-8"))
    entries = packager.collect_package_files(PLUGIN_DIR, ROOT / "rasteropt")
    problems = packager.validate_manifest(
        manifest,
        set(entries),
        tag=f"v{manifest['version']}",
        core_version=packager._read_core_version(ROOT / "rasteropt"),
        categories=packager.DEFAULT_CATEGORIES,
    )
    assert problems == []
    for tool in manifest["tools"]:
        for param in tool["params"]:
            if param["kind"] == "file":
                assert all(not ext.startswith(".") for ext in param["extensions"])


def test_build_package_reproducible_and_minimal(tmp_path):
    pkg1, entry1, sha1, size1, names1 = packager.build_package(dist_dir=tmp_path)
    pkg2, _, sha2, size2, _ = packager.build_package(dist_dir=tmp_path)

    assert sha1 == sha2
    assert size1 == size2
    assert hashlib.sha256(pkg1.read_bytes()).hexdigest() == sha1
    assert size1 < 256 * 1024

    assert "plugin.json" in names1
    assert "main.py" in names1
    assert "rio_engine.py" in names1
    assert "rustgis_plugin.py" in names1
    assert "requirements.txt" in names1
    assert "LICENSE" in names1
    assert "rasteropt/common.py" in names1
    assert "rasteropt/cog_base.py" in names1
    # Ensure osgeo/web/CLI files are NOT bundled
    assert not any(
        n in ("rasteropt/app.py", "rasteropt/cli.py", "rasteropt/engine.py", "rasteropt/worker.py", "rasteropt/cog.py")
        or n.endswith(".pyc")
        or "web/" in n
        for n in names1
    )

    entry = json.loads(entry1.read_text(encoding="utf-8"))
    assert entry["id"] == "raster-optimizer"
    assert entry["source"]["sha256"] == sha1
    assert set(entry["categories"]) <= packager.CATEGORIES


# --------------------------------------------------------------------------- engine core tests

def test_optimize_cog_autoroute_rgb_dem_and_nir_safety(tmp_path):
    rgb = _make_rgb(tmp_path / "ortho.tif")
    dem = _make_dem(tmp_path / "dem.tif")
    nir = _make_rgba(tmp_path / "rgbnir.tif", fake_nir=True)
    rgba = _make_rgba(tmp_path / "rgba.tif", fake_nir=False)

    # 8-bit RGB -> AUTO selects JPEG
    r_rgb = rio_engine.optimize_one_cog(str(rgb), str(tmp_path / "ortho_COG.tif"), codec="AUTO", blocksize=256)
    assert r_rgb["codec"] == "JPEG"
    assert rio_engine.inspect_raster(r_rgb["output"])["is_cog"] is True

    # Float32 DEM -> AUTO selects ZSTD + floating-point predictor 3
    r_dem = rio_engine.optimize_one_cog(str(dem), str(tmp_path / "dem_COG.tif"), codec="AUTO", blocksize=256)
    assert r_dem["codec"] == "ZSTD"
    with rasterio.open(r_dem["output"]) as ds:
        assert ds.tags(ns="IMAGE_STRUCTURE").get("PREDICTOR") == "3"
        assert ds.nodata == -9999.0

    # 4-band RGB+NIR (even if tagged alpha) -> detected as data, AUTO keeps lossless ZSTD with 4 bands
    r_nir = rio_engine.optimize_one_cog(str(nir), str(tmp_path / "rgbnir_COG.tif"), codec="AUTO", blocksize=256)
    assert r_nir["codec"] == "ZSTD"
    with rasterio.open(r_nir["output"]) as ds:
        assert ds.count == 4

    # Real 4-band RGBA -> AUTO selects JPEG + per-dataset internal transparency mask (3 bands)
    r_rgba = rio_engine.optimize_one_cog(str(rgba), str(tmp_path / "rgba_COG.tif"), codec="AUTO", blocksize=256)
    assert r_rgba["codec"] == "JPEG"
    with rasterio.open(r_rgba["output"]) as ds:
        assert ds.count == 3
        assert MaskFlags.per_dataset in ds.mask_flag_enums[0]


def test_optimize_cog_mask_black_borders(tmp_path):
    src = _make_rgb(tmp_path / "bordered.tif", with_black_border=True)
    res = rio_engine.optimize_one_cog(
        str(src), str(tmp_path / "bordered_COG.tif"), codec="JPEG", mask_black=True, blocksize=256
    )
    with rasterio.open(res["output"]) as ds:
        assert ds.count == 3
        assert MaskFlags.per_dataset in ds.mask_flag_enums[0]
        msk = ds.read_masks(1)
        assert msk[0, 0] == 0
        assert msk[-1, -1] == 255


def test_compress_geotiff_size_guard_and_nir_webp_refusal(tmp_path):
    dem = _make_dem(tmp_path / "dem.tif")
    res = rio_engine.compress_one_geotiff(
        str(dem), str(tmp_path / "dem_zstd.tif"), codec="ZSTD", zstd_level=9, predictor="auto", blocksize=256
    )
    assert res["status"] == "OK"
    assert res["final_bytes"] < res["original_bytes"]

    # Compressing an already tightly ZSTD-compressed file with LZW + keep_smaller should keep original
    res2 = rio_engine.compress_one_geotiff(
        res["output"], str(tmp_path / "dem_lzw.tif"), codec="LZW", keep_smaller=True, blocksize=256
    )
    assert res2["status"] == "SKIPPED_LARGER"
    assert not (tmp_path / "dem_lzw.tif").exists()

    # WebP must refuse a 4-band NIR raster
    nir = _make_rgba(tmp_path / "nir.tif", fake_nir=True)
    with pytest.raises(rio_engine.OptimizerError, match="not an alpha band"):
        rio_engine.compress_one_geotiff(str(nir), str(tmp_path / "nir_webp.tif"), codec="WEBP")


def test_inspect_and_codec_advisor(tmp_path):
    rgb = _make_rgb(tmp_path / "scene.tif", size=128)
    info = rio_engine.inspect_raster(str(rgb))
    assert info["is_cog"] is False
    assert info["recommended_codec"] == "JPEG"
    assert info["health"]

    adv = rio_engine.run_codec_advisor(str(rgb), sample_size=256, spread=False)
    ok_ids = {r["id"] for r in adv["results"] if r["ok"]}
    assert {"deflate6", "zstd3", "lzw", "jpeg85", "webp75"} <= ok_ids
    jpeg_row = next(r for r in adv["results"] if r["id"] == "jpeg85")
    assert jpeg_row["psnr"] is not None and jpeg_row["psnr"] > 20.0


# --------------------------------------------------------------------------- tools & commands tests

def test_tool_optimize_folder_skips_own_outputs(tmp_path, monkeypatch):
    in_dir = tmp_path / "batch"
    in_dir.mkdir()
    _make_rgb(in_dir / "tile1.tif", size=64)
    _make_dem(in_dir / "tile2.tif", size=64)
    monkeypatch.setattr(plugin_main, "_STATE_FILE", tmp_path / "state.json")
    monkeypatch.setattr(sdk.host, "transport", _MockTransport())

    out1 = plugin_main.handle(sdk.Request({
        "kind": "tool",
        "id": "optimize-folder",
        "params": {"input_dir": str(in_dir), "codec": "AUTO", "blocksize": "256"},
    })).to_dict()
    assert any("2 optimized" in m for m in out1["messages"])
    assert (in_dir / "tile1_COG.tif").is_file()
    assert (in_dir / "tile2_COG.tif").is_file()

    # Running a second time on the same folder must skip tile1_COG.tif / tile2_COG.tif (no _COG_COG)
    out2 = plugin_main.handle(sdk.Request({
        "kind": "tool",
        "id": "optimize-folder",
        "params": {"input_dir": str(in_dir), "codec": "AUTO", "blocksize": "256", "if_exists": "skip"},
    })).to_dict()
    assert any("Skipped 2 earlier '_COG'" in m for m in out2["messages"])
    assert not (in_dir / "tile1_COG_COG.tif").exists()


def test_commands_smoke_parity_when_no_raster_loaded(tmp_path, monkeypatch):
    monkeypatch.setattr(plugin_main, "_STATE_FILE", tmp_path / "missing.json")
    monkeypatch.setattr(sdk.host, "transport", _MockTransport({"raster.info": sdk.PluginError("no raster")}))

    for cid in ("optimize-active-cog", "compress-active", "inspect-active-raster", "advise-active-raster", "load-last-output"):
        ans = plugin_main.handle(sdk.Request({"kind": "command", "id": cid, "params": {}}))
        assert ans["ok"] is False
        assert ans.get("report")


def test_cmd_optimize_active_temp_autoload_and_export_fallback(tmp_path, monkeypatch):
    temp_out = tmp_path / "temp_out"
    monkeypatch.setattr(plugin_main, "_STATE_FILE", tmp_path / "state.json")
    monkeypatch.setattr(plugin_main, "_TEMP_OUT_DIR", temp_out)
    staged_paths: list[Path] = []

    def _fake_export(params: dict[str, Any]) -> dict[str, Any]:
        p = Path(params["path"])
        staged_paths.append(p)
        _make_dem(p, size=64)
        return {"path": str(p)}

    transport = _MockTransport({
        "raster.info": {"name": "in_mem_dem", "source": None, "width": 64, "height": 64, "bands": [{}]},
        "info.project": {"layers": [{"id": "1", "name": "in_mem_dem", "type": "Raster", "source": None}]},
        "share.exportRaster": _fake_export,
        "layer.addData": {"layer": "in_mem_dem_COG"},
    })
    monkeypatch.setattr(sdk.host, "transport", transport)

    ans = plugin_main.handle(sdk.Request({
        "kind": "command",
        "id": "optimize-active-cog",
        "params": {"layer": "in_mem_dem", "codec": "AUTO", "blocksize": "256"},
    }))
    assert ans["ok"] is True
    assert ans["staged"] is True
    assert ans["temporary"] is True
    assert ans["added_to_map"] is True
    assert Path(ans["output"]).is_file()
    assert len(staged_paths) == 1 and not staged_paths[0].exists()
    assert any(op == "layer.addData" for op, _ in transport.calls)


def test_unpacked_rgplugin_runs_standalone_over_json_lines(tmp_path):
    dist_dir = tmp_path / "dist"
    unpack_dir = tmp_path / "unpacked"
    data_dir = tmp_path / "data"
    data_dir.mkdir()

    pkg_path, _, _, _, _ = packager.build_package(dist_dir=dist_dir)
    with zipfile.ZipFile(pkg_path) as zf:
        zf.extractall(unpack_dir)

    src = _make_dem(data_dir / "site_dem.tif", size=64)
    events, final = _run_subprocess_protocol(
        unpack_dir / "main.py",
        {
            "kind": "tool",
            "id": "optimize-cog",
            "params": {"input": str(src), "codec": "AUTO", "blocksize": "256"},
        },
    )
    assert "ok" in final, f"Expected ok response, got: {final}"
    assert any("progress" in e for e in events)
    cog_out = data_dir / "site_dem_COG.tif"
    assert cog_out.is_file()

    # Also test advise-active-raster command over real JSON-lines stdin/stdout
    cmd_events, cmd_final = _run_subprocess_protocol(
        unpack_dir / "main.py",
        {"kind": "command", "id": "advise-active-raster", "params": {"layer": "site_dem", "sample_size": 256}},
        host_replies={
            "raster.info": {"ok": {"name": "site_dem", "source": str(src)}},
            "host.notify": {"ok": None},
        },
    )
    assert cmd_final["ok"]["ok"] is True
    assert "| Codec |" in cmd_final["ok"]["report"]
    assert any(e["call"]["op"] == "raster.info" for e in cmd_events)
