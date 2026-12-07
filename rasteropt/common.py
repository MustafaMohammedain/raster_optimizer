"""Shared helpers for every Raster Optimizer engine.

Pure Python (no GDAL import) so the UI process, the CLI and the GDAL worker
subprocess can all use it:

  * formatting (bytes, durations) and savings maths
  * input collection (folders + wildcard filters)
  * system resource / slow-drive detection, keep-awake
  * the worker <-> server line protocol (``PipeFeedback``)

Protocol lines written by a worker on stdout (one per line)::

    L|text                 log line
    P|percent              progress of the current file / step (0-100)
    F|done|count|index|nm  a new file started (index = input index or empty)
    S|stage                stage label of the current file
    R|{json}               one result row (file result or benchmark row)
    D|ok|count|skipped     batch finished
"""
import ctypes
import fnmatch
import json
import logging
import os
import sys
import time

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

# Debug only: nothing is shown unless the host sets up logging.
_log = logging.getLogger(__name__)

DEFAULT_FILTER = "*.tif;*.tiff;*.img;*.asc;*.jp2;*.vrt"
IF_EXISTS_MODES = ("overwrite", "skip", "rename")

DTYPE_BYTES = {
    "Byte": 1, "Int8": 1, "UInt16": 2, "Int16": 2, "UInt32": 4, "Int32": 4,
    "UInt64": 8, "Int64": 8, "Float16": 2, "Float32": 4, "Float64": 8,
    "CInt16": 4, "CInt32": 8, "CFloat32": 8, "CFloat64": 16,
}


# ── formatting ────────────────────────────────────────────────────────────────
def fmt_bytes(n_bytes):
    """Human-readable byte size (B, KB, MB, GB, TB)."""
    if n_bytes is None:
        return "-"
    v = float(n_bytes)
    sign = "-" if v < 0 else ""
    v = abs(v)
    if v < 1024:
        return "{}{:.0f} B".format(sign, v)
    if v < 1024 ** 2:
        return "{}{:.1f} KB".format(sign, v / 1024.0)
    if v < 1024 ** 3:
        return "{}{:.2f} MB".format(sign, v / 1024.0 ** 2)
    if v < 1024 ** 4:
        return "{}{:.2f} GB".format(sign, v / 1024.0 ** 3)
    return "{}{:.2f} TB".format(sign, v / 1024.0 ** 4)


def fmt_time(seconds):
    s = max(0.0, float(seconds or 0.0))
    if s < 60:
        return "{:.1f} s".format(s)
    m, rem = divmod(int(round(s)), 60)
    if m < 60:
        return "{}m {:02d}s".format(m, rem)
    h, m = divmod(m, 60)
    return "{}h {:02d}m {:02d}s".format(h, m, rem)


def file_size_bytes(path):
    try:
        return os.path.getsize(path)
    except (OSError, TypeError, ValueError):
        return 0


def path_key(path):
    return os.path.normcase(os.path.abspath(path))


def real_path_key(path):
    return os.path.normcase(os.path.realpath(os.path.abspath(path)))


def same_existing_file(p1, p2):
    try:
        return os.path.exists(p1) and os.path.exists(p2) and os.path.samefile(p1, p2)
    except OSError:
        return False


def paths_refer_to_same_file(p1, p2):
    return (
        path_key(p1) == path_key(p2)
        or real_path_key(p1) == real_path_key(p2)
        or same_existing_file(p1, p2)
    )


def compute_savings(original_bytes, final_bytes):
    """Return dict with original/final/saved bytes, reduction_pct, ratio, grew."""
    orig = max(0, int(original_bytes or 0))
    fin = max(0, int(final_bytes or 0))
    saved = orig - fin
    if orig > 0:
        reduction = saved / float(orig) * 100.0
        ratio = fin / float(orig)
    else:
        reduction, ratio = 0.0, 1.0
    return {
        "original_bytes": orig,
        "final_bytes": fin,
        "saved_bytes": saved,
        "reduction_pct": reduction,
        "ratio": ratio,
        "grew": fin > orig > 0,
    }


# ── auto-route ────────────────────────────────────────────────────────────────
def route_codec(dtype_name, band_count, has_color_table=False, nbits=None, alpha_last=False, zstd_ok=True):
    """Codec picked by Auto-route (the same rule in COG, Compress, dry-run and UI):

    palette / 1-bit -> DEFLATE; float -> ZSTD (DEFLATE without ZSTD);
    8-bit RGB, or RGB + alpha band -> JPEG; everything else -> ZSTD / DEFLATE.
    A 4-band raster whose 4th band is not alpha (RGB + NIR, ...) stays lossless."""
    if has_color_table or nbits == 1:
        return "DEFLATE"
    if dtype_name in ("Float16", "Float32", "Float64"):
        return "ZSTD" if zstd_ok else "DEFLATE"
    if dtype_name == "Byte" and (band_count == 3 or (band_count == 4 and alpha_last)):
        return "JPEG"
    return "ZSTD" if zstd_ok else "DEFLATE"


# ── inputs ────────────────────────────────────────────────────────────────────
def split_patterns(patterns):
    if isinstance(patterns, (list, tuple)):
        pats = [str(p).strip() for p in patterns]
    else:
        pats = str(patterns or DEFAULT_FILTER).split(";")
    pats = [p for p in (p.strip() for p in pats) if p]
    return pats or [p for p in DEFAULT_FILTER.split(";") if p]


def _match(name, pats):
    low = name.lower()
    return any(fnmatch.fnmatch(low, p.lower()) for p in pats)


TEMP_MARKERS = (".rc_tmp_", ".ro_tmp_", "~cog_clip_", "~rasteropt_speedtest")


def is_temp_name(name):
    """True for the temporary files the engines write next to their outputs."""
    low = os.path.basename(str(name)).lower()
    return any(m in low for m in TEMP_MARKERS)


def collect_files(folder, patterns=DEFAULT_FILTER, recursive=False):
    """Sorted files in ``folder`` whose name matches one of the wildcards
    (case-insensitive). ``.aux.xml`` / ``.ovr`` side files and the engines'
    temporary files are never returned."""
    pats = split_patterns(patterns)
    hits = []
    skip_ext = (".aux.xml", ".ovr", ".msk")

    def keep(name):
        return _match(name, pats) and not name.lower().endswith(skip_ext) and not is_temp_name(name)

    if recursive:
        for root, dirs, names in os.walk(folder):
            dirs.sort()
            for name in sorted(names):
                if keep(name):
                    hits.append(os.path.normpath(os.path.join(root, name)))
    else:
        try:
            names = sorted(os.listdir(folder))
        except OSError:
            names = []
        for name in names:
            full = os.path.join(folder, name)
            if os.path.isfile(full) and keep(name):
                hits.append(os.path.normpath(full))
    return hits


def own_outputs(paths, suffix):
    """Paths that look like outputs of another path in ``paths``:
    ``<stem><suffix>.tif`` (or ``<stem><suffix>_N.tif`` from rename mode) in
    the same folder as ``<stem>.<any ext>``.  Empty suffix -> nothing."""
    sfx = str(suffix or "")
    if not sfx:
        return set()
    stems = {}
    for p in paths:
        d, name = os.path.split(os.path.normcase(os.path.abspath(p)))
        stems.setdefault(d, set()).add(os.path.splitext(name)[0])
    sfx_l = os.path.normcase(sfx)
    out = set()
    for p in paths:
        d, name = os.path.split(os.path.normcase(os.path.abspath(p)))
        stem, ext = os.path.splitext(name)
        if ext not in (".tif", ".tiff"):
            continue
        cand = stem
        head, sep, tail = cand.rpartition("_")
        if sep and tail.isdigit() and head.endswith(sfx_l):
            cand = head
        if cand.endswith(sfx_l) and len(cand) > len(sfx_l):
            base = cand[: -len(sfx_l)]
            if base in stems.get(d, ()) and base != stem:
                out.add(os.path.normcase(os.path.abspath(p)))
    return out


def gather_inputs(input_files, input_folders, patterns, recursive, exclude_suffix=None, excluded=None):
    """De-duplicated ordered list of input paths from files + folders.

    Files found by a folder scan whose name is ``<other input stem> +
    exclude_suffix`` (an earlier output of this tool) are left out and
    appended to ``excluded`` (a list) when given.  Files added one by one are
    always kept."""
    out, seen = [], set()
    for p in input_files or []:
        if not p:
            continue
        n = os.path.normpath(p)
        k = os.path.normcase(n)
        if k not in seen:
            seen.add(k)
            out.append(n)
    scanned = []
    for folder in input_folders or []:
        if not folder or not os.path.isdir(folder):
            continue
        for fp in collect_files(folder, patterns, recursive):
            k = os.path.normcase(fp)
            if k not in seen:
                seen.add(k)
                scanned.append(fp)
    drop = own_outputs(out + scanned, exclude_suffix) if exclude_suffix else set()
    for fp in scanned:
        if os.path.normcase(os.path.abspath(fp)) in drop:
            if excluded is not None:
                excluded.append(fp)
            continue
        out.append(fp)
    return out


# ── system ────────────────────────────────────────────────────────────────────
def keep_system_awake():
    """Ask Windows not to idle-sleep while this process runs (no admin rights,
    no power-plan change; ends when the process exits)."""
    if os.name != "nt":
        return False
    try:
        es_continuous, es_system_required = 0x80000000, 0x00000001
        return bool(ctypes.windll.kernel32.SetThreadExecutionState(es_continuous | es_system_required))
    except Exception:
        return False


def detect_system_resources():
    """Return ``(cpu_count, total_mb, avail_mb)``; RAM values may be None."""
    cpus = os.cpu_count() or 4
    try:
        import psutil
        vm = psutil.virtual_memory()
        return cpus, int(vm.total / 1048576), int(vm.available / 1048576)
    except Exception as exc:
        _log.debug('psutil RAM probe failed: %s', exc)
    if os.name == "nt":
        try:
            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]
            st = MEMORYSTATUSEX()
            st.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
                return cpus, int(st.ullTotalPhys / 1048576), int(st.ullAvailPhys / 1048576)
        except Exception as exc:
            _log.debug('Windows RAM probe failed: %s', exc)
    try:
        page = os.sysconf("SC_PAGE_SIZE")
        return cpus, int(page * os.sysconf("SC_PHYS_PAGES") / 1048576), int(page * os.sysconf("SC_AVPHYS_PAGES") / 1048576)
    except (ValueError, OSError, AttributeError):
        pass
    return cpus, None, None


def drive_kind(path):
    """'hdd', 'network', 'ssd' or '?' for the drive holding ``path``.

    Uses the Windows storage *seek penalty* query: no admin rights and no
    PowerShell needed.  Unknown drives are reported as '?'."""
    if os.name != "nt" or not path:
        return "?"
    from ctypes import wintypes
    full = os.path.abspath(path)
    drive = os.path.splitdrive(full)[0]
    if not drive:
        return "?"
    if drive.startswith("\\\\"):
        return "network"
    k32 = ctypes.windll.kernel32
    k32.CreateFileW.restype = wintypes.HANDLE
    try:
        if k32.GetDriveTypeW(drive + "\\") == 4:  # DRIVE_REMOTE
            return "network"
        h = k32.CreateFileW("\\\\.\\" + drive, 0, 3, None, 3, 0, None)
        if h in (None, wintypes.HANDLE(-1).value):
            return "?"
        try:
            query = (ctypes.c_ulong * 3)(7, 0, 0)  # StorageDeviceSeekPenaltyProperty
            desc = (ctypes.c_ubyte * 12)()
            got = wintypes.DWORD()
            if k32.DeviceIoControl(h, 0x2D1400, ctypes.byref(query), ctypes.sizeof(query),
                                   ctypes.byref(desc), ctypes.sizeof(desc),
                                   ctypes.byref(got), None) and got.value >= 9:
                return "hdd" if desc[8] else "ssd"
        finally:
            k32.CloseHandle(h)
    except Exception:
        return "?"
    return "?"


def detect_slow_drives(paths):
    """``{drive: 'hdd' | 'network'}`` for drives that suffer from parallel I/O."""
    out, seen = {}, set()
    for p in paths:
        if not p:
            continue
        drive = os.path.splitdrive(os.path.abspath(p))[0]
        if not drive or drive.upper() in seen:
            continue
        seen.add(drive.upper())
        kind = drive_kind(p)
        if kind in ("hdd", "network"):
            out[drive.upper() if len(drive) == 2 else drive] = kind
    return out


def reconfigure_utf8():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception as exc:
            _log.debug('stream not switched to UTF-8: %s', exc)


# ── worker -> server feedback protocol ────────────────────────────────────────
class PipeFeedback:
    """Emits the tagged stdout protocol plus an optional log and stream file.

    Offers both naming styles used by the ported engines
    (``pushInfo/setProgress/...`` from COG Studio and
    ``push_info/set_progress/...`` from Raster Compressor).

    A lost pipe (the UI server closed or was killed) is not fatal: the
    batch continues and the log / stream file keep the record, so a
    restarted server can reattach to the running worker."""

    OK_STATUSES = ("OK", "SKIPPED", "SKIPPED_LARGER")

    def __init__(self, cancel_file=None, log_file=None, stream_file=None):
        self.cancel_file = cancel_file
        self._canceled = False
        self._last_check = 0.0
        self._last_pct = -1
        self._stage = None
        self._pipe_ok = True
        self.failed = 0                 # file rows whose status is an error
        self._log = self._open(log_file)
        self._stream = self._open(stream_file)

    @staticmethod
    def _open(path):
        if not path:
            return None
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            return open(path, "a", encoding="utf-8", buffering=1)
        except OSError:
            return None

    def _emit(self, line):
        if self._stream is not None:
            try:
                self._stream.write(line + "\n")
            except (OSError, ValueError):
                self._stream = None
        if not self._pipe_ok:
            return
        try:
            sys.stdout.write(line + "\n")
            sys.stdout.flush()
        except (OSError, ValueError, AttributeError):
            self._pipe_ok = False
            self._write_log("(Raster Optimizer window/server is gone - work continues, "
                            "progress is logged here only)")

    def _write_log(self, text):
        if self._log is None:
            return
        try:
            self._log.write(time.strftime("%Y-%m-%d %H:%M:%S  ") + text + "\n")
        except (OSError, ValueError):
            self._log = None

    def push_info(self, text):
        for line in str(text).splitlines() or [""]:
            self._write_log(line)
            self._emit("L|" + line)

    def set_progress(self, pct):
        try:
            pct = max(0, min(100, int(pct)))
        except (TypeError, ValueError):
            return
        if pct != self._last_pct:
            self._last_pct = pct
            self._emit("P|{}".format(pct))

    def set_file(self, done_count, total_count, name="", index=None):
        self._last_pct = -1
        self._stage = None
        self._emit("F|{}|{}|{}|{}".format(done_count, total_count, "" if index is None else index, name))

    def set_stage(self, text):
        if text != self._stage:
            self._stage = text
            self._emit("S|" + str(text))

    def file_result(self, result):
        if isinstance(result, dict) and "status" in result and result.get("status") not in self.OK_STATUSES:
            self.failed += 1
        self._emit("R|" + json.dumps(result, default=str))

    def done(self, ok, count, skipped=0):
        self._write_log("BATCH END: {} of {} file(s) done, {} skipped, {} failed".format(
            ok, count, skipped, self.failed))
        self._emit("D|{}|{}|{}|{}".format(ok, count, skipped, self.failed))

    def is_canceled(self):
        if not self._canceled and self.cancel_file:
            now = time.time()
            if now - self._last_check > 0.2:
                self._last_check = now
                self._canceled = os.path.exists(self.cancel_file)
        return self._canceled

    def close(self):
        for fh in (self._log, self._stream):
            if fh is not None:
                try:
                    fh.close()
                except OSError:
                    pass

    # COG Studio naming
    pushInfo = push_info
    setProgress = set_progress
    setFile = set_file
    setStage = set_stage
    fileResult = file_result
    isCanceled = is_canceled


class BufferedFeedback:
    """Per-file buffer used when several small files run at the same time:
    the log of one file is written as one block when that file finishes."""

    def __init__(self, parent):
        self.parent = parent
        self._lines = []

    def push_info(self, text):
        self._lines.extend(str(text).splitlines() or [""])

    def set_progress(self, pct):
        pass

    def set_stage(self, text):
        pass

    def is_canceled(self):
        return self.parent.is_canceled()

    def flush_to(self, target):
        for line in self._lines:
            target.push_info(line)
        self._lines = []

    pushInfo = push_info
    setProgress = set_progress
    setStage = set_stage
    isCanceled = is_canceled
