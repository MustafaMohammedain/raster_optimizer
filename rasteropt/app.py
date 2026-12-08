"""Local HTTP server + Microsoft Edge app window for Raster Optimizer.

Standalone desktop-web architecture:
  * runs in any plain Python 3.8+ (no GDAL needed in the UI process);
  * opens a dedicated Edge / Chrome ``--app=`` window (restoring its size and
    position), or the default browser;
  * native Windows file / folder dialogs on a dedicated Tk thread;
  * all GDAL work (optimize batches, inspection, thumbnails, benchmarks) runs
    in the detected engine Python (OSGeo4W, QGIS, Conda or a GDAL wheel);
  * a batch survives the window and even the server: a restarted server
    reattaches to the still-running worker through its stream file;
  * exits on its own when the window is closed and nothing is running.
"""
import json
import mimetypes
import os
import queue
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import APP_TITLE, __version__, engine
from .common import CREATE_NO_WINDOW, DEFAULT_FILTER, file_size_bytes, fmt_time, gather_inputs

HERE = Path(__file__).resolve().parent
WEB = HERE / "web"

DATA_DIR = os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"), APP_TITLE)
SETTINGS_FILE = os.path.join(DATA_DIR, "settings.json")
LOCK_FILE = os.path.join(DATA_DIR, "server.json")
JOB_FILE = os.path.join(DATA_DIR, "running_job.json")
JOB_LOG_DIR = os.path.join(DATA_DIR, "logs")
EVENT_LOG = os.path.join(DATA_DIR, "events.log")

DEFAULT_PORT = 8771
JOB_LOG_KEEP = 100
EVENT_LOG_MAX = 1 << 20
# The server stops when its window is closed. Without any sign of the window it stops only after
# IDLE_EXIT_S, and a pause longer than SLEEP_GAP_S in its own clock (the PC slept, or Windows
# suspended the process) does not count as silence. Both can be lowered for tests.
IDLE_EXIT_S = float(os.environ.get("RO_IDLE_EXIT_S") or 2 * 3600)
SLEEP_GAP_S = float(os.environ.get("RO_SLEEP_GAP_S") or 60)
UNSEEN_KEEP_S = 24 * 3600
BYE_GRACE_S = 3
NOTIFY_MIN_S = 20

MODES = {
    "cog": dict(label="COG", compressions=("LZW", "DEFLATE", "ZSTD", "JPEG", "WEBP", "LERC", "LERC_DEFLATE", "LERC_ZSTD"), suffix="_COG"),
    "compress": dict(label="GeoTIFF", compressions=("DEFLATE", "ZSTD", "LZW", "JPEG", "WEBP", "LERC", "LERC_DEFLATE", "LERC_ZSTD"), suffix="_compressed"),
}

# the interface script comes in parts (web/js/NN-name.js), loaded in order by index.html
JS_PARTS = sorted("js/" + p.name for p in (WEB / "js").glob("*.js"))
STATIC = {"app.css", "icon.svg", "fonts/outfit.woff", "fonts/geistmono.woff2", *JS_PARTS}


def _build_id():
    files = [HERE / "app.py", *sorted(HERE.glob("cog*.py")), HERE / "compress.py", HERE / "bench.py",
             WEB / "index.html", WEB / "app.css", *(WEB / p for p in JS_PARTS)]
    return "{}-{}".format(__version__, int(max(p.stat().st_mtime for p in files if p.exists())))


BUILD = _build_id()

HELP_TEXT = """Raster Optimizer makes heavy rasters fast and compact, and checks every file it writes.

THE WORK SCREEN  (Optimize and Compress)
  Left: the raster table. Each row shows a raster, its size and type, the
  output plan (codec and estimated size) and, after a batch, what happened.
  Under it, the summary: input, estimated output, saving and disk budget.
  Right: Configure. Output & Run first (where and how files are saved), then
  a preset or Auto-route, then compression, tiling and overviews, and
  transforms (Optimize only).
  Bottom: the batch bar: where the files go, any warnings, and the Run button.
  Add rasters with Add files, Add folder or Paste paths (Ctrl+V), or drop
  them anywhere in the window.

OPTIMIZE  (Create Cloud Optimized GeoTIFF)
  Writes Cloud Optimized GeoTIFFs (COGs): internal tiles, overview pyramids
  and the byte layout that cloud range requests need (QGIS, ArcGIS Pro,
  GeoServer, S3/Azure, web maps). Optional transforms: resample the pixel
  size, clip to polygons (KML/KMZ/GPKG/SHP/GeoJSON/GML, optional SQL
  filter) and mask black borders. Supports DEFLATE, ZSTD, LZW, JPEG, WebP,
  and LERC / LERC_DEFLATE / LERC_ZSTD (with MAX_Z_ERROR for DEMs and
  scientific grids). Auto-route picks a codec per raster, so orthophotos,
  DEMs and thematic maps can share one batch.

COMPRESS  (Compress GeoTIFF)
  Shrinks GeoTIFFs with exact control over the DEFLATE level (1-9), the ZSTD
  level (1-22), JPEG/WebP quality, LERC max error (MAX_Z_ERROR, 0 =
  lossless) and the TIFF predictor, with optional tiles and overviews.

INSPECT  (Raster Properties & COG Audit)
  Coordinate system, extents, pixel size, ground area, storage, bands, GIS
  health notes, metadata and WKT, band statistics and histograms on demand,
  a quick-look preview, and the COG check.

ADVISOR  (Codec Advisor & Read Speed)
  Codec Advisor: tries every suitable codec and level on sample windows of a
  raster and reports size, speed and fidelity (PSNR, or the largest error).
  Apply sends the result to Optimize or Compress.
  Read Speed: converts strips of a large raster with different GDAL cache and
  thread settings and times them on this PC.

SAFETY
  Each output is written to a temporary file, checked against the source
  (size, bands, data type, georeferencing, NoData) and only then moved into
  place, so a cancel or an error never destroys an existing output. Inputs
  are never overwritten, and folder scans skip earlier outputs of the tool.
  A 4th band counts as transparency only when it is marked as alpha.

SETTINGS AND GDAL
  Settings (gear icon): CPU cores, parallel files, GDAL RAM cache, sparse
  empty tiles, BigTIFF, keeping the original when the output is larger
  (Compress), and the alert when a batch finishes. "Param help" shows a ?
  badge next to each setting. Choose or install a GDAL environment with the
  GDAL button in the top bar.
"""

USAGE = """Raster Optimizer {version}

  python -m rasteropt                  open the app in an Edge / Chrome app window
  python -m rasteropt FILE_OR_FOLDER   open the app with these rasters in the list
  python -m rasteropt --no-browser     start the local server only and print its address
  python -m rasteropt --port N         listen on port N (default {port}; 0 = any free port)
  python -m rasteropt --cli --help     batch tools without the app: cog, compress, inspect, bench
"""

STATE = None
TOKEN = secrets.token_urlsafe(18)
PORT = 0
SERVER = None
_SETTINGS_LOCK = threading.Lock()
_DIALOG_LOCK = threading.Lock()
_DIALOG_Q = None


class AppError(Exception):
    pass


# ── logging / settings ────────────────────────────────────────────────────────
def log(text):
    if sys.stdout is not None:
        try:
            print(text, flush=True)
        except Exception:
            pass


def event_log(text):
    log(text)
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        if os.path.exists(EVENT_LOG) and os.path.getsize(EVENT_LOG) > EVENT_LOG_MAX:
            with open(EVENT_LOG, "r", encoding="utf-8", errors="replace") as fh:
                keep = fh.read()[-EVENT_LOG_MAX // 2:]
            with open(EVENT_LOG, "w", encoding="utf-8") as fh:
                fh.write(keep[keep.find("\n") + 1:])
        with open(EVENT_LOG, "a", encoding="utf-8") as fh:
            fh.write(time.strftime("%Y-%m-%d %H:%M:%S  ") + text + "\n")
    except OSError:
        pass


def load_settings():
    try:
        with open(SETTINGS_FILE, "r", encoding="utf-8") as fh:
            data = json.load(fh)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_settings(data):
    with _SETTINGS_LOCK:
        try:
            os.makedirs(DATA_DIR, exist_ok=True)
            tmp = "{}.{}.tmp".format(SETTINGS_FILE, os.getpid())
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=2)
            os.replace(tmp, SETTINGS_FILE)
        except OSError:
            pass


# ── native dialogs on one Tk thread ───────────────────────────────────────────
def _dialog_loop(q):
    while True:
        fn, done = q.get()
        try:
            import tkinter as tk
            root = tk.Tk()
            root.withdraw()
            try:
                root.attributes("-topmost", True)
                root.update()
                res = fn(root)
            finally:
                root.destroy()
            done.put((True, res))
        except Exception as exc:
            done.put((False, exc))


def _tk_dialog(fn):
    global _DIALOG_Q
    with _DIALOG_LOCK:
        if _DIALOG_Q is None:
            _DIALOG_Q = queue.Queue()
            threading.Thread(target=_dialog_loop, args=(_DIALOG_Q,), daemon=True).start()
        done = queue.Queue(maxsize=1)
        _DIALOG_Q.put((fn, done))
        ok, val = done.get()
        if not ok:
            raise val
        return val


def _has_tk():
    import importlib.util
    return importlib.util.find_spec("tkinter") is not None


# ── finish notification ───────────────────────────────────────────────────────
TOAST_PS = r"""
$ErrorActionPreference = 'Stop'
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null
[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] > $null
$e = [Security.SecurityElement]
$x = New-Object Windows.Data.Xml.Dom.XmlDocument
$x.LoadXml('<toast><visual><binding template="ToastGeneric"><text>' + $e::Escape($env:RO_TITLE) +
           '</text><text>' + $e::Escape($env:RO_BODY) + '</text></binding></visual><audio silent="true"/></toast>')
$app = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show(
    [Windows.UI.Notifications.ToastNotification]::new($x))
"""


def notify_finished(mode, state, summary, elapsed):
    if mode == "off":
        return
    ok = state == "done"
    title = "{} - {}".format(APP_TITLE, {"done": "batch finished", "failed": "batch failed",
                                         "partial": "batch finished with errors",
                                         "stopped": "batch stopped"}.get(state, state))
    body = "{}  ({})".format(summary or title, fmt_time(elapsed))

    def sound():
        try:
            import winsound
            winsound.MessageBeep(winsound.MB_ICONASTERISK if ok else winsound.MB_ICONHAND)
        except Exception:
            pass

    def show_toast():
        if os.name != "nt":
            return False
        env = dict(os.environ, RO_TITLE=title, RO_BODY=body)
        try:
            res = subprocess.run(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", TOAST_PS],
                env=env, capture_output=True, timeout=30, stdin=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW)
            return res.returncode == 0
        except Exception:
            return False

    def work():
        if mode == "both":
            sound()
            show_toast()
        elif mode == "toast":
            if not show_toast():
                sound()
        elif mode == "beep":
            sound()

    threading.Thread(target=work, daemon=True).start()


# ── worker processes that outlive a server (reattach) ────────────────────────
_K32 = None


def _k32():
    global _K32
    if _K32 is None:
        import ctypes
        from ctypes import wintypes
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.OpenProcess.restype = wintypes.HANDLE
        k.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        k.CloseHandle.argtypes = (wintypes.HANDLE,)
        k.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        k.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
        k.GetProcessTimes.argtypes = (wintypes.HANDLE,) + (ctypes.POINTER(wintypes.FILETIME),) * 4
        _K32 = k
    return _K32


def proc_started(pid):
    """Creation time of a running process (None if not running) - stored with
    the PID so a recycled PID is not mistaken for our worker."""
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes
        k = _k32()
        h = k.OpenProcess(0x1000, False, int(pid))
        if not h:
            return None
        try:
            code = wintypes.DWORD()
            if not k.GetExitCodeProcess(h, ctypes.byref(code)) or code.value != 259:
                return None
            t = [wintypes.FILETIME() for _ in range(4)]
            if not k.GetProcessTimes(h, *[ctypes.byref(x) for x in t]):
                return None
            return (t[0].dwHighDateTime << 32) | t[0].dwLowDateTime
        finally:
            k.CloseHandle(h)
    except Exception:
        return None


class AttachedProc:
    """The parts of Popen that Job uses, for a worker started by an earlier server."""

    def __init__(self, pid):
        self.pid = int(pid)
        self._h = _k32().OpenProcess(0x00100000 | 0x1000, False, self.pid)

    def poll(self):
        import ctypes
        from ctypes import wintypes
        if not self._h:
            return 1
        if _k32().WaitForSingleObject(self._h, 0) != 0:
            return None
        code = wintypes.DWORD()
        _k32().GetExitCodeProcess(self._h, ctypes.byref(code))
        return code.value

    def kill(self):
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(self.pid)], stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW, timeout=15)


# ── jobs ──────────────────────────────────────────────────────────────────────
class Job:
    """One optimize batch or benchmark running in the engine subprocess."""

    def __init__(self, eng, cfg, kind="batch"):
        self._init_state(cfg, kind)
        self.log_file = None
        try:
            os.makedirs(JOB_LOG_DIR, exist_ok=True)
            self.log_file = os.path.join(JOB_LOG_DIR, time.strftime(
                ("bench_" if kind == "bench" else "batch_") + "%Y%m%d_%H%M%S.log"))
            self._prune_logs()
        except OSError:
            self.log_file = None
        self._tmp_dir = tempfile.mkdtemp(prefix="rasteropt_job_")
        self.cancel_file = os.path.join(self._tmp_dir, "cancel")
        self.stream_file = os.path.join(self._tmp_dir, "stream.txt")
        worker_cfg = dict(cfg, cancel_file=self.cancel_file, log_file=self.log_file, stream_file=self.stream_file)
        cfg_path = os.path.join(self._tmp_dir, "config.json")
        with open(cfg_path, "w", encoding="utf-8") as fh:
            json.dump(worker_cfg, fh)
        cmd, env = engine.worker_cmd(eng, "--worker", cfg_path)
        self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                     stdin=subprocess.DEVNULL, env=env, creationflags=CREATE_NO_WINDOW)
        if kind == "batch":
            self._save_record()
        threading.Thread(target=self._reader, daemon=True).start()
        event_log("{} started (worker PID {}), log: {}".format(kind.capitalize(), self.proc.pid, self.log_file))

    def _init_state(self, cfg, kind, started=None):
        self.kind = kind
        self.mode = cfg.get("mode") or ("bench" if kind == "bench" else "cog")
        self.inputs = list(cfg.get("input_files") or [])
        self.lines, self.results = [], []
        self.pct = 0
        self.file_idx = self.file_count = 0
        self.file_name, self.file_input_index = "", None
        self.stage = ""
        self.state = "running"        # running | cancelling | killed | done | partial | failed | stopped
        self.summary = ""
        self.rc = None
        self.started = started or time.time()
        self.ended = None
        self.lock = threading.Lock()
        self.notify = cfg.get("notify") or "off"
        self.seen_end = False
        self.window_closed = False
        self._tmp_dir = None

    @classmethod
    def reattach(cls, rec):
        self = cls.__new__(cls)
        self._init_state(dict(mode=rec.get("mode"), notify=rec.get("notify"),
                              input_files=rec.get("inputs")), "batch", rec.get("started"))
        self.log_file = rec.get("log_file") or ""
        self.cancel_file = rec["cancel_file"]
        self.stream_file = rec["stream_file"]
        self._tmp_dir = os.path.dirname(self.stream_file)
        alive = rec.get("created") is not None and proc_started(rec["pid"]) == rec["created"]
        self.proc = AttachedProc(rec["pid"]) if alive else None
        if alive and os.path.exists(self.cancel_file):
            self.state = "cancelling"
        self.lines.append(">>> Reattached to a batch {} an earlier Raster Optimizer session (worker PID {}).".format(
            "still running from" if alive else "that finished after", rec["pid"]))
        threading.Thread(target=self._tail, daemon=True).start()
        return self

    def _save_record(self):
        rec = dict(pid=self.proc.pid, created=proc_started(self.proc.pid), started=self.started,
                   mode=self.mode, notify=self.notify, log_file=self.log_file, inputs=self.inputs[:2000],
                   cancel_file=self.cancel_file, stream_file=self.stream_file)
        try:
            os.makedirs(DATA_DIR, exist_ok=True)
            with open(JOB_FILE, "w", encoding="utf-8") as fh:
                json.dump(rec, fh)
        except OSError:
            pass

    @staticmethod
    def _prune_logs():
        try:
            for prefix in ("batch_", "bench_"):
                old = sorted(f for f in os.listdir(JOB_LOG_DIR) if f.startswith(prefix))
                for f in old[:-JOB_LOG_KEEP]:
                    os.remove(os.path.join(JOB_LOG_DIR, f))
        except OSError:
            pass

    def _reader(self):
        try:
            for raw in self.proc.stdout:
                self._handle(raw.decode("utf-8", "replace").rstrip("\r\n"))
        finally:
            try:
                self.proc.stdout.close()
            except Exception:
                pass
        self._finish(self.proc.wait())

    def _tail(self):
        buf = b""
        try:
            fh = open(self.stream_file, "rb")
        except OSError:
            fh = None
        while True:
            ended = self.proc is None or self.proc.poll() is not None
            chunk = fh.read() if fh else b""
            if chunk:
                buf += chunk
                *full, buf = buf.split(b"\n")
                for raw in full:
                    self._handle(raw.decode("utf-8", "replace").rstrip("\r"))
            elif ended:
                break
            else:
                time.sleep(0.5)
        if fh:
            fh.close()
        if buf:
            self._handle(buf.decode("utf-8", "replace").rstrip("\r"))
        if self.proc is not None:
            self._finish(self.proc.poll())
        else:
            if not self.summary:
                with self.lock:
                    self.lines.append(">>> The worker ended before finishing the batch (killed or crashed).")
            self._finish(0 if self.summary else 1, notify=False)

    def _finish(self, rc, notify=True):
        with self.lock:
            self.rc = rc
            self.ended = time.time()
            if self.state in ("cancelling", "killed"):
                self.state = "stopped"
            else:
                # worker exit codes: 0 all done, 3 done but some files failed
                self.state = "done" if rc == 0 else "partial" if rc == 3 else "failed"
            state, summary = self.state, self.summary
        note = "Worker exited with code {} - {} {}{}".format(rc, self.kind, state, (": " + summary) if summary else "")
        event_log(note)
        if self.log_file:
            try:
                with open(self.log_file, "a", encoding="utf-8") as fh:
                    fh.write(time.strftime("%Y-%m-%d %H:%M:%S  ") + note + "\n")
            except OSError:
                pass
        if self.kind == "batch":
            try:
                os.remove(JOB_FILE)
            except OSError:
                pass
        if notify and self.kind == "batch" and self.notify != "off" and self.ended - self.started >= NOTIFY_MIN_S:
            notify_finished(self.notify, state, summary, self.ended - self.started)
        if self._tmp_dir:
            shutil.rmtree(self._tmp_dir, ignore_errors=True)

    def _handle(self, line):
        tag, _, rest = line.partition("|")
        with self.lock:
            if tag == "L":
                self.lines.append(rest)
            elif tag == "P":
                try:
                    self.pct = int(rest)
                except ValueError:
                    pass
            elif tag == "F":
                parts = rest.split("|", 3)
                try:
                    self.file_idx, self.file_count = int(parts[0]), int(parts[1])
                except (ValueError, IndexError):
                    pass
                self.file_input_index = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else None
                self.file_name = parts[3] if len(parts) > 3 else ""
                self.pct = 0
                self.stage = ""
            elif tag == "S":
                self.stage = rest
            elif tag == "R":
                try:
                    self.results.append(json.loads(rest))
                except ValueError:
                    pass
            elif tag == "D":
                parts = rest.split("|")
                verb = {"cog": "converted", "compress": "compressed"}.get(self.mode, "measured")
                if self.kind == "bench":
                    self.summary = "{} measurement(s) done".format(parts[0])
                else:
                    self.summary = "{} of {} {} {}".format(parts[0], parts[1], "file" if parts[1] == "1" else "files", verb)
                    if len(parts) > 2 and parts[2] not in ("", "0"):
                        self.summary += ", {} skipped".format(parts[2])
                    if len(parts) > 3 and parts[3] not in ("", "0"):
                        self.summary += ", {} failed".format(parts[3])
            elif line:
                self.lines.append(line)

    def cancel(self):
        with self.lock:
            if self.state == "running":
                try:
                    open(self.cancel_file, "w").close()
                except OSError:
                    pass
                self.state = "cancelling"
                self.lines.append(">>> Cancel requested - stopping after the current GDAL step...")
            elif self.state == "cancelling":
                self.state = "killed"
                self.lines.append(">>> Force-stopped. The file being written is incomplete.")
                self.kill()

    def kill(self):
        if self.proc is None:
            return
        try:
            if os.name == "nt":
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(self.proc.pid)], stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW, timeout=15)
            else:
                self.proc.kill()
        except Exception:
            try:
                self.proc.kill()
            except Exception:
                pass

    @property
    def active(self):
        return self.rc is None

    def snapshot(self, since):
        with self.lock:
            now = time.time()
            return dict(kind=self.kind, mode=self.mode, state=self.state, pct=self.pct,
                        file_idx=self.file_idx, file_count=self.file_count, file_name=self.file_name,
                        file_input_index=self.file_input_index, stage=self.stage,
                        results=list(self.results), summary=self.summary, rc=self.rc,
                        started=self.started, elapsed=(self.ended or now) - self.started,
                        log_file=self.log_file, inputs=self.inputs if since == 0 else None,
                        lines=self.lines[since:], line_count=len(self.lines))


# ── GDAL engine / dependencies manager ────────────────────────────────────────
class DepsManager:
    def __init__(self, app_state):
        self.app = app_state
        self.cands = []
        self.busy = ""
        self.log = []
        self.scanned = False
        self.lock = threading.Lock()

    def _log(self, text):
        with self.lock:
            self.log.extend(str(text).rstrip("\n").splitlines() or [""])

    def _bg(self, label, func):
        with self.lock:
            if self.busy:
                raise AppError("Busy: " + self.busy)
            self.busy = label

        def target():
            try:
                func()
            except Exception as exc:
                self._log("ERROR: {}".format(exc))
            finally:
                with self.lock:
                    self.busy = ""

        threading.Thread(target=target, daemon=True).start()

    def public(self):
        out = []
        cur = engine.norm_path(self.app.engine["python"]) if self.app.engine else None
        for i, c in enumerate(self.cands):
            info = c.get("info") or {}
            out.append(dict(index=i, kind=c["kind"], python=c["python"], version=info.get("version"),
                            gdal=info.get("gdal"), cog=bool(info.get("cog")), zstd=bool(info.get("zstd")),
                            webp=bool(info.get("webp")),
                            lerc=bool(info.get("lerc")),
                            lerc_deflate=bool(info.get("lerc_deflate", info.get("lerc"))),
                            lerc_zstd=bool(info.get("lerc_zstd", info.get("lerc") and info.get("zstd"))),
                            cog_lerc=bool(info.get("cog_lerc", info.get("cog") and info.get("lerc"))),
                            cog_lerc_deflate=bool(info.get("cog_lerc_deflate", info.get("cog") and info.get("lerc"))),
                            cog_lerc_zstd=bool(info.get("cog_lerc_zstd", info.get("cog") and info.get("lerc") and info.get("zstd"))),
                            validator=bool(info.get("validator")), numpy=bool(info.get("numpy")),
                            psutil=info.get("psutil"), pip=bool(info.get("pip")),
                            error=info.get("error") or info.get("gdal_error"), ok=engine.candidate_ok(c),
                            current=cur is not None and engine.norm_path(c["python"]) == cur))
        return out

    def scan(self, extra=None):
        def work():
            self._log("Scanning for Python / GDAL installations...")
            cands = engine.discover_candidates()
            keys = {engine.norm_path(c["python"]) for c in cands}
            for c in [c for c in self.cands if c.get("manual")] + list(extra or []):
                if engine.norm_path(c["python"]) not in keys:
                    cands.append(dict(c))
                    keys.add(engine.norm_path(c["python"]))
            with ThreadPoolExecutor(max_workers=4) as ex:
                cands = list(ex.map(engine.probe_candidate, cands))
            self.cands = cands
            self.scanned = True
            n_ok = sum(1 for c in cands if engine.candidate_ok(c))
            self._log("Found {} interpreter(s), {} with a usable GDAL.".format(len(cands), n_ok))
            if not self.app.engine and n_ok:
                self.app.set_engine(next(c for c in cands if engine.candidate_ok(c)))

        self._bg("Scanning", work)

    def add_python(self, path):
        path = os.path.normpath(engine.console_python(path))
        if not os.path.isfile(path):
            raise AppError("Not a file: " + path)
        cand = dict(python=path, kind="python", manual=True)
        bat = os.path.join(os.path.dirname(path), "o4w_env.bat")
        if os.path.isfile(bat):
            cand.update(kind="osgeo4w", bat=bat)
        elif os.path.isdir(os.path.join(os.path.dirname(path), "conda-meta")):
            cand.update(kind="conda", root=os.path.dirname(path))
        self.scan(extra=[cand])

    def _get(self, index):
        try:
            return self.cands[int(index)]
        except (IndexError, ValueError, TypeError):
            raise AppError("Unknown interpreter.")

    def use(self, index):
        c = self._get(index)
        if not engine.candidate_ok(c):
            raise AppError("That interpreter does not have a usable GDAL.")
        self.app.set_engine(c)
        self._log("Engine selected: {}  (GDAL {})".format(c["python"], c["info"]["gdal"]))

    def _pip(self, cand, args):
        cmd = [cand["python"], "-m", "pip", "install", "--upgrade", "--disable-pip-version-check"]
        if not (cand.get("info") or {}).get("site_writable", True):
            cmd.append("--user")
        cmd += args
        self._log("> " + " ".join(cmd))
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=cand.get("env"),
                                creationflags=CREATE_NO_WINDOW)
        for raw in proc.stdout:
            self._log(raw.decode("utf-8", "replace"))
        rc = proc.wait()
        self._log("pip finished with exit code {}".format(rc))
        return rc

    def install_gdal(self, index):
        c = self._get(index)
        info = c.get("info") or {}
        if c["kind"] != "python" or not info.get("pip"):
            raise AppError("GDAL wheels can be pip-installed only into a plain Python with pip.")

        def work():
            self._log("Looking up GDAL wheel for {} / {} ...".format(info["tag"], info["plat"]))
            url, rel = engine.find_gdal_wheel_url(info["tag"], info["plat"])
            if not url:
                raise AppError("No GDAL wheel for {} {} in release {}. Use OSGeo4W or QGIS instead.".format(
                    info["tag"], info["plat"], rel))
            self._log("Release {}: {}".format(rel, url.rsplit("/", 1)[-1]))
            self._pip(c, [url])
            self._rescan_inline()

        self._bg("Installing GDAL", work)

    def install_pkg(self, index, pkg):
        if pkg not in ("psutil", "numpy"):
            raise AppError("Unknown package.")
        c = self._get(index)
        if not (c.get("info") or {}).get("pip"):
            raise AppError("This interpreter has no pip.")
        self._bg("Installing " + pkg, lambda: (self._pip(c, [pkg]), self._rescan_inline()))

    def _rescan_inline(self):
        self.cands = [engine.probe_candidate(c) for c in self.cands]
        self._log("Re-checked {} interpreter(s).".format(len(self.cands)))
        if self.app.engine:
            for c in self.cands:
                if engine.norm_path(c["python"]) == engine.norm_path(self.app.engine["python"]):
                    self.app.set_engine(c if engine.candidate_ok(c) else None)


# ── application state ─────────────────────────────────────────────────────────
class AppState:
    def __init__(self, initial_paths=None):
        self.settings = load_settings()
        self.engine = None
        self.engine_checked = False
        self.bench = None
        self.deps = DepsManager(self)
        self.last_ping = time.time()
        self.seen_page = False
        self.pending_paths = [os.path.normpath(p) for p in (initial_paths or []) if os.path.exists(p)]
        self.job = self._reattach()
        threading.Thread(target=self._init_engine, daemon=True).start()

    @staticmethod
    def _reattach():
        try:
            with open(JOB_FILE, "r", encoding="utf-8") as fh:
                rec = json.load(fh)
            if not os.path.isfile(rec["stream_file"]):
                raise ValueError("stream file gone")
            job = Job.reattach(rec)
        except (OSError, ValueError, KeyError, TypeError):
            try:
                os.remove(JOB_FILE)
            except OSError:
                pass
            return None
        event_log("Reattached to batch of worker PID {} ({})".format(rec["pid"], "running" if job.proc else "ended"))
        return job

    def _init_engine(self):
        try:
            best = engine.find_best_engine(self.settings.get("engine"))
            if best:
                self.set_engine(best)
        finally:
            self.engine_checked = True

    def set_engine(self, cand):
        self.engine = cand
        if cand:
            self.settings["engine"] = {k: cand[k] for k in ("python", "kind", "bat", "root") if k in cand}
        else:
            self.settings.pop("engine", None)
        save_settings(self.settings)

    def engine_public(self):
        if not self.engine:
            return None
        info = self.engine.get("info") or {}
        return dict(python=self.engine["python"], kind=self.engine["kind"], version=info.get("version"),
                    gdal=info.get("gdal"), cog=bool(info.get("cog")), zstd=bool(info.get("zstd")),
                    webp=bool(info.get("webp")), cog_webp=bool(info.get("cog_webp")),
                    lerc=bool(info.get("lerc")),
                    lerc_deflate=bool(info.get("lerc_deflate", info.get("lerc"))),
                    lerc_zstd=bool(info.get("lerc_zstd", info.get("lerc") and info.get("zstd"))),
                    cog_lerc=bool(info.get("cog_lerc", info.get("cog") and info.get("lerc"))),
                    cog_lerc_deflate=bool(info.get("cog_lerc_deflate", info.get("cog") and info.get("lerc"))),
                    cog_lerc_zstd=bool(info.get("cog_lerc_zstd", info.get("cog") and info.get("lerc") and info.get("zstd"))),
                    jpeg=bool(info.get("jpeg", True)),
                    validator=bool(info.get("validator")), numpy=bool(info.get("numpy")),
                    psutil=info.get("psutil"))

    def _busy(self):
        return (self.job and self.job.active) or (self.bench and self.bench.active)

    # Keys a run config derives per mode (Compress reads compress_* settings
    # into them); saving them from a Compress run would overwrite the COG
    # settings with the same names (e.g. switch COG overviews off).
    DERIVED_KEYS = ("tiled", "blocksize", "overviews", "resampling", "ovr_resampling")

    def save_form(self, cfg, from_run=False):
        form = {k: v for k, v in cfg.items() if k not in ("input_files", "input_folders", "cancel_file")}
        if from_run and form.get("mode") == "compress":
            for k in self.DERIVED_KEYS:
                form.pop(k, None)
        self.settings.setdefault("form", {}).update(form)
        save_settings(self.settings)

    def save_ui(self, ui):
        if isinstance(ui, dict):
            self.settings.setdefault("ui", {}).update(ui)
            save_settings(self.settings)

    def start(self, cfg, form=None):
        if self._busy():
            raise AppError("A batch or benchmark is already running.")
        if not self.engine:
            raise AppError("No GDAL engine selected. Open the GDAL engine window.")
        mode = cfg.get("mode") or "cog"
        if mode not in MODES:
            raise AppError("Unknown output format: {}".format(mode))
        info = self.engine.get("info") or {}
        folders = [f for f in (cfg.get("input_folders") or []) if f]
        if not cfg.get("input_files") and not folders:
            raise AppError("Add at least one raster file or folder.")
        for folder in folders:
            if not os.path.isdir(folder):
                raise AppError("Input folder does not exist: " + folder)
        if not cfg.get("same_folder") and not (cfg.get("output_folder") or "").strip():
            raise AppError('Choose an output folder or enable "Same folder".')
        auto_route = bool(cfg.get("auto_route"))
        comp = str(cfg.get("compression") or "DEFLATE").upper()
        cfg["compression"] = comp
        if not auto_route:
            if comp not in MODES[mode]["compressions"]:
                raise AppError("{} does not support {} compression.".format(MODES[mode]["label"], comp))
            if comp == "ZSTD" and not info.get("zstd"):
                raise AppError("ZSTD is not supported by the selected GDAL build.")
            if comp in ("LERC", "LERC_DEFLATE", "LERC_ZSTD"):
                if mode == "cog":
                    lerc_ok_map = {
                        "LERC": bool(info.get("cog_lerc", info.get("cog") and info.get("lerc"))),
                        "LERC_DEFLATE": bool(info.get("cog_lerc_deflate", info.get("cog") and info.get("lerc"))),
                        "LERC_ZSTD": bool(info.get("cog_lerc_zstd", info.get("cog") and info.get("lerc") and info.get("zstd"))),
                    }
                else:
                    lerc_ok_map = {
                        "LERC": bool(info.get("lerc")),
                        "LERC_DEFLATE": bool(info.get("lerc_deflate", info.get("lerc"))),
                        "LERC_ZSTD": bool(info.get("lerc_zstd", info.get("lerc") and info.get("zstd"))),
                    }
                if not lerc_ok_map[comp]:
                    raise AppError(
                        "{} is not supported by the selected GDAL build (requires liblerc{}).".format(
                            comp, " and libzstd" if comp == "LERC_ZSTD" else ""
                        )
                    )
                import math
                raw_mze = cfg.get("max_z_error", 0.0)
                if raw_mze is None or (isinstance(raw_mze, str) and not raw_mze.strip()):
                    mze = 0.0
                else:
                    try:
                        mze = float(raw_mze)
                    except (TypeError, ValueError):
                        raise AppError("LERC max error must be 0 or greater.")
                    if not (math.isfinite(mze) and mze >= 0):
                        raise AppError("LERC max error must be 0 or greater.")
                cfg["max_z_error"] = mze
        if mode == "cog":
            if not info.get("cog"):
                raise AppError("The selected GDAL has no COG driver (GDAL 3.1+ needed). Use Compress (GeoTIFF) or another GDAL build.")
            if not auto_route and comp == "WEBP" and not info.get("cog_webp"):
                raise AppError("WEBP is not supported by the selected GDAL build.")
            if cfg.get("pixel_size_enabled"):
                import math
                try:
                    ps = float(cfg.get("pixel_size"))
                except (TypeError, ValueError):
                    ps = 0.0
                if not (math.isfinite(ps) and ps > 0):
                    raise AppError("Resampling is enabled but no valid target pixel size is set.")
            if cfg.get("clip_enabled"):
                cp = (cfg.get("clip_path") or "").strip()
                if not cp:
                    raise AppError("Clip is enabled but no vector file is selected.")
                if not os.path.exists(cp):
                    raise AppError("Clip vector not found: " + cp)
        elif not auto_route and comp == "WEBP" and not info.get("webp"):
            raise AppError("WEBP is not supported by the selected GDAL build.")
        if isinstance(form, dict) and form:
            self.save_form(form)                    # the page's own settings, as shown
        else:
            self.save_form(cfg, from_run=True)
        self.job = Job(self.engine, cfg)

    def start_bench(self, cfg):
        if self._busy():
            raise AppError("A batch or benchmark is already running.")
        if not self.engine:
            raise AppError("No GDAL engine selected. Open the GDAL engine window.")
        path = os.path.normpath((cfg.get("path") or "").strip().strip('"'))
        if not os.path.isfile(path):
            raise AppError("Choose an existing raster file to benchmark.")
        if cfg.get("bench") == "speed" and not (self.engine.get("info") or {}).get("cog"):
            raise AppError("The speed test needs the GDAL COG driver (GDAL 3.1+).")
        self.save_ui({"bench": {k: cfg.get(k) for k in ("bench", "sample", "spread", "rows", "out_dir")}})
        self.bench = Job(self.engine, dict(cfg, path=path, mode="bench"), kind="bench")

    def preview_folder(self, folder, pattern, recursive, suffix=None):
        if not folder or not os.path.isdir(folder):
            return dict(count=0, files=[], exists=False)
        left_out = []
        files = gather_inputs([], [folder], pattern or DEFAULT_FILTER, bool(recursive),
                              exclude_suffix=suffix, excluded=left_out)
        return dict(count=len(files), exists=True, left_out=len(left_out),
                    total_bytes=sum(file_size_bytes(f) for f in files),
                    files=[dict(path=f, size_bytes=file_size_bytes(f)) for f in files[:2000]])

    def _engine_json(self, flag, payload, marker, what, timeout=600):
        if not self.engine:
            raise AppError("No GDAL engine selected. Open the GDAL engine window.")
        tmp = tempfile.mkdtemp(prefix="rasteropt_req_")
        cfg_path = os.path.join(tmp, "request.json")
        with open(cfg_path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh)
        cmd, env = engine.worker_cmd(self.engine, flag, cfg_path)
        try:
            res = subprocess.run(cmd, capture_output=True, timeout=timeout, env=env,
                                 stdin=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW)
        except subprocess.TimeoutExpired:
            raise AppError(what + " timed out.")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        out = res.stdout.decode("utf-8", "replace")
        for line in out.splitlines():
            if line.startswith(marker):
                data = json.loads(line[len(marker):])
                if isinstance(data, dict) and data.get("error"):
                    raise AppError(data["error"])
                return data
        raise AppError(what + " failed:\n" + (res.stderr.decode("utf-8", "replace") or out)[-800:])

    def inspect(self, paths):
        paths = [os.path.normpath(p) for p in paths if p and os.path.isfile(p)][:300]
        if not paths:
            return []
        return self._engine_json("--inspect", {"paths": paths}, "@@INSPECT@@", "Inspection")

    def thumb(self, path, size=640, force=False):
        path = os.path.normpath(path or "")
        if not os.path.isfile(path):
            raise AppError("File not found: " + path)
        return self._engine_json(
            "--thumb",
            {"path": path, "size": int(size or 640), "force": bool(force)},
            "@@THUMB@@", "Preview", timeout=180,
        )

    def stats(self, path, approx=True):
        path = os.path.normpath(path or "")
        if not os.path.isfile(path):
            raise AppError("File not found: " + path)
        return self._engine_json(
            "--stats",
            {"path": path, "approx": bool(approx)},
            "@@STATS@@", "Band statistics", timeout=300,
        )

    def vector_info(self, path):
        path = os.path.normpath((path or "").strip().strip('"'))
        if not os.path.exists(path):
            raise AppError("Vector file not found: " + path)
        info = self._engine_json("--vector", {"path": path}, "@@VECTOR@@", "Reading the vector file", timeout=120)
        info["path"] = path
        return info

    def clip_check(self, paths, clip_path, clip_layer="", clip_where=""):
        clip_path = os.path.normpath((clip_path or "").strip().strip('"'))
        if not os.path.exists(clip_path):
            raise AppError("Clip vector not found: " + clip_path)
        valid_paths = [os.path.normpath(p) for p in (paths or []) if p and os.path.isfile(p)][:300]
        if not valid_paths:
            return dict(ok=True, summary=dict(total=0, inside=0, overlap=0, outside=0, no_crs=0), results=[])
        return self._engine_json(
            "--clipcheck",
            dict(paths=valid_paths, clip_path=clip_path, clip_layer=clip_layer or "", clip_where=clip_where or ""),
            "@@CLIPCHECK@@", "Clip bounds check", timeout=120,
        )

    def dry_run(self, cfg):
        res = self._engine_json("--dryrun", cfg or {}, "@@DRYRUN@@", "Sample dry-run estimate", timeout=180)
        target_dir = (cfg or {}).get("output_folder") or ""
        if (cfg or {}).get("same_folder") or not target_dir:
            first_f = next((p for p in ((cfg or {}).get("input_files") or []) if p), "")
            first_d = next((d for d in ((cfg or {}).get("input_folders") or []) if d), "")
            target_dir = os.path.dirname(first_f) if first_f else first_d
        disk = self.disk_free(target_dir) if target_dir else {"free": None}
        est = res.get("total_est_bytes") or 0
        free = disk.get("free")
        if free is not None and free > 0:
            used_pct = round(min(999.0, (est / float(free)) * 100.0), 1)
            disk.update(used_pct=used_pct, fits=(est < free * 0.95), remaining_bytes=free - est)
        res["disk"] = disk
        return res

    @staticmethod
    def file_info(paths):
        return [dict(path=os.path.normpath(p), exists=os.path.isfile(p), isdir=os.path.isdir(p),
                     size_bytes=file_size_bytes(p) if os.path.isfile(p) else 0) for p in paths]

    @staticmethod
    def disk_free(path):
        p = os.path.abspath(path or ".")
        while p and not os.path.exists(p):
            parent = os.path.dirname(p)
            if parent == p:
                break
            p = parent
        try:
            u = shutil.disk_usage(p)
            from .common import drive_kind
            return {"free": u.free, "total": u.total, "drive": os.path.splitdrive(p)[0] or p, "kind": drive_kind(p)}
        except OSError:
            return {"free": None}

    def save_window(self, win):
        try:
            w = {k: int(float(win[k])) for k in ("w", "h", "x", "y")}
        except (KeyError, TypeError, ValueError):
            return
        if w["w"] >= 640 and w["h"] >= 420:
            self.settings["window"] = w
            save_settings(self.settings)

    def recipes(self, action, name=None, data=None):
        rec = self.settings.setdefault("recipes", {})
        if action == "save":
            name = (name or "").strip()[:40]
            if not name:
                raise AppError("Give the preset a name.")
            rec[name] = data or {}
        elif action == "delete":
            rec.pop(name, None)
        save_settings(self.settings)
        return {"recipes": rec}

    @staticmethod
    def resolve_drop(items, hints):
        """Full paths for files dropped/pasted from Explorer: the browser only
        gives names + sizes, so look in the open Explorer windows (selection
        first, then their folders) and in known folders."""
        script = ("$o=@();foreach($w in (New-Object -ComObject Shell.Application).Windows()){"
                  "try{$d=$w.Document;$o+=[pscustomobject]@{f=$d.Folder.Self.Path;"
                  "s=@($d.SelectedItems()|%{$_.Path})}}catch{}};ConvertTo-Json -Compress -Depth 3 @($o)")
        selected, folders = [], []
        if os.name == "nt":
            try:
                res = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                                     capture_output=True, timeout=10, stdin=subprocess.DEVNULL,
                                     creationflags=CREATE_NO_WINDOW)
                data = json.loads(res.stdout.decode("utf-8", "replace").strip() or "[]")
                for w in (data if isinstance(data, list) else [data]):
                    if isinstance(w, dict):
                        folders.append(w.get("f") or "")
                        selected += [p for p in (w.get("s") or []) if isinstance(p, str)]
            except Exception:
                pass
        home = os.path.expanduser("~")
        folders += list(hints or []) + [os.path.join(home, "Desktop"), os.path.join(home, "OneDrive", "Desktop"),
                                        os.path.join(home, "Downloads")]
        folders = [f for f in dict.fromkeys(os.path.normpath(f) for f in folders if f) if os.path.isdir(f)]

        def fits(p, it):
            if it.get("dir") is None:
                if os.path.isdir(p):
                    return True
            elif it.get("dir"):
                return os.path.isdir(p)
            if not os.path.isfile(p):
                return False
            size = it.get("size")
            return not isinstance(size, int) or size < 0 or os.path.getsize(p) == size

        paths, missing = [], []
        for it in items or []:
            name = str(it.get("name") or "")
            if not name:
                continue
            cands = [p for p in selected if os.path.basename(p).lower() == name.lower()]
            cands += [os.path.join(f, name) for f in folders]
            hit = next((os.path.normpath(p) for p in cands if fits(p, it)), None)
            if hit:
                paths.append(hit)
            else:
                missing.append(name)
        return {"paths": paths, "missing": missing}

    @staticmethod
    def pick(kind, initial=""):
        if not _has_tk():
            raise AppError("nodialog")
        init = initial if initial and os.path.isdir(initial) else None
        if initial and os.path.isfile(initial):
            init = os.path.dirname(initial)

        def run_dlg(root):
            from tkinter import filedialog as fd
            if kind in ("files", "file"):
                types = [("Raster files", "*.tif *.tiff *.img *.asc *.jp2 *.vrt *.ecw *.sid *.png *.jpg *.dem *.nc *.hdf"),
                         ("GeoTIFF", "*.tif *.tiff"), ("All files", "*.*")]
                if kind == "file":
                    res = fd.askopenfilename(parent=root, title="Select a raster", initialdir=init, filetypes=types)
                    return [os.path.normpath(res)] if res else []
                res = fd.askopenfilenames(parent=root, title="Select raster files", initialdir=init, filetypes=types)
                return [os.path.normpath(p) for p in res]
            if kind == "vector":
                res = fd.askopenfilename(parent=root, title="Select clip polygons (vector file)", initialdir=init,
                                         filetypes=[("Vector files", "*.gpkg *.shp *.kml *.kmz *.geojson *.json *.gml *.fgb *.sqlite *.tab *.mif *.dxf"),
                                                    ("All files", "*.*")])
                return [os.path.normpath(res)] if res else []
            if kind == "python":
                res = fd.askopenfilename(parent=root, title="Select python.exe", initialdir=init,
                                         filetypes=[("Python interpreter", "python*.exe"), ("All files", "*.*")])
                return [os.path.normpath(res)] if res else []
            title = "Select output folder" if kind == "output_folder" else "Select a folder"
            res = fd.askdirectory(parent=root, title=title, initialdir=init)
            return [os.path.normpath(res)] if res else []

        return _tk_dialog(run_dlg)


# ── HTTP layer ────────────────────────────────────────────────────────────────
class Handler(BaseHTTPRequestHandler):
    server_version = "RasterOptimizer/1.0"

    def log_message(self, fmt, *args):
        pass

    def _host_ok(self):
        return (self.headers.get("Host") or "").split(":")[0] in ("127.0.0.1", "localhost")

    def _send(self, code, body, ctype="application/json; charset=utf-8", cache="no-store"):
        data = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False, default=str))

    def do_GET(self):
        if not self._host_ok():
            return self._send(403, "forbidden", "text/plain")
        url = urlparse(self.path)
        qs = parse_qs(url.query)
        if url.path in ("/", "/index.html"):
            if qs.get("t", [""])[0] != TOKEN:
                return self._send(403, "<h3>Session link expired. Open Raster Optimizer again.</h3>",
                                  "text/html; charset=utf-8")
            html = (WEB / "index.html").read_text(encoding="utf-8")
            html = html.replace("__RO_TOKEN__", TOKEN).replace("__RO_BUILD__", BUILD)
            return self._send(200, html, "text/html; charset=utf-8")
        if url.path in ("/favicon.ico", "/favicon.svg"):
            return self._send(200, (WEB / "icon.svg").read_bytes(), "image/svg+xml", "max-age=86400")
        rel = url.path.lstrip("/")
        if rel.startswith("web/") and rel[4:] in STATIC:
            p = WEB / rel[4:]
            ctype = {".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
                     ".woff": "font/woff", ".woff2": "font/woff2", ".svg": "image/svg+xml"}.get(
                p.suffix, mimetypes.guess_type(p.name)[0] or "application/octet-stream")
            cache = "max-age=31536000, immutable" if p.suffix in (".woff", ".woff2") else "no-store"
            return self._send(200, p.read_bytes(), ctype, cache)
        if self.headers.get("X-Token") != TOKEN:
            return self._json({"error": "bad token"}, 403)
        if url.path == "/api/poll":
            s = STATE
            s.last_ping = time.time()
            s.seen_page = True
            for j in (s.job, s.bench):
                if j:
                    j.window_closed = False
                    if not j.active:
                        j.seen_end = True
            since = int(qs.get("since", ["0"])[0] or 0)
            bsince = int(qs.get("bsince", ["0"])[0] or 0)
            dsince = int(qs.get("dsince", ["0"])[0] or 0)
            pending = []
            if s.pending_paths:
                pending, s.pending_paths = s.pending_paths, []
            d = s.deps
            return self._json(dict(
                engine=s.engine_public(), engine_checked=s.engine_checked,
                job=s.job.snapshot(since) if s.job else None,
                bench=s.bench.snapshot(bsince) if s.bench else None,
                pending_paths=pending,
                deps=dict(busy=d.busy, scanned=d.scanned, cands=d.public(), log=d.log[dsince:], log_count=len(d.log))))
        if url.path == "/api/init":
            return self._json(dict(
                version=__version__, build=BUILD, form=STATE.settings.get("form", {}),
                ui=STATE.settings.get("ui", {}), recipes=STATE.settings.get("recipes", {}),
                help=HELP_TEXT, modes=MODES, dialogs=_has_tk(), log_dir=JOB_LOG_DIR,
                defaults=dict(filter=DEFAULT_FILTER),
                urls=dict(osgeo4w=engine.OSGEO4W_URL, qgis=engine.QGIS_URL)))
        if url.path == "/api/ping":
            return self._json({"ok": True})
        return self._json({"error": "not found"}, 404)

    def do_POST(self):
        url = urlparse(self.path)
        if url.path == "/api/bye":
            qs = parse_qs(url.query)
            if self._host_ok() and qs.get("t", [""])[0] == TOKEN:
                STATE.save_window({k: qs.get(k, [""])[0] for k in ("w", "h", "x", "y")})
                page_closed()
            return self._json({"ok": True})
        if not self._host_ok() or self.headers.get("X-Token") != TOKEN:
            return self._json({"error": "forbidden"}, 403)
        try:
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n).decode("utf-8") or "{}") if n else {}
        except ValueError:
            return self._json({"error": "bad json"}, 400)
        try:
            res = self._dispatch(url.path, body if isinstance(body, dict) else {})
        except AppError as exc:
            return self._json({"error": str(exc)}, 400)
        except Exception as exc:
            return self._json({"error": "{}: {}".format(exc.__class__.__name__, exc)}, 500)
        return self._json(res if res is not None else {"ok": True})

    def _dispatch(self, route, b):
        s = STATE
        if route == "/api/run":
            s.start(b.get("cfg") or {}, b.get("form"))
        elif route == "/api/cancel":
            if s.job:
                s.job.cancel()
        elif route == "/api/bench/run":
            s.start_bench(b.get("cfg") or {})
        elif route == "/api/bench/cancel":
            if s.bench:
                s.bench.cancel()
        elif route == "/api/settings":
            s.save_form(b.get("form") or {})
        elif route == "/api/ui":
            s.save_ui(b.get("ui") or {})
        elif route == "/api/recipes":
            return s.recipes(b.get("action"), b.get("name"), b.get("data"))
        elif route == "/api/queue":
            for p in b.get("paths") or []:
                if p and os.path.exists(p):
                    s.pending_paths.append(os.path.normpath(p))
        elif route == "/api/preview":
            return s.preview_folder(b.get("folder"), b.get("filter"), b.get("recursive"), b.get("suffix"))
        elif route == "/api/inspect":
            return {"results": s.inspect(b.get("paths") or [])}
        elif route == "/api/thumb":
            return s.thumb(b.get("path"), b.get("size"), force=bool(b.get("force")))
        elif route == "/api/stats":
            return s.stats(b.get("path"), approx=bool(b.get("approx", True)))
        elif route == "/api/vector":
            return s.vector_info(b.get("path"))
        elif route == "/api/clipcheck":
            return s.clip_check(b.get("paths") or [], b.get("clip_path"), b.get("clip_layer"), b.get("clip_where"))
        elif route == "/api/dryrun":
            return s.dry_run(b.get("cfg") or b)
        elif route == "/api/fileinfo":
            return {"files": s.file_info(b.get("paths") or [])}
        elif route == "/api/resolve_drop":
            return s.resolve_drop(b.get("items") or [], b.get("hints") or [])
        elif route == "/api/diskfree":
            return s.disk_free(b.get("path"))
        elif route == "/api/window":
            s.save_window(b)
        elif route == "/api/pick":
            return {"paths": s.pick(b.get("kind", "folder"), b.get("initial", ""))}
        elif route == "/api/open":
            p = b.get("path") or ""
            target = p if os.path.isdir(p) else os.path.dirname(p)
            if not target or not os.path.exists(target):
                raise AppError("Path does not exist: " + (p or "(empty)"))
            if os.path.isfile(p) and os.name == "nt":
                subprocess.Popen(["explorer", "/select,", os.path.normpath(p)])
            elif hasattr(os, "startfile"):
                os.startfile(os.path.normpath(target))
        elif route == "/api/url":
            import webbrowser
            webbrowser.open(b.get("url"))
        elif route == "/api/deps/scan":
            s.deps.scan()
        elif route == "/api/deps/use":
            s.deps.use(b.get("index"))
        elif route == "/api/deps/add":
            s.deps.add_python(b.get("path") or "")
        elif route == "/api/deps/install_gdal":
            s.deps.install_gdal(b.get("index"))
        elif route == "/api/deps/install":
            s.deps.install_pkg(b.get("index"), b.get("pkg"))
        elif route == "/api/quit":
            if s._busy():
                if not b.get("force"):
                    raise AppError("running")
                for j in (s.job, s.bench):
                    if j and j.active:
                        j.state = "killed"
                        j.kill()
            threading.Timer(0.3, shutdown).start()
        else:
            raise AppError("Unknown endpoint " + route)
        return None


def page_closed():
    closed_at = time.time()

    def check():
        time.sleep(BYE_GRACE_S)
        if STATE.last_ping > closed_at:
            return
        if STATE.job and STATE.job.active:
            STATE.job.window_closed = True
            event_log("Window closed during a batch - it continues until finished.")
            return
        while STATE.deps.busy or (STATE.bench and STATE.bench.active):
            time.sleep(1)
        if STATE.last_ping > closed_at or (STATE.job and STATE.job.active):
            return
        shutdown("window closed")

    threading.Thread(target=check, daemon=True).start()


def shutdown(reason="Quit pressed"):
    event_log("Server exiting: " + reason)
    try:
        with open(LOCK_FILE, "r", encoding="utf-8") as fh:
            if json.load(fh).get("pid") == os.getpid():
                os.remove(LOCK_FILE)
    except Exception:
        pass
    if SERVER:
        threading.Thread(target=SERVER.shutdown, daemon=True).start()


def watchdog():
    start = last = time.time()
    while True:
        time.sleep(min(5.0, SLEEP_GAP_S / 2))
        now = time.time()
        if now - last > SLEEP_GAP_S:
            # The PC slept (or the process was suspended): the window has not had a chance to check in.
            event_log("Resumed after a {} s pause; waiting for the window again.".format(int(now - last)))
            STATE.last_ping = max(STATE.last_ping, now)
            start = now
        last = now
        job = STATE.job
        unseen = (job and not job.active and not job.seen_end and not job.window_closed
                  and time.time() - (job.ended or 0) < UNSEEN_KEEP_S)
        busy = (job and job.active) or unseen or bool(STATE.deps.busy) or (STATE.bench and STATE.bench.active)
        idle = time.time() - STATE.last_ping
        if busy:
            continue
        if job and job.window_closed:
            shutdown("batch ended after the window closed")
            return
        if (STATE.seen_page and idle > IDLE_EXIT_S) or (not STATE.seen_page and time.time() - start > 180):
            shutdown("idle timeout ({} s)".format(int(idle)))
            return


# ── launcher ──────────────────────────────────────────────────────────────────
def _find_browser():
    for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"), os.environ.get("LOCALAPPDATA")):
        if base:
            for rel in (("Microsoft", "Edge", "Application", "msedge.exe"), ("Google", "Chrome", "Application", "chrome.exe")):
                p = os.path.join(base, *rel)
                if os.path.isfile(p):
                    return p
    return None


def open_ui(url):
    exe = _find_browser()
    if exe:
        win = (STATE.settings.get("window") if STATE else load_settings().get("window")) or {}
        args = ["--window-size={},{}".format(max(1180, win.get("w", 1480)), max(720, win.get("h", 920)))]
        if "x" in win and -200 < win["x"] < 10000 and -200 < win.get("y", 0) < 10000:
            args.append("--window-position={},{}".format(win["x"], win["y"]))
        try:
            subprocess.Popen([exe, "--app=" + url] + args, creationflags=CREATE_NO_WINDOW)
            return
        except OSError:
            pass
    import webbrowser
    webbrowser.open(url)


def existing_instance(extra_paths=None):
    try:
        with open(LOCK_FILE, "r", encoding="utf-8") as fh:
            info = json.load(fh)
        req = urllib.request.Request("http://127.0.0.1:{}/api/ping".format(info["port"]), headers={"X-Token": info["token"]})
        with urllib.request.urlopen(req, timeout=2) as resp:
            if not json.loads(resp.read().decode()).get("ok"):
                return None
    except Exception:
        return None
    url = "http://127.0.0.1:{}/?t={}".format(info["port"], info["token"])
    if info.get("build") == BUILD:
        if extra_paths:
            try:
                req = urllib.request.Request("http://127.0.0.1:{}/api/queue".format(info["port"]),
                                             data=json.dumps({"paths": extra_paths}).encode("utf-8"),
                                             headers={"X-Token": info["token"], "Content-Type": "application/json"})
                urllib.request.urlopen(req, timeout=3).close()
            except Exception:
                pass
        return url
    # older build still running: ask it to quit (it refuses while a batch runs)
    try:
        req = urllib.request.Request("http://127.0.0.1:{}/api/quit".format(info["port"]), data=b"{}",
                                     headers={"X-Token": info["token"], "Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=5).close()
    except Exception:
        return url
    for _ in range(40):
        time.sleep(0.15)
        try:
            urllib.request.urlopen("http://127.0.0.1:{}/api/ping".format(info["port"]), timeout=1).close()
        except urllib.error.HTTPError:
            continue
        except Exception:
            break
    return None


def main(argv=None):
    global STATE, PORT, SERVER
    args = list(sys.argv[1:] if argv is None else argv)
    if any(a in ("-h", "--help", "/?") for a in args):
        print(USAGE.format(version=__version__, port=DEFAULT_PORT))
        return 0
    if "--version" in args:
        print("{} {}".format(APP_TITLE, __version__))
        return 0
    want_port, no_browser, files = DEFAULT_PORT, False, []
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--no-browser":
            no_browser = True
        elif a == "--port" and i + 1 < len(args):
            i += 1
            try:
                want_port = int(args[i])
            except ValueError:
                pass
        elif a.startswith("--port="):
            try:
                want_port = int(a.split("=", 1)[1])
            except ValueError:
                pass
        elif not a.startswith("--") and os.path.exists(a):
            files.append(os.path.normpath(a))
        i += 1

    url = existing_instance(extra_paths=files)
    if url:
        if not no_browser:
            open_ui(url)
        log("{} is already running: {}".format(APP_TITLE, url))
        return 0

    STATE = AppState(initial_paths=files)
    try:
        SERVER = ThreadingHTTPServer(("127.0.0.1", want_port), Handler)
    except OSError:
        SERVER = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    SERVER.daemon_threads = True
    PORT = SERVER.server_address[1]
    url = "http://127.0.0.1:{}/?t={}".format(PORT, TOKEN)
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(LOCK_FILE, "w", encoding="utf-8") as fh:
            json.dump({"port": PORT, "token": TOKEN, "pid": os.getpid(), "build": BUILD}, fh)
    except OSError:
        pass
    event_log("{} {} running at http://127.0.0.1:{}/".format(APP_TITLE, __version__, PORT))
    log(url)
    threading.Thread(target=watchdog, daemon=True).start()
    if not no_browser:
        threading.Timer(0.35, open_ui, args=(url,)).start()
    try:
        SERVER.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        try:
            with open(LOCK_FILE, "r", encoding="utf-8") as fh:
                if json.load(fh).get("pid") == os.getpid():
                    os.remove(LOCK_FILE)
        except Exception:
            pass
    return 0
