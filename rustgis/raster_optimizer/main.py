"""RustGIS process plugin entry point for Raster Optimizer.

Exposes Optimize (COG), Compress (GeoTIFF), Inspect & COG Check, Codec Advisor,
and Load Last Output to RustGIS Desktop and rustgis-cli.
"""

from __future__ import annotations

import contextlib
import datetime as _dt
import json
import math
import os
import re
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from rio_engine import (
    COG_DEFAULT_SUFFIX,
    COMPRESS_DEFAULT_SUFFIX,
    DEFAULT_FILTER,
    OptimizerError,
    compress_one_geotiff,
    fmt_bytes,
    fmt_time,
    gather_inputs,
    inspect_raster,
    optimize_one_cog,
    plan_output_paths,
    run_codec_advisor,
)
from rustgis_plugin import PluginError, Request, ToolOutput, host, serve

_STATE_FILE = Path(tempfile.gettempdir()) / "rustgis_raster_optimizer_last_output.json"
_TEMP_OUT_DIR = Path(tempfile.gettempdir()) / "raster_optimizer_tmp"


# --------------------------------------------------------------------------- parameter & state helpers

def _as_text(raw: Any, default: str = "") -> str:
    if raw is None:
        return default
    return str(raw).strip()


def _as_int(raw: Any, default: int, name: str = "value") -> int:
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return default
    try:
        return int(float(raw))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid integer for '{name}': {raw!r}") from exc


def _as_opt_float(raw: Any, name: str = "value") -> float | None:
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    try:
        val = float(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid number for '{name}': {raw!r}") from exc
    return val if val > 0 else None


def _as_nonneg_float(raw: Any, default: float = 0.0, name: str = "value") -> float:
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return default
    try:
        val = float(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid number for '{name}': {raw!r}") from exc
    if not math.isfinite(val) or val < 0.0:
        raise ValueError(f"'{name}' must be 0 or greater (got {raw!r}).")
    return val


def _as_bool(raw: Any, default: bool = False) -> bool:
    if raw is None:
        return default
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, (int, float)):
        return bool(raw)
    if isinstance(raw, str):
        low = raw.strip().lower()
        if low in ("1", "true", "yes", "on"):
            return True
        if low in ("0", "false", "no", "off", ""):
            return False
    return bool(raw)


def _record_last_output(path: str) -> None:
    payload = {
        "path": str(Path(path).resolve()),
        "updated_at": _dt.datetime.now().isoformat(timespec="seconds"),
    }
    try:
        _STATE_FILE.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    except OSError:
        return


def _read_last_output() -> Path | None:
    try:
        data = json.loads(_STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    raw = str(data.get("path") or "").strip()
    if not raw:
        return None
    p = Path(raw)
    return p if p.is_file() else None


def _resolve_single_output(
    src_path: str,
    out_dir_raw: str,
    suffix: str,
    if_exists: str,
    save_to_temp: bool,
) -> tuple[str, bool, bool]:
    """Return `(out_path, skipped, is_temp)`. Explicit `out_dir_raw` overrides `save_to_temp`."""
    out_dir = str(Path(out_dir_raw).expanduser()) if out_dir_raw else ""
    is_temp = bool(save_to_temp and not out_dir)
    if is_temp:
        eff_dir = str(_TEMP_OUT_DIR)
        # Auto-rename temp outputs so repeated trial runs never collide
        eff_exists = "rename"
        same_folder = False
    else:
        eff_dir = out_dir
        eff_exists = if_exists
        same_folder = not bool(out_dir)

    paths, skipped, same_errors = plan_output_paths(
        [src_path],
        eff_dir or None,
        suffix=suffix,
        if_exists=eff_exists,
        same_folder=same_folder,
    )
    if 0 in same_errors:
        raise OptimizerError(same_errors[0])
    return paths[0], (0 in skipped), is_temp


def _safe_stem(name: str) -> str:
    cleaned = re.sub(r"[^\w.-]+", "_", name).strip("._")
    return cleaned or "raster"


def _extract_existing_file(obj: dict[str, Any]) -> Path | None:
    for key in ("source", "path", "sourcePath", "filePath"):
        raw = str(obj.get(key) or "").strip()
        if not raw:
            continue
        p = Path(raw).expanduser()
        if p.is_file():
            return p
    return None


def _lookup_path_in_project(layer_name: str, requested_layer: str) -> Path | None:
    try:
        proj = host.run("info.project", {})
    except PluginError:
        return None
    if not isinstance(proj, dict):
        return None
    layers = proj.get("layers")
    if not isinstance(layers, list):
        return None
    wanted = {n for n in (layer_name, requested_layer) if n}
    for entry in layers:
        if not isinstance(entry, dict):
            continue
        if entry.get("name") in wanted or entry.get("id") in wanted:
            found = _extract_existing_file(entry)
            if found is not None:
                return found
    return None


@contextlib.contextmanager
def _resolve_active_raster(
    req: Request,
    *,
    allow_export: bool = False,
) -> Iterator[tuple[str | None, Path | None, bool, dict[str, Any] | None, dict[str, Any] | None]]:
    """3-tier active raster resolution: raster.info -> info.project -> share.exportRaster."""
    layer = _as_text(req.params.get("layer"), "")
    call_params = {"layer": layer} if layer else {}
    try:
        info = host.run("raster.info", call_params)
    except PluginError as exc:
        msg = f"No matching raster layer found in the current map ({exc})."
        host.notify(msg)
        yield None, None, False, None, {"ok": False, "found": False, "report": msg}
        return

    if not isinstance(info, dict):
        msg = "No raster metadata was returned by RustGIS."
        host.notify(msg)
        yield None, None, False, None, {"ok": False, "found": False, "report": msg}
        return

    layer_name = str(info.get("name") or layer or "Active raster")

    direct = _extract_existing_file(info)
    if direct is not None:
        yield layer_name, direct, False, info, None
        return

    from_proj = _lookup_path_in_project(layer_name, layer)
    if from_proj is not None:
        yield layer_name, from_proj, False, info, None
        return

    if not allow_export:
        yield layer_name, None, False, info, None
        return

    with tempfile.TemporaryDirectory(prefix="ro_stage_export_") as stage_dir:
        staged = Path(stage_dir) / f"{_safe_stem(layer_name)}.tif"
        export_params: dict[str, Any] = {"path": str(staged)}
        if layer:
            export_params["layer"] = layer
        elif info.get("name"):
            export_params["layer"] = str(info["name"])
        try:
            host.run("share.exportRaster", export_params)
        except PluginError as exc:
            msg = (
                f"Raster layer '{layer_name}' does not expose a local file path and could not be "
                f"exported via share.exportRaster ({exc}). Use File & Batch Tools to pick the file from disk."
            )
            host.notify(msg, error=True)
            yield layer_name, None, False, info, {"ok": False, "found": True, "local": False, "report": msg}
            return

        if not staged.is_file():
            msg = (
                f"Staging export for '{layer_name}' did not create a GeoTIFF. "
                "Use File & Batch Tools to pick the file from disk."
            )
            host.notify(msg, error=True)
            yield layer_name, None, False, info, {"ok": False, "found": True, "local": False, "report": msg}
            return

        yield layer_name, staged, True, info, None


# --------------------------------------------------------------------------- formatting helpers

def _format_savings_line(res: dict[str, Any]) -> str:
    orig = fmt_bytes(res.get("original_bytes"))
    fin = fmt_bytes(res.get("final_bytes"))
    pct = float(res.get("reduction_pct") or 0.0)
    if res.get("grew"):
        return f"{orig} -> {fin} (+{abs(pct):.1f}% larger)"
    return f"{orig} -> {fin} ({pct:.1f}% smaller)"


def _format_inspect_report(info: dict[str, Any], title: str) -> str:
    if info["is_cog"]:
        cog_badge = (
            "Legacy COG (IFDs packed before data; missing LAYOUT=COG header)"
            if info.get("legacy_cog")
            else f"Valid COG ({info.get('layout') or 'LAYOUT=COG'})"
        )
    else:
        cog_badge = "Not a COG"
    blk = f"{info['block_shape'][0]}x{info['block_shape'][1]}" if info.get("block_shape") else "strip"
    res = info.get("resolution")
    res_str = f"{res[0]:.6g} x {res[1]:.6g}" if res else "n/a"
    ovrs = ", ".join(str(x) for x in info["overviews"]) if info.get("overviews") else "none"
    comp_extra: list[str] = []
    if info.get("predictor"):
        comp_extra.append(f"predictor {info['predictor']}")
    if info["compression"].upper().startswith("LERC"):
        mze = info.get("max_z_error")
        try:
            mze_f = float(mze) if mze not in (None, "") else None
        except (TypeError, ValueError):
            mze_f = None
        if mze_f is not None and mze_f > 0:
            comp_extra.append(f"MAX_Z_ERROR={mze_f:g}, error-bounded")
        elif mze_f == 0:
            comp_extra.append("MAX_Z_ERROR=0, lossless")
        else:
            comp_extra.append("lossless at MAX_Z_ERROR=0, else error-bounded")
    comp_str = info["compression"] + (f" ({', '.join(comp_extra)})" if comp_extra else "")
    lines = [
        title,
        "-" * min(len(title), 60),
        f"  File:        {info['path']} ({fmt_bytes(info['size_bytes'])}; uncompressed {fmt_bytes(info['raw_bytes'])})",
        f"  COG status:  {cog_badge}",
        f"  Layout:      {info['driver']} | Tiled: {'Yes (' + blk + ')' if info['tiled'] else 'No'} | Overviews: {ovrs}",
        f"  Dimensions:  {info['width']} x {info['height']} px, {info['bands']} band(s), {info['dtype']}"
        + (" (palette)" if info["palette"] else ""),
        f"  Compression: {comp_str}",
        f"  CRS / Res:   {info['crs'] or 'None'} | Resolution: {res_str} | NoData: {info['nodata']}",
        f"  Recommended: {info['recommended_codec']} (Auto-route)",
    ]
    if info.get("cog_issues"):
        lines.append("\nCOG checks:")
        for issue in info["cog_issues"]:
            lines.append(f"  - {issue}")
    if info.get("health"):
        lines.append("\nHealth notes:")
        for note in info["health"]:
            lines.append(f"  - {note}")
    return "\n".join(lines)


def _format_advisor_report(adv: dict[str, Any], title: str) -> str:
    lines = [
        title,
        "-" * min(len(title), 60),
        f"  Raster: {adv['file']} ({adv['width']} x {adv['height']}, {adv['bands']} band(s), {adv['dtype']}, {adv['src_compression']}, {fmt_bytes(adv['src_bytes'])})",
        f"  Sample: {adv['windows']} window(s), {adv['sample_px']:,} px ({adv['sample_pct']:.1f}%) | Auto-route: {adv['recommended_codec']}",
        "",
        f"  {'Codec':<24s} {'Family':<9s} {'Est. Size':>10s} {'vs Source':>10s} {'Write':>10s} {'Read':>10s}  Fidelity",
        "  " + "-" * 89,
    ]
    for r in adv["results"]:
        if not r.get("ok"):
            lines.append(f"  {r['label']:<24s} {r['family']:<9s} {'failed':>10s} {'-':>10s} {'-':>10s} {'-':>10s}  {r.get('error', '')}")
            continue
        sav = r["est_savings_pct"]
        sav_str = f"-{sav:.1f}%" if sav >= 0 else f"+{abs(sav):.1f}%"
        if r["family"] == "lossless":
            fid = "exact"
        elif r.get("psnr") is not None:
            fid = f"PSNR {r['psnr']:.1f} dB (max {r['max_err']:.0f})"
        else:
            fid = f"RMSE {r['rmse']:.4g} (max {r['max_err']:.4g})"
        w_str = f"{r['write_mbs']:.1f} MB/s"
        r_str = f"{r['read_mbs']:.1f} MB/s"
        lines.append(
            f"  {r['label']:<24s} {r['family']:<9s} {fmt_bytes(r['est_bytes']):>10s} {sav_str:>10s} "
            f"{w_str:>10s} {r_str:>10s}  {fid}"
        )
    lines.append("")
    lines.append("Note: COG output adds ~25-33% for the internal overview pyramid.")
    return "\n".join(lines)


# --------------------------------------------------------------------------- tools

def _tool_optimize_cog(req: Request) -> ToolOutput:
    raw_in = _as_text(req.params.get("input"), "")
    if not raw_in:
        raise ValueError("'input' raster file path is required.")
    src_path = Path(raw_in).expanduser()
    if not src_path.is_file():
        raise ValueError(f"Input raster file not found: {src_path}")

    suffix = _as_text(req.params.get("suffix"), COG_DEFAULT_SUFFIX) or COG_DEFAULT_SUFFIX
    if_exists = _as_text(req.params.get("if_exists"), "rename") or "rename"
    save_to_temp = _as_bool(req.params.get("save_to_temp"), False)
    out_path, skipped, is_temp = _resolve_single_output(
        str(src_path), _as_text(req.params.get("out_dir"), ""), suffix, if_exists, save_to_temp
    )

    out = ToolOutput()
    if skipped:
        out.message(f"Skipped (output already exists): {out_path}")
        return out

    res = optimize_one_cog(
        str(src_path),
        out_path,
        codec=_as_text(req.params.get("codec"), "AUTO"),
        effort=_as_text(req.params.get("effort"), "balanced"),
        quality=_as_int(req.params.get("quality"), 80, "quality"),
        max_z_error=_as_nonneg_float(req.params.get("max_z_error"), 0.0, "max_z_error"),
        blocksize=_as_int(req.params.get("blocksize"), 512, "blocksize"),
        overviews=_as_bool(req.params.get("overviews"), True),
        resampling=_as_text(req.params.get("resampling"), "AUTO"),
        mask_black=_as_bool(req.params.get("mask_black"), False),
        pixel_size=_as_opt_float(req.params.get("pixel_size"), "pixel_size"),
        fourth_band=_as_text(req.params.get("fourth_band"), "auto"),
        progress=host.progress,
    )
    _record_last_output(res["output"])
    out.message(f"COG written ({res['codec']}, {res['blocksize']}px{' [temp]' if is_temp else ''}): {res['output']}")
    out.message(f"Size: {_format_savings_line(res)} in {fmt_time(res['elapsed_s'])}")
    for note in res.get("notes", []):
        out.message(f"Note: {note}")
    out.message("Tip: Click 'Raster Optimizer > Load Last Output' to add this COG to the map.")
    return out


def _tool_optimize_folder(req: Request) -> ToolOutput:
    raw_dir = _as_text(req.params.get("input_dir"), "")
    if not raw_dir:
        raise ValueError("'input_dir' folder path is required.")
    folder = Path(raw_dir).expanduser()
    if not folder.is_dir():
        raise ValueError(f"Input folder not found: {folder}")

    recursive = _as_bool(req.params.get("recursive"), False)
    suffix = _as_text(req.params.get("suffix"), COG_DEFAULT_SUFFIX) or COG_DEFAULT_SUFFIX
    if_exists = _as_text(req.params.get("if_exists"), "rename") or "rename"
    out_dir_raw = _as_text(req.params.get("out_dir"), "")
    out_dir = str(Path(out_dir_raw).expanduser()) if out_dir_raw else None

    excluded: list[str] = []
    inputs = gather_inputs([], [str(folder)], DEFAULT_FILTER, recursive, exclude_suffix=suffix, excluded=excluded)
    if not inputs:
        raise ValueError(f"No supported raster files found in: {folder}")

    out_paths, skipped_idx, same_errors = plan_output_paths(
        inputs,
        out_dir,
        suffix=suffix,
        if_exists=if_exists,
        same_folder=not bool(out_dir),
        protected_paths=excluded,
    )

    out = ToolOutput()
    if excluded:
        out.message(f"Skipped {len(excluded)} earlier '{suffix}' output file(s) during folder scan.")

    done = 0
    skipped = 0
    failed = 0
    orig_total = 0
    final_total = 0
    last_out: str | None = None

    for idx, src in enumerate(inputs):
        name = os.path.basename(src)
        host.progress(f"[{idx + 1}/{len(inputs)}] Optimizing {name}...")
        if idx in same_errors:
            failed += 1
            out.message(f"FAILED  {name}: {same_errors[idx]}")
            continue
        if idx in skipped_idx:
            skipped += 1
            out.message(f"SKIPPED {name} -> {out_paths[idx]} (exists)")
            continue
        try:
            res = optimize_one_cog(
                src,
                out_paths[idx],
                codec=_as_text(req.params.get("codec"), "AUTO"),
                effort=_as_text(req.params.get("effort"), "balanced"),
                quality=_as_int(req.params.get("quality"), 80, "quality"),
                max_z_error=_as_nonneg_float(req.params.get("max_z_error"), 0.0, "max_z_error"),
                blocksize=_as_int(req.params.get("blocksize"), 512, "blocksize"),
                overviews=_as_bool(req.params.get("overviews"), True),
                resampling=_as_text(req.params.get("resampling"), "AUTO"),
                mask_black=_as_bool(req.params.get("mask_black"), False),
                pixel_size=_as_opt_float(req.params.get("pixel_size"), "pixel_size"),
                fourth_band=_as_text(req.params.get("fourth_band"), "auto"),
            )
            done += 1
            last_out = res["output"]
            orig_total += res["original_bytes"]
            final_total += res["final_bytes"]
            out.message(f"OK      {name} -> {res['output']} [{res['codec']}] {_format_savings_line(res)}")
        except Exception as exc:
            failed += 1
            out.message(f"FAILED  {name}: {exc}")

    if last_out:
        _record_last_output(last_out)
    summary = f"Batch complete: {done} optimized, {skipped} skipped, {failed} failed."
    if orig_total > 0 and done > 0:
        pct = (orig_total - final_total) / float(orig_total) * 100.0
        summary += f" Total: {fmt_bytes(orig_total)} -> {fmt_bytes(final_total)} ({pct:.1f}% saved)."
    out.message(summary)
    if done == 0 and failed > 0:
        raise OptimizerError(f"All {failed} raster(s) failed; see messages for details.")
    return out


def _tool_compress_geotiff(req: Request) -> ToolOutput:
    raw_in = _as_text(req.params.get("input"), "")
    if not raw_in:
        raise ValueError("'input' raster file path is required.")
    src_path = Path(raw_in).expanduser()
    if not src_path.is_file():
        raise ValueError(f"Input raster file not found: {src_path}")

    suffix = _as_text(req.params.get("suffix"), COMPRESS_DEFAULT_SUFFIX) or COMPRESS_DEFAULT_SUFFIX
    if_exists = _as_text(req.params.get("if_exists"), "rename") or "rename"
    save_to_temp = _as_bool(req.params.get("save_to_temp"), False)
    out_path, skipped, is_temp = _resolve_single_output(
        str(src_path), _as_text(req.params.get("out_dir"), ""), suffix, if_exists, save_to_temp
    )

    out = ToolOutput()
    if skipped:
        out.message(f"Skipped (output already exists): {out_path}")
        return out

    res = compress_one_geotiff(
        str(src_path),
        out_path,
        codec=_as_text(req.params.get("codec"), "AUTO"),
        zlevel=_as_int(req.params.get("zlevel"), 6, "zlevel"),
        zstd_level=_as_int(req.params.get("zstd_level"), 9, "zstd_level"),
        quality=_as_int(req.params.get("quality"), 85, "quality"),
        max_z_error=_as_nonneg_float(req.params.get("max_z_error"), 0.0, "max_z_error"),
        predictor=_as_text(req.params.get("predictor"), "auto"),
        tiled=_as_bool(req.params.get("tiled"), True),
        blocksize=_as_int(req.params.get("blocksize"), 512, "blocksize"),
        overviews=_as_bool(req.params.get("overviews"), False),
        ovr_resampling=_as_text(req.params.get("ovr_resampling"), "AUTO"),
        keep_smaller=_as_bool(req.params.get("keep_smaller"), False),
        fourth_band=_as_text(req.params.get("fourth_band"), "auto"),
        progress=host.progress,
    )
    if res["status"] == "SKIPPED_LARGER":
        out.message(f"Kept original ({src_path.name}): output was not smaller.")
    else:
        _record_last_output(res["output"])
        out.message(f"Compressed ({res['codec']}{' [temp]' if is_temp else ''}): {res['output']}")
        out.message(f"Size: {_format_savings_line(res)} in {fmt_time(res['elapsed_s'])}")
    for note in res.get("notes", []):
        out.message(f"Note: {note}")
    if res.get("output"):
        out.message("Tip: Click 'Raster Optimizer > Load Last Output' to add this GeoTIFF to the map.")
    return out


def _tool_compress_folder(req: Request) -> ToolOutput:
    raw_dir = _as_text(req.params.get("input_dir"), "")
    if not raw_dir:
        raise ValueError("'input_dir' folder path is required.")
    folder = Path(raw_dir).expanduser()
    if not folder.is_dir():
        raise ValueError(f"Input folder not found: {folder}")

    recursive = _as_bool(req.params.get("recursive"), False)
    suffix = _as_text(req.params.get("suffix"), COMPRESS_DEFAULT_SUFFIX) or COMPRESS_DEFAULT_SUFFIX
    if_exists = _as_text(req.params.get("if_exists"), "rename") or "rename"
    out_dir_raw = _as_text(req.params.get("out_dir"), "")
    out_dir = str(Path(out_dir_raw).expanduser()) if out_dir_raw else None

    excluded: list[str] = []
    inputs = gather_inputs([], [str(folder)], DEFAULT_FILTER, recursive, exclude_suffix=suffix, excluded=excluded)
    if not inputs:
        raise ValueError(f"No supported raster files found in: {folder}")

    out_paths, skipped_idx, same_errors = plan_output_paths(
        inputs,
        out_dir,
        suffix=suffix,
        if_exists=if_exists,
        same_folder=not bool(out_dir),
        protected_paths=excluded,
    )

    out = ToolOutput()
    if excluded:
        out.message(f"Skipped {len(excluded)} earlier '{suffix}' output file(s) during folder scan.")

    done = 0
    skipped = 0
    failed = 0
    orig_total = 0
    final_total = 0
    last_out: str | None = None

    for idx, src in enumerate(inputs):
        name = os.path.basename(src)
        host.progress(f"[{idx + 1}/{len(inputs)}] Compressing {name}...")
        if idx in same_errors:
            failed += 1
            out.message(f"FAILED  {name}: {same_errors[idx]}")
            continue
        if idx in skipped_idx:
            skipped += 1
            out.message(f"SKIPPED {name} -> {out_paths[idx]} (exists)")
            continue
        try:
            res = compress_one_geotiff(
                src,
                out_paths[idx],
                codec=_as_text(req.params.get("codec"), "AUTO"),
                zlevel=_as_int(req.params.get("zlevel"), 6, "zlevel"),
                zstd_level=_as_int(req.params.get("zstd_level"), 9, "zstd_level"),
                quality=_as_int(req.params.get("quality"), 85, "quality"),
                max_z_error=_as_nonneg_float(req.params.get("max_z_error"), 0.0, "max_z_error"),
                predictor=_as_text(req.params.get("predictor"), "auto"),
                tiled=_as_bool(req.params.get("tiled"), True),
                blocksize=_as_int(req.params.get("blocksize"), 512, "blocksize"),
                overviews=_as_bool(req.params.get("overviews"), False),
                ovr_resampling=_as_text(req.params.get("ovr_resampling"), "AUTO"),
                keep_smaller=_as_bool(req.params.get("keep_smaller"), False),
                fourth_band=_as_text(req.params.get("fourth_band"), "auto"),
            )
            if res["status"] == "SKIPPED_LARGER":
                skipped += 1
                out.message(f"SKIPPED {name}: not smaller than source (kept original)")
            else:
                done += 1
                last_out = res["output"]
                orig_total += res["original_bytes"]
                final_total += res["final_bytes"]
                out.message(f"OK      {name} -> {res['output']} [{res['codec']}] {_format_savings_line(res)}")
        except Exception as exc:
            failed += 1
            out.message(f"FAILED  {name}: {exc}")

    if last_out:
        _record_last_output(last_out)
    summary = f"Batch complete: {done} compressed, {skipped} skipped, {failed} failed."
    if orig_total > 0 and done > 0:
        pct = (orig_total - final_total) / float(orig_total) * 100.0
        summary += f" Total: {fmt_bytes(orig_total)} -> {fmt_bytes(final_total)} ({pct:.1f}% saved)."
    out.message(summary)
    if done == 0 and failed > 0:
        raise OptimizerError(f"All {failed} raster(s) failed; see messages for details.")
    return out


def _tool_codec_advisor(req: Request) -> ToolOutput:
    raw_in = _as_text(req.params.get("input"), "")
    if not raw_in:
        raise ValueError("'input' raster file path is required.")
    src_path = Path(raw_in).expanduser()
    if not src_path.is_file():
        raise ValueError(f"Input raster file not found: {src_path}")

    adv = run_codec_advisor(
        str(src_path),
        sample_size=_as_int(req.params.get("sample_size"), 1024, "sample_size"),
        spread=_as_bool(req.params.get("spread"), True),
        progress=host.progress,
    )
    out = ToolOutput()
    out.message(
        f"Codec Advisor: {adv['file']} ({adv['width']}x{adv['height']}, {adv['bands']} band(s), "
        f"{adv['dtype']}, source {fmt_bytes(adv['src_bytes'])}, Auto-route: {adv['recommended_codec']})"
    )
    for r in adv["results"]:
        if not r.get("ok"):
            out.message(f"  {r['label']:<24s} FAILED: {r.get('error', '')}")
            continue
        fid = (
            "exact"
            if r["family"] == "lossless"
            else (f"PSNR {r['psnr']:.1f} dB" if r.get("psnr") is not None else f"max err {r['max_err']:.4g}")
        )
        out.message(
            f"  {r['label']:<24s} est {fmt_bytes(r['est_bytes']):>10s} "
            f"({r['est_savings_pct']:+5.1f}%)  W {r['write_mbs']:5.1f} MB/s  R {r['read_mbs']:5.1f} MB/s  {fid}"
        )
    out.message("Note: COG output adds ~25-33% for the internal overview pyramid.")
    return out


# --------------------------------------------------------------------------- commands

def _cmd_optimize_active_cog(req: Request) -> dict[str, Any]:
    with _resolve_active_raster(req, allow_export=True) as (layer_name, src_path, staged, _rinfo, err):
        if err is not None or src_path is None:
            return err or {"ok": False, "report": "No raster layer found."}

        out_dir_raw = _as_text(req.params.get("out_dir"), "")
        save_to_temp = _as_bool(req.params.get("save_to_temp"), True) or (staged and not out_dir_raw)
        suffix = _as_text(req.params.get("suffix"), COG_DEFAULT_SUFFIX) or COG_DEFAULT_SUFFIX
        if_exists = _as_text(req.params.get("if_exists"), "rename") or "rename"
        add_to_map = _as_bool(req.params.get("add_to_map"), True)

        out_path, skipped, is_temp = _resolve_single_output(
            str(src_path), out_dir_raw, suffix, if_exists, save_to_temp
        )
        if skipped:
            msg = f"Skipped '{layer_name}': output already exists ({out_path})."
            host.notify(msg)
            return {"ok": True, "skipped": True, "output": out_path, "report": msg}

        res = optimize_one_cog(
            str(src_path),
            out_path,
            codec=_as_text(req.params.get("codec"), "AUTO"),
            effort=_as_text(req.params.get("effort"), "balanced"),
            quality=_as_int(req.params.get("quality"), 80, "quality"),
            max_z_error=_as_nonneg_float(req.params.get("max_z_error"), 0.0, "max_z_error"),
            blocksize=_as_int(req.params.get("blocksize"), 512, "blocksize"),
            overviews=_as_bool(req.params.get("overviews"), True),
            resampling=_as_text(req.params.get("resampling"), "AUTO"),
            mask_black=_as_bool(req.params.get("mask_black"), False),
            pixel_size=_as_opt_float(req.params.get("pixel_size"), "pixel_size"),
            fourth_band=_as_text(req.params.get("fourth_band"), "auto"),
        )
        resolved = Path(res["output"]).resolve()
        _record_last_output(str(resolved))

        added = False
        add_warn = ""
        if add_to_map:
            try:
                host.run("layer.addData", {"path": str(resolved), "name": resolved.stem})
                added = True
            except PluginError as exc:
                add_warn = f"  Map warning: Could not add COG automatically ({exc})."

        title = f"Optimized to COG: {layer_name}"
        lines = [
            title,
            "-" * min(len(title), 60),
            f"  {'Output (temp)' if is_temp else 'Output'}:      {resolved}",
            f"  Codec / Tiles: {res['codec']}, {res['blocksize']}px, overviews {res['resampling']}",
            f"  Size:          {_format_savings_line(res)} ({fmt_time(res['elapsed_s'])})",
            f"  Added to map:  {'Yes (' + resolved.stem + ')' if added else 'No'}",
        ]
        if staged:
            lines.append("  Note: Layer had no local disk path exposed and was staged via share.exportRaster.")
        for note in res.get("notes", []):
            lines.append(f"  Note: {note}")
        if add_warn:
            lines.append(add_warn)

        host.notify(f"COG ready: {resolved.name} ({res['codec']}, {_format_savings_line(res)})")
        return {
            "ok": True,
            "layer": layer_name,
            "output": str(resolved),
            "temporary": is_temp,
            "staged": staged,
            "added_to_map": added,
            "result": res,
            "report": "\n".join(lines),
        }


def _cmd_compress_active(req: Request) -> dict[str, Any]:
    with _resolve_active_raster(req, allow_export=True) as (layer_name, src_path, staged, _rinfo, err):
        if err is not None or src_path is None:
            return err or {"ok": False, "report": "No raster layer found."}

        out_dir_raw = _as_text(req.params.get("out_dir"), "")
        save_to_temp = _as_bool(req.params.get("save_to_temp"), True) or (staged and not out_dir_raw)
        suffix = _as_text(req.params.get("suffix"), COMPRESS_DEFAULT_SUFFIX) or COMPRESS_DEFAULT_SUFFIX
        if_exists = _as_text(req.params.get("if_exists"), "rename") or "rename"
        add_to_map = _as_bool(req.params.get("add_to_map"), True)

        out_path, skipped, is_temp = _resolve_single_output(
            str(src_path), out_dir_raw, suffix, if_exists, save_to_temp
        )
        if skipped:
            msg = f"Skipped '{layer_name}': output already exists ({out_path})."
            host.notify(msg)
            return {"ok": True, "skipped": True, "output": out_path, "report": msg}

        res = compress_one_geotiff(
            str(src_path),
            out_path,
            codec=_as_text(req.params.get("codec"), "AUTO"),
            zlevel=_as_int(req.params.get("zlevel"), 6, "zlevel"),
            zstd_level=_as_int(req.params.get("zstd_level"), 9, "zstd_level"),
            quality=_as_int(req.params.get("quality"), 85, "quality"),
            max_z_error=_as_nonneg_float(req.params.get("max_z_error"), 0.0, "max_z_error"),
            predictor=_as_text(req.params.get("predictor"), "auto"),
            tiled=_as_bool(req.params.get("tiled"), True),
            blocksize=_as_int(req.params.get("blocksize"), 512, "blocksize"),
            overviews=_as_bool(req.params.get("overviews"), False),
            ovr_resampling=_as_text(req.params.get("ovr_resampling"), "AUTO"),
            keep_smaller=_as_bool(req.params.get("keep_smaller"), False),
            fourth_band=_as_text(req.params.get("fourth_band"), "auto"),
        )
        if res["status"] == "SKIPPED_LARGER":
            msg = f"Kept Original: {layer_name}\n" + "\n".join(f"  - {n}" for n in res["notes"])
            host.notify(f"Size guard kept original for {layer_name}")
            return {"ok": True, "skipped": True, "layer": layer_name, "result": res, "report": msg}

        resolved = Path(res["output"]).resolve()
        _record_last_output(str(resolved))

        added = False
        add_warn = ""
        if add_to_map:
            try:
                host.run("layer.addData", {"path": str(resolved), "name": resolved.stem})
                added = True
            except PluginError as exc:
                add_warn = f"  Map warning: Could not add GeoTIFF automatically ({exc})."

        title = f"Compressed GeoTIFF: {layer_name}"
        lines = [
            title,
            "-" * min(len(title), 60),
            f"  {'Output (temp)' if is_temp else 'Output'}:      {resolved}",
            f"  Codec:         {res['codec']} | Tiled: {'Yes (' + str(res['blocksize']) + 'px)' if res['tiled'] else 'No'}",
            f"  Size:          {_format_savings_line(res)} ({fmt_time(res['elapsed_s'])})",
            f"  Added to map:  {'Yes (' + resolved.stem + ')' if added else 'No'}",
        ]
        if staged:
            lines.append("  Note: Layer had no local disk path exposed and was staged via share.exportRaster.")
        for note in res.get("notes", []):
            lines.append(f"  Note: {note}")
        if add_warn:
            lines.append(add_warn)

        host.notify(f"Compressed {resolved.name} ({res['codec']}, {_format_savings_line(res)})")
        return {
            "ok": True,
            "layer": layer_name,
            "output": str(resolved),
            "temporary": is_temp,
            "staged": staged,
            "added_to_map": added,
            "result": res,
            "report": "\n".join(lines),
        }


def _cmd_inspect_active_raster(req: Request) -> dict[str, Any]:
    with _resolve_active_raster(req, allow_export=False) as (layer_name, src_path, _staged, rinfo, err):
        if err is not None:
            return err

        if src_path is None:
            rinfo = rinfo or {}
            bands = rinfo.get("bands") or []
            title = f"Raster Inspection: {layer_name}"
            lines = [
                title,
                "-" * min(len(title), 60),
                f"  Source:     {rinfo.get('source') or 'in-memory / not exposed by RustGIS'}",
                f"  Dimensions: {rinfo.get('width', '?')} x {rinfo.get('height', '?')} px, "
                f"{len(bands)} band(s), {rinfo.get('dataType', 'unknown')}",
                f"  CRS / ND:   {rinfo.get('crs') or 'None'} | NoData: {rinfo.get('noData')}",
                "  COG check:  Requires a local disk file path. Use File & Batch Tools "
                "or load the GeoTIFF from disk for full IFD/COG inspection.",
            ]
            host.notify(f"Inspected {layer_name} (metadata only — no disk path exposed)")
            return {"ok": True, "found": True, "local": False, "layer": layer_name, "report": "\n".join(lines)}

        info = inspect_raster(str(src_path))
        report = _format_inspect_report(info, f"Raster & COG Inspection: {layer_name}")
        cog_short = "Legacy COG" if info.get("legacy_cog") else ("Valid COG" if info["is_cog"] else "Not a COG")
        host.notify(
            f"{info['file']}: {cog_short} ({info['compression']}, {fmt_bytes(info['size_bytes'])})"
        )
        return {
            "ok": True,
            "found": True,
            "local": True,
            "layer": layer_name,
            "info": info,
            "report": report,
        }


def _cmd_advise_active_raster(req: Request) -> dict[str, Any]:
    with _resolve_active_raster(req, allow_export=True) as (layer_name, src_path, staged, _rinfo, err):
        if err is not None or src_path is None:
            return err or {"ok": False, "report": "No raster layer found."}

        adv = run_codec_advisor(
            str(src_path),
            sample_size=_as_int(req.params.get("sample_size"), 1024, "sample_size"),
            spread=_as_bool(req.params.get("spread"), True),
        )
        report = _format_advisor_report(adv, f"Codec Advisor: {layer_name}")
        if staged:
            report += "\nNote: Layer had no local disk path exposed and was staged via share.exportRaster."
        host.notify(f"Codec Advisor finished for {layer_name} (Auto-route: {adv['recommended_codec']})")
        return {
            "ok": True,
            "layer": layer_name,
            "staged": staged,
            "advisor": adv,
            "report": report,
        }


def _cmd_load_last_output(req: Request) -> dict[str, Any]:
    raw_path = _as_text(req.params.get("path"), "")
    layer_name = _as_text(req.params.get("name"), "")

    if raw_path:
        target = Path(raw_path).expanduser()
        if not target.is_file():
            raise ValueError(f"GeoTIFF file not found: {target}")
    else:
        last = _read_last_output()
        if last is None:
            msg = "No previous Raster Optimizer output found. Run an Optimize/Compress tool or enter a GeoTIFF path."
            host.notify(msg)
            return {"ok": False, "loaded": False, "report": msg}
        target = last

    resolved = target.resolve()
    add_params: dict[str, Any] = {"path": str(resolved)}
    if layer_name:
        add_params["name"] = layer_name
    added = host.run("layer.addData", add_params)
    shown_name = layer_name or resolved.stem
    host.notify(f"Loaded {resolved.name} into RustGIS")
    return {
        "ok": True,
        "loaded": True,
        "path": str(resolved),
        "name": shown_name,
        "result": added,
        "report": f"Loaded {resolved.name} ({resolved}) into the current map as '{shown_name}'.",
    }


# --------------------------------------------------------------------------- dispatch

def handle(req: Request) -> Any:
    """Dispatch RustGIS tool and command requests."""
    if req.kind == "tool":
        if req.id == "optimize-cog":
            return _tool_optimize_cog(req)
        if req.id == "optimize-folder":
            return _tool_optimize_folder(req)
        if req.id == "compress-geotiff":
            return _tool_compress_geotiff(req)
        if req.id == "compress-folder":
            return _tool_compress_folder(req)
        if req.id == "codec-advisor":
            return _tool_codec_advisor(req)
        raise ValueError(f"Raster Optimizer has no tool '{req.id}'")

    if req.id == "optimize-active-cog":
        return _cmd_optimize_active_cog(req)
    if req.id == "compress-active":
        return _cmd_compress_active(req)
    if req.id == "inspect-active-raster":
        return _cmd_inspect_active_raster(req)
    if req.id == "advise-active-raster":
        return _cmd_advise_active_raster(req)
    if req.id == "load-last-output":
        return _cmd_load_last_output(req)
    raise ValueError(f"Raster Optimizer has no command '{req.id}'")


if __name__ == "__main__":
    serve(handle)
