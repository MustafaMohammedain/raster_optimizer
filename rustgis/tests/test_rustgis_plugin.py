"""Tests for the Raster Optimizer RustGIS plugin: manifest, packager, COG, Compress, Inspect, Advisor, and protocol."""

from __future__ import annotations

import hashlib
import json
import os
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
    report = cmd_final["ok"]["report"]
    assert "Codec" in report and "Est. Size" in report and "Fidelity" in report
    assert not any(tok in report for tok in ("###", "**", "`", "|---|"))
    assert any(e["call"]["op"] == "raster.info" for e in cmd_events)


# --------------------------------------------------------------------------- CodeRabbit PR #125 regressions

def test_manifest_min_rustgis_version_for_path_mode():
    manifest = json.loads((PLUGIN_DIR / "plugin.json").read_text(encoding="utf-8"))
    assert manifest["minRustgisVersion"] == "0.7.0"
    entries = set(packager.collect_package_files(PLUGIN_DIR, ROOT / "rasteropt"))
    assert packager.validate_manifest(manifest, entries) == []

    bad = dict(manifest)
    bad["minRustgisVersion"] = "0.6.0"
    problems = packager.validate_manifest(bad, entries)
    assert any("0.7.0" in p for p in problems)


def test_compress_non_alpha_preserves_internal_and_sidecar_dataset_masks(tmp_path):
    arr = np.full((3, 64, 64), 120, dtype=np.uint8)
    mask = np.full((64, 64), 255, dtype=np.uint8)
    mask[:20, :30] = 0

    internal_src = tmp_path / "masked_internal.tif"
    with rasterio.Env(GDAL_TIFF_INTERNAL_MASK="YES"):
        with rasterio.open(
            internal_src, "w", driver="GTiff", width=64, height=64, count=3, dtype="uint8",
            crs=CRS.from_epsg(32610), transform=Affine(1.0, 0.0, 500000.0, 0.0, -1.0, 4200000.0),
        ) as dst:
            dst.write(arr)
            dst.write_mask(mask)

    sidecar_src = tmp_path / "masked_sidecar.tif"
    with rasterio.Env(GDAL_TIFF_INTERNAL_MASK="NO"):
        with rasterio.open(
            sidecar_src, "w", driver="GTiff", width=64, height=64, count=3, dtype="uint8",
            crs=CRS.from_epsg(32610), transform=Affine(1.0, 0.0, 500000.0, 0.0, -1.0, 4200000.0),
        ) as dst:
            dst.write(arr)
            dst.write_mask(mask)
    assert (tmp_path / "masked_sidecar.tif.msk").is_file()

    out_dir = tmp_path / "out"
    for label, src_p, codec in (
        ("internal_zstd", internal_src, "ZSTD"),
        ("internal_deflate", internal_src, "DEFLATE"),
        ("sidecar_zstd", sidecar_src, "ZSTD"),
        ("sidecar_deflate", sidecar_src, "DEFLATE"),
    ):
        out_p = out_dir / f"{label}.tif"
        res = rio_engine.compress_one_geotiff(str(src_p), str(out_p), codec=codec, blocksize=256)
        assert res["status"] == "OK"
        with rasterio.open(out_p) as ds:
            assert MaskFlags.per_dataset in ds.mask_flag_enums[0]
            np.testing.assert_array_equal(ds.dataset_mask(), mask)
    assert list(out_dir.glob("*.msk*")) == []


def test_optimize_cog_pixel_size_preserves_full_extent(tmp_path):
    src = tmp_path / "extent_src.tif"
    with rasterio.open(
        src, "w", driver="GTiff", width=100, height=100, count=3, dtype="uint8",
        crs=CRS.from_epsg(32610), transform=Affine(10.0, 0.0, 500000.0, 0.0, -10.0, 4200000.0),
    ) as dst:
        dst.write(np.full((3, 100, 100), 140, dtype=np.uint8))

    out_p = tmp_path / "extent_COG.tif"
    res = rio_engine.optimize_one_cog(str(src), str(out_p), codec="DEFLATE", pixel_size=300.0, blocksize=256)
    assert res["status"] == "OK"
    with rasterio.open(src) as sds, rasterio.open(out_p) as ods:
        assert (ods.width, ods.height) == (4, 4)
        assert ods.bounds.left <= sds.bounds.left + 1e-6
        assert ods.bounds.bottom <= sds.bounds.bottom + 1e-6
        assert ods.bounds.right >= sds.bounds.right - 1e-6
        assert ods.bounds.top >= sds.bounds.top - 1e-6


def test_optimize_cog_pixel_size_preserves_dataset_mask(tmp_path):
    src = tmp_path / "masked_resample.tif"
    arr = np.full((3, 100, 100), 120, dtype=np.uint8)
    arr[:, :50, :] = 0
    mask = np.full((100, 100), 255, dtype=np.uint8)
    mask[:50, :] = 0
    with rasterio.Env(GDAL_TIFF_INTERNAL_MASK="YES"):
        with rasterio.open(
            src, "w", driver="GTiff", width=100, height=100, count=3, dtype="uint8",
            crs=CRS.from_epsg(32610), transform=Affine(10.0, 0.0, 500000.0, 0.0, -10.0, 4200000.0),
        ) as dst:
            dst.write(arr)
            dst.write_mask(mask)

    out_p = tmp_path / "masked_resample_COG.tif"
    res = rio_engine.optimize_one_cog(str(src), str(out_p), codec="DEFLATE", pixel_size=250.0, blocksize=256)
    assert res["status"] == "OK"
    with rasterio.open(out_p) as ods:
        assert (ods.width, ods.height) == (4, 4)
        assert MaskFlags.per_dataset in ods.mask_flag_enums[0]
        got_mask = ods.dataset_mask()
        assert np.all(got_mask[:2, :] == 0)
        assert np.all(got_mask[2:, :] == 255)
        assert np.all(ods.read(1)[2:, :] == 120)


def test_symlink_and_hardlink_source_protection(tmp_path, monkeypatch):
    target = _make_rgb(tmp_path / "image_compressed.tif", size=64)
    target_bytes = target.read_bytes()

    # 1) Hardlink identity protection when permitted by OS/sandbox
    hardlink = tmp_path / "image_hardlink.tif"
    try:
        os.link(target, hardlink)
        has_hardlink = True
    except OSError:
        has_hardlink = False

    if has_hardlink:
        _, _, direct_err = rio_engine.plan_output_paths(
            [str(hardlink)], None, suffix="", if_exists="overwrite", same_folder=True
        )
        assert 0 in direct_err
        with pytest.raises(rio_engine.OptimizerError, match="overwrite the source file"):
            rio_engine.compress_one_geotiff(str(hardlink), str(target), codec="DEFLATE", blocksize=256)

    # Deterministic samefile identity protection check
    samefile_src = _make_rgb(tmp_path / "samefile_image.tif", size=64)
    samefile_out = _make_rgb(tmp_path / "samefile_image_compressed.tif", size=64)
    orig_samefile = os.path.samefile

    def _fake_samefile(p1: str, p2: str) -> bool:
        pair = {
            os.path.normcase(os.path.abspath(str(p1))),
            os.path.normcase(os.path.abspath(str(p2))),
        }
        expected_pair = {
            os.path.normcase(os.path.abspath(str(samefile_src))),
            os.path.normcase(os.path.abspath(str(samefile_out))),
        }
        if pair == expected_pair:
            return True
        return orig_samefile(p1, p2)

    monkeypatch.setattr(os.path, "samefile", _fake_samefile)
    _, _, sf_err = rio_engine.plan_output_paths(
        [str(samefile_src)], None, suffix="_compressed", if_exists="overwrite", same_folder=True
    )
    assert 0 in sf_err
    with pytest.raises(rio_engine.OptimizerError, match="overwrite the source file"):
        rio_engine.compress_one_geotiff(str(samefile_src), str(samefile_out), codec="DEFLATE", blocksize=256)

    # 2) Real symlink if OS permits, plus deterministic realpath monkeypatch simulating image.tif -> image_compressed.tif
    sym = tmp_path / "image.tif"
    try:
        os.symlink(target, sym)
        has_real_symlink = True
    except OSError:
        has_real_symlink = False

    if has_real_symlink:
        _, _, sym_err_ow = rio_engine.plan_output_paths(
            [str(sym)], None, suffix="_compressed", if_exists="overwrite", same_folder=True
        )
        assert 0 in sym_err_ow
        _, _, sym_err_skip = rio_engine.plan_output_paths(
            [str(sym)], None, suffix="_compressed", if_exists="skip", same_folder=True
        )
        assert 0 in sym_err_skip
        outs_rn, _, sym_err_rn = rio_engine.plan_output_paths(
            [str(sym)], None, suffix="_compressed", if_exists="rename", same_folder=True
        )
        assert not sym_err_rn
        assert Path(outs_rn[0]).name == "image_compressed_2.tif"
        with pytest.raises(rio_engine.OptimizerError, match="overwrite the source file"):
            rio_engine.compress_one_geotiff(str(sym), str(target), codec="DEFLATE", blocksize=256)

    # Simulated symlink via os.path.realpath (always runs regardless of Windows privileges)
    mock_link = tmp_path / "sim_image.tif"
    mock_out_target = _make_rgb(tmp_path / "sim_image_compressed.tif", size=64)
    orig_realpath = os.path.realpath

    def _fake_realpath(p: str) -> str:
        if os.path.normcase(os.path.abspath(p)) == os.path.normcase(os.path.abspath(str(mock_link))):
            return str(mock_out_target)
        return orig_realpath(p)

    monkeypatch.setattr(os.path, "realpath", _fake_realpath)
    _, _, sim_err = rio_engine.plan_output_paths(
        [str(mock_link)], None, suffix="_compressed", if_exists="overwrite", same_folder=True
    )
    assert 0 in sim_err
    outs_sim_rn, _, sim_err_rn = rio_engine.plan_output_paths(
        [str(mock_link)], None, suffix="_compressed", if_exists="rename", same_folder=True
    )
    assert not sim_err_rn
    assert Path(outs_sim_rn[0]).name == "sim_image_compressed_2.tif"
    with pytest.raises(rio_engine.OptimizerError, match="overwrite the source file"):
        rio_engine.compress_one_geotiff(str(mock_link), str(mock_out_target), codec="DEFLATE", blocksize=256)
    assert target.read_bytes() == target_bytes


def test_ambiguous_fourth_band_auto_and_explicit_modes(tmp_path, monkeypatch):
    # 1) 1024x1024 raster tagged alpha whose 512x512 center is strictly {0, 255},
    #    while outer border pixels have intermediate NIR values (60..190).
    rng = np.random.default_rng(11)
    arr = rng.integers(50, 200, size=(4, 1024, 1024), dtype=np.uint8)
    arr[3, :, :] = rng.integers(60, 190, size=(1024, 1024), dtype=np.uint8)
    arr[3, 256:768, 256:768] = 255
    arr[3, 256:320, 256:320] = 0

    nir_center_bin = tmp_path / "nir_center_binary.tif"
    with rasterio.open(
        nir_center_bin, "w", driver="GTiff", width=1024, height=1024, count=4, dtype="uint8",
        crs=CRS.from_epsg(32610), transform=Affine(1.0, 0.0, 500000.0, 0.0, -1.0, 4200000.0),
    ) as dst:
        dst.write(arr)
        dst.colorinterp = (ColorInterp.red, ColorInterp.green, ColorInterp.blue, ColorInterp.alpha)

    res_auto = rio_engine.optimize_one_cog(
        str(nir_center_bin), str(tmp_path / "nir_auto_COG.tif"), codec="AUTO", blocksize=256
    )
    assert res_auto["codec"] == "ZSTD"
    with rasterio.open(res_auto["output"]) as ds:
        assert ds.count == 4
        np.testing.assert_array_equal(ds.read(4), arr[3])

    # 2) Explicit fourth_band="data" keeps a binary-tagged RGBA lossless with 4 bands
    rgba = _make_rgba(tmp_path / "rgba_bin.tif", size=64, fake_nir=False)
    res_data = rio_engine.optimize_one_cog(
        str(rgba), str(tmp_path / "rgba_data_COG.tif"), codec="AUTO", fourth_band="data", blocksize=256
    )
    assert res_data["codec"] == "ZSTD"
    with rasterio.open(res_data["output"]) as ds:
        assert ds.count == 4

    # 3) Explicit fourth_band="alpha" converts an untagged 4-band Byte raster to JPEG + internal mask
    untagged = tmp_path / "untagged_rgba.tif"
    u_arr = rng.integers(40, 200, size=(4, 64, 64), dtype=np.uint8)
    u_arr[3, :, :] = 255
    u_arr[3, :16, :16] = 0
    with rasterio.Env(GDAL_PAM_ENABLED="NO"):
        with rasterio.open(
            untagged, "w", driver="GTiff", width=64, height=64, count=4, dtype="uint8",
            crs=CRS.from_epsg(32610), transform=Affine(1.0, 0.0, 500000.0, 0.0, -1.0, 4200000.0),
            ALPHA="NO",
        ) as dst:
            dst.write(u_arr)

    res_alpha = rio_engine.optimize_one_cog(
        str(untagged), str(tmp_path / "untagged_alpha_COG.tif"), codec="AUTO", fourth_band="alpha", blocksize=256
    )
    assert res_alpha["codec"] == "JPEG"
    with rasterio.open(res_alpha["output"]) as ds:
        assert ds.count == 3
        assert MaskFlags.per_dataset in ds.mask_flag_enums[0]

    # 4) Large-raster scan threshold fail-safe: AUTO keeps lossless, explicit fourth_band="alpha" forces JPEG
    monkeypatch.setattr(rio_engine, "_ALPHA_SCAN_MAX_PIXELS", 1000)
    res_large_auto = rio_engine.optimize_one_cog(
        str(rgba), str(tmp_path / "rgba_large_auto_COG.tif"), codec="AUTO", blocksize=256
    )
    assert res_large_auto["codec"] == "ZSTD"
    assert any("large raster" in n for n in res_large_auto["notes"])

    res_large_alpha = rio_engine.optimize_one_cog(
        str(rgba), str(tmp_path / "rgba_large_alpha_COG.tif"), codec="AUTO", fourth_band="alpha", blocksize=256
    )
    assert res_large_alpha["codec"] == "JPEG"


def test_folder_tools_do_not_overwrite_excluded_files(tmp_path, monkeypatch):
    monkeypatch.setattr(plugin_main, "_STATE_FILE", tmp_path / "state.json")
    monkeypatch.setattr(sdk.host, "transport", _MockTransport())

    # Compress Folder: independent image.tif and image_compressed.tif
    comp_dir = tmp_path / "comp_batch"
    comp_dir.mkdir()
    _make_dem(comp_dir / "image.tif", size=64)
    existing_comp = _make_rgb(comp_dir / "image_compressed.tif", size=64)
    existing_comp_bytes = existing_comp.read_bytes()

    # Default (if_exists="rename") AND explicit if_exists="overwrite" must protect excluded image_compressed.tif
    out_comp_default = plugin_main.handle(sdk.Request({
        "kind": "tool",
        "id": "compress-folder",
        "params": {"input_dir": str(comp_dir), "codec": "DEFLATE", "blocksize": "256"},
    })).to_dict()
    assert any("1 compressed" in m for m in out_comp_default["messages"])
    assert existing_comp.read_bytes() == existing_comp_bytes
    assert (comp_dir / "image_compressed_2.tif").is_file()

    out_comp_ow = plugin_main.handle(sdk.Request({
        "kind": "tool",
        "id": "compress-folder",
        "params": {"input_dir": str(comp_dir), "codec": "DEFLATE", "blocksize": "256", "if_exists": "overwrite"},
    })).to_dict()
    assert any("1 compressed" in m for m in out_comp_ow["messages"])
    assert existing_comp.read_bytes() == existing_comp_bytes
    assert (comp_dir / "image_compressed_2.tif").is_file()

    # Optimize Folder (COG): independent image.tif and image_COG.tif
    cog_dir = tmp_path / "cog_batch"
    cog_dir.mkdir()
    _make_dem(cog_dir / "image.tif", size=64)
    existing_cog = _make_rgb(cog_dir / "image_COG.tif", size=64)
    existing_cog_bytes = existing_cog.read_bytes()

    out_cog_default = plugin_main.handle(sdk.Request({
        "kind": "tool",
        "id": "optimize-folder",
        "params": {"input_dir": str(cog_dir), "codec": "DEFLATE", "blocksize": "256"},
    })).to_dict()
    assert any("1 optimized" in m for m in out_cog_default["messages"])
    assert existing_cog.read_bytes() == existing_cog_bytes
    assert (cog_dir / "image_COG_2.tif").is_file()

    out_cog_ow = plugin_main.handle(sdk.Request({
        "kind": "tool",
        "id": "optimize-folder",
        "params": {"input_dir": str(cog_dir), "codec": "DEFLATE", "blocksize": "256", "if_exists": "overwrite"},
    })).to_dict()
    assert any("1 optimized" in m for m in out_cog_ow["messages"])
    assert existing_cog.read_bytes() == existing_cog_bytes
    assert (cog_dir / "image_COG_2.tif").is_file()


def test_explicit_alpha_preserves_partial_transparency_and_blocks_lossy_jpeg(tmp_path, monkeypatch):
    rng = np.random.default_rng(77)
    arr = rng.integers(50, 200, size=(4, 64, 64), dtype=np.uint8)
    arr[3, :20, :] = 0
    arr[3, 20:40, :] = 128
    arr[3, 40:, :] = 255

    tagged_soft = tmp_path / "soft_rgba.tif"
    with rasterio.open(
        tagged_soft, "w", driver="GTiff", width=64, height=64, count=4, dtype="uint8",
        crs=CRS.from_epsg(32610), transform=Affine(1.0, 0.0, 500000.0, 0.0, -1.0, 4200000.0),
    ) as dst:
        dst.write(arr)
        dst.colorinterp = (ColorInterp.red, ColorInterp.green, ColorInterp.blue, ColorInterp.alpha)

    # 1) Tagged partial alpha + fourth_band="alpha":
    #    AUTO routes lossless ZSTD, WEBP keeps partial alpha, explicit JPEG refuses before writing.
    cog_auto = rio_engine.optimize_one_cog(
        str(tagged_soft), str(tmp_path / "soft_auto_COG.tif"), codec="AUTO", fourth_band="alpha", blocksize=256
    )
    assert cog_auto["codec"] == "ZSTD"
    with rasterio.open(cog_auto["output"]) as ds:
        assert ds.count == 4
        assert ds.colorinterp[3] == ColorInterp.alpha
        np.testing.assert_array_equal(ds.read(4), arr[3])

    cog_jpeg_out = tmp_path / "soft_jpeg_COG.tif"
    with pytest.raises(rio_engine.OptimizerError, match="partial or unverified non-binary alpha"):
        rio_engine.optimize_one_cog(
            str(tagged_soft), str(cog_jpeg_out), codec="JPEG", fourth_band="alpha", blocksize=256
        )
    assert not cog_jpeg_out.exists()

    cog_webp = rio_engine.optimize_one_cog(
        str(tagged_soft), str(tmp_path / "soft_webp_COG.tif"), codec="WEBP", fourth_band="alpha", quality=95, blocksize=256
    )
    assert cog_webp["codec"] == "WEBP"
    with rasterio.open(cog_webp["output"]) as ds:
        assert ds.count == 4
        assert ds.colorinterp[3] == ColorInterp.alpha
        a = ds.read(4)
        assert abs(int(a[30, 30]) - 128) <= 5

    comp_auto = rio_engine.compress_one_geotiff(
        str(tagged_soft), str(tmp_path / "soft_auto_comp.tif"), codec="AUTO", fourth_band="alpha", blocksize=256
    )
    assert comp_auto["codec"] == "ZSTD"
    with rasterio.open(comp_auto["output"]) as ds:
        assert ds.count == 4
        np.testing.assert_array_equal(ds.read(4), arr[3])

    comp_jpeg_out = tmp_path / "soft_jpeg_comp.tif"
    with pytest.raises(rio_engine.OptimizerError, match="partial or unverified non-binary alpha"):
        rio_engine.compress_one_geotiff(
            str(tagged_soft), str(comp_jpeg_out), codec="JPEG", fourth_band="alpha", blocksize=256
        )
    assert not comp_jpeg_out.exists()

    # 2) Untagged 4-band Byte raster with partial alpha + fourth_band="alpha" tags alpha and preserves 128
    untagged_soft = tmp_path / "untagged_soft.tif"
    with rasterio.Env(GDAL_PAM_ENABLED="NO"):
        with rasterio.open(
            untagged_soft, "w", driver="GTiff", width=64, height=64, count=4, dtype="uint8",
            crs=CRS.from_epsg(32610), transform=Affine(1.0, 0.0, 500000.0, 0.0, -1.0, 4200000.0),
            ALPHA="NO",
        ) as dst:
            dst.write(arr)

    untag_cog = rio_engine.optimize_one_cog(
        str(untagged_soft), str(tmp_path / "untag_auto_COG.tif"), codec="AUTO", fourth_band="alpha", blocksize=256
    )
    assert untag_cog["codec"] == "ZSTD"
    with rasterio.open(untag_cog["output"]) as ds:
        assert ds.colorinterp[3] == ColorInterp.alpha
        np.testing.assert_array_equal(ds.read(4), arr[3])

    untag_comp = rio_engine.compress_one_geotiff(
        str(untagged_soft), str(tmp_path / "untag_auto_comp.tif"), codec="AUTO", fourth_band="alpha", blocksize=256
    )
    assert untag_comp["codec"] == "ZSTD"
    with rasterio.open(untag_comp["output"]) as ds:
        assert ds.colorinterp[3] == ColorInterp.alpha
        np.testing.assert_array_equal(ds.read(4), arr[3])

    untag_webp = rio_engine.compress_one_geotiff(
        str(untagged_soft), str(tmp_path / "untag_webp_comp.tif"), codec="WEBP", fourth_band="alpha", quality=95, blocksize=256
    )
    assert untag_webp["codec"] == "WEBP"
    with rasterio.open(untag_webp["output"]) as ds:
        assert ds.colorinterp[3] == ColorInterp.alpha
        assert abs(int(ds.read(4)[30, 30]) - 128) <= 5

    # 3) Fail-safe scan error in explicit fourth_band="alpha": route AUTO to ZSTD and refuse JPEG before writing
    bin_rgba = _make_rgba(tmp_path / "bin_rgba.tif", size=64, fake_nir=False)
    monkeypatch.setattr(rio_engine, "_scan_band_binary", lambda _ds, _band: (False, False))

    fail_auto = rio_engine.optimize_one_cog(
        str(bin_rgba), str(tmp_path / "fail_auto_COG.tif"), codec="AUTO", fourth_band="alpha", blocksize=256
    )
    assert fail_auto["codec"] == "ZSTD"

    fail_jpeg_out = tmp_path / "fail_jpeg_COG.tif"
    with pytest.raises(rio_engine.OptimizerError, match="partial or unverified non-binary alpha"):
        rio_engine.optimize_one_cog(
            str(bin_rgba), str(fail_jpeg_out), codec="JPEG", fourth_band="alpha", blocksize=256
        )
    assert not fail_jpeg_out.exists()


def test_inspect_raster_detects_legacy_cog_vs_non_cog_byte_layout(tmp_path):
    # 1) Create a real 1024x1024 COG with GDAL ghost header
    src = _make_dem(tmp_path / "dem_1024.tif", size=1024)
    cog_res = rio_engine.optimize_one_cog(
        str(src), str(tmp_path / "dem_1024_COG.tif"), codec="DEFLATE", blocksize=256
    )
    cog_path = Path(cog_res["output"])
    cog_info = rio_engine.inspect_raster(str(cog_path))
    assert cog_info["is_cog"] is True
    assert cog_info["legacy_cog"] is False

    # 2) Strip the optional GDAL_STRUCTURAL_METADATA ghost header while keeping COG IFD/tile byte order
    legacy_path = tmp_path / "dem_1024_legacy_cog.tif"
    raw = bytearray(cog_path.read_bytes())
    idx = raw.find(b"GDAL_STRUCTURAL_METADATA_SIZE=")
    assert idx > 0
    raw[idx : idx + 4] = b"XXXX"
    legacy_path.write_bytes(bytes(raw))

    legacy_info = rio_engine.inspect_raster(str(legacy_path))
    assert legacy_info["ghost_header"] is None
    assert legacy_info["is_cog"] is True
    assert legacy_info["legacy_cog"] is True
    assert any("Legacy COG" in h for h in legacy_info["health"])

    # Plain-text inspect report must contain no raw Markdown markers
    report = plugin_main._format_inspect_report(legacy_info, "Raster & COG Inspection: legacy")
    assert "Legacy COG" in report
    assert not any(tok in report for tok in ("###", "**", "`", "|---|"))

    # 3) Non-COG tiled GTiff with appended overviews (overviews & IFDs written after main image tiles)
    non_cog = tmp_path / "dem_1024_noncog.tif"
    arr = np.arange(1024 * 1024, dtype=np.float32).reshape(1024, 1024)
    with rasterio.open(
        non_cog, "w", driver="GTiff", width=1024, height=1024, count=1, dtype="float32",
        tiled=True, blockxsize=256, blockysize=256, compress="deflate",
        crs=CRS.from_epsg(32610), transform=Affine(1.0, 0.0, 500000.0, 0.0, -1.0, 4200000.0),
    ) as dst:
        dst.write(arr, 1)
    with rasterio.open(non_cog, "r+") as dst:
        dst.build_overviews([2, 4], rasterio.enums.Resampling.average)
    non_cog_info = rio_engine.inspect_raster(str(non_cog))
    assert non_cog_info["is_cog"] is False
    assert non_cog_info["legacy_cog"] is False
    assert any("IFD" in issue or "Overview" in issue for issue in non_cog_info["cog_issues"])

    # 4) Out-of-range NoData health check on integer dtype (simulating external writer tag 42113)
    bad_nd = tmp_path / "uint16_bad_nd.tif"
    with rasterio.open(
        bad_nd, "w", driver="GTiff", width=64, height=64, count=1, dtype="uint16", nodata=10000,
        crs=CRS.from_epsg(32610), transform=Affine(1.0, 0.0, 500000.0, 0.0, -1.0, 4200000.0),
    ) as dst:
        dst.write(np.zeros((1, 64, 64), dtype=np.uint16))
    nd_bytes = bad_nd.read_bytes()
    assert b"10000\x00" in nd_bytes
    bad_nd.write_bytes(nd_bytes.replace(b"10000\x00", b"70000\x00", 1))
    bad_info = rio_engine.inspect_raster(str(bad_nd))
    assert bad_info["nodata"] == 70000.0
    assert any("Out-of-range NoData" in h for h in bad_info["health"])


def test_lerc_cog_compress_inspect_and_handlers(tmp_path, monkeypatch):
    dem = _make_dem(tmp_path / "dem_lerc.tif", size=512)
    with rasterio.open(dem) as ds:
        src_arr = ds.read(1)

    # 1) Lossless LERC_ZSTD COG (max_z_error=0) -> bit-exact, valid COG
    cog_lossless = rio_engine.optimize_one_cog(
        str(dem), str(tmp_path / "dem_lerc0_COG.tif"), codec="LERC_ZSTD", max_z_error=0.0, blocksize=256
    )
    assert cog_lossless["codec"] == "LERC_ZSTD"
    assert cog_lossless["max_z_error"] == 0.0
    info0 = rio_engine.inspect_raster(cog_lossless["output"])
    assert info0["is_cog"] is True
    assert info0["compression"] == "LERC_ZSTD"
    assert info0["max_z_error"] in (None, "0")
    assert info0["predictor"] is None
    with rasterio.open(cog_lossless["output"]) as ds:
        assert np.array_equal(ds.read(1), src_arr)

    # 2) Error-bounded LERC_ZSTD COG (max_z_error=0.05) -> max diff <= 0.05
    cog_lossy = rio_engine.optimize_one_cog(
        str(dem), str(tmp_path / "dem_lerc05_COG.tif"), codec="LERC_ZSTD", max_z_error=0.05, blocksize=256
    )
    assert cog_lossy["max_z_error"] == 0.05
    with rasterio.open(cog_lossy["output"]) as ds:
        out_arr = ds.read(1)
        valid = src_arr != -9999.0
        assert float(np.max(np.abs(out_arr[valid] - src_arr[valid]))) <= 0.0501

    # 3) Compress GeoTIFF with LERC_DEFLATE + overviews + LERC plain
    gt_deflate = rio_engine.compress_one_geotiff(
        str(dem),
        str(tmp_path / "dem_lerc_deflate.tif"),
        codec="LERC_DEFLATE",
        max_z_error=0.01,
        zlevel=6,
        overviews=True,
        blocksize=256,
    )
    assert gt_deflate["codec"] == "LERC_DEFLATE"
    assert gt_deflate["max_z_error"] == 0.01
    with rasterio.open(gt_deflate["output"]) as ds:
        tags = ds.tags(ns="IMAGE_STRUCTURE")
        assert tags.get("COMPRESSION") == "LERC_DEFLATE"
        assert tags.get("MAX_Z_ERROR") == "0.01"
        assert "PREDICTOR" not in tags
        assert ds.overviews(1)

    gt_plain = rio_engine.compress_one_geotiff(
        str(dem), str(tmp_path / "dem_lerc_plain.tif"), codec="LERC", max_z_error=0.0, blocksize=256
    )
    assert gt_plain["codec"] == "LERC"
    report = plugin_main._format_inspect_report(rio_engine.inspect_raster(gt_deflate["output"]), "Inspect LERC")
    assert "MAX_Z_ERROR=0.01, error-bounded" in report

    # 4) Main tool & command dispatch with LERC_ZSTD and max_z_error
    monkeypatch.setattr(plugin_main, "_STATE_FILE", tmp_path / "state.json")
    monkeypatch.setattr(sdk.host, "transport", _MockTransport())
    out_tool = plugin_main.handle(sdk.Request({
        "kind": "tool",
        "id": "optimize-cog",
        "params": {
            "input": str(dem),
            "codec": "LERC_ZSTD",
            "max_z_error": 0.01,
            "blocksize": "256",
            "out_dir": str(tmp_path / "tool_out"),
        },
    })) .to_dict()
    assert any("LERC_ZSTD" in m for m in out_tool["messages"])
    with rasterio.open(tmp_path / "tool_out" / "dem_lerc_COG.tif") as ds:
        assert ds.tags(ns="IMAGE_STRUCTURE").get("COMPRESSION") == "LERC_ZSTD"
        assert ds.tags(ns="IMAGE_STRUCTURE").get("MAX_Z_ERROR") == "0.01"

    transport = _MockTransport({"raster.info": {"name": "dem_lerc", "path": str(dem)}})
    monkeypatch.setattr(sdk.host, "transport", transport)
    cmd_res = plugin_main.handle(sdk.Request({
        "kind": "command",
        "id": "compress-active",
        "params": {
            "codec": "LERC_ZSTD",
            "max_z_error": 0.01,
            "out_dir": str(tmp_path / "cmd_out"),
            "add_to_map": False,
        },
    }))
    assert cmd_res["ok"] is True
    assert cmd_res["result"]["codec"] == "LERC_ZSTD"
    assert cmd_res["result"]["max_z_error"] == 0.01
