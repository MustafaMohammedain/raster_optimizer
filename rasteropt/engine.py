"""GDAL / Python engine discovery, capability probing, and wheel installation.

Raster Optimizer runs its lightweight HTTP UI in any plain Python 3.8+ install,
and executes GDAL optimization/inspection in an "engine" Python that can import
``osgeo.gdal`` (this Python, OSGeo4W, QGIS standalone, Conda/Miniforge, or a
manually selected ``python.exe``).
"""
import glob
import json
import os
import subprocess
import sys
import tempfile
import urllib.request

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
WHEELS_API = "https://api.github.com/repos/cgohlke/geospatial-wheels/releases/latest"
OSGEO4W_URL = "https://download.osgeo.org/osgeo4w/v2/osgeo4w-setup.exe"
QGIS_URL = "https://qgis.org/download/"

PROBE_CODE = r"""
import importlib.util, json, os, sys, sysconfig
r = {
    "python": sys.executable,
    "version": "%d.%d.%d" % sys.version_info[:3],
    "tag": "cp%d%d%s" % (
        sys.version_info[0],
        sys.version_info[1],
        "t" if sysconfig.get_config_var("Py_GIL_DISABLED") else "",
    ),
    "plat": sysconfig.get_platform().replace("-", "_").replace(".", "_"),
    "pip": importlib.util.find_spec("pip") is not None,
    "site_writable": os.access(sysconfig.get_paths()["purelib"], os.W_OK),
}
try:
    from osgeo import gdal
    r["gdal"] = gdal.VersionInfo("RELEASE_NAME")
    drv = gdal.GetDriverByName("GTiff")
    r["gtiff"] = drv is not None
    opts = (drv.GetMetadataItem("DMD_CREATIONOPTIONLIST") or "") if drv else ""
    r["deflate"] = "DEFLATE" in opts
    r["zstd"] = "ZSTD" in opts
    r["lzw"] = "LZW" in opts
    r["jpeg"] = "JPEG" in opts
    r["bigtiff"] = "BIGTIFF" in opts
    r["webp"] = "WEBP" in opts
    r["lerc"] = "LERC" in opts
    r["lerc_deflate"] = "LERC_DEFLATE" in opts
    r["lerc_zstd"] = "LERC_ZSTD" in opts
    cog = gdal.GetDriverByName("COG")
    r["cog"] = cog is not None
    copts = (cog.GetMetadataItem("DMD_CREATIONOPTIONLIST") or "") if cog else ""
    r["cog_webp"] = "WEBP" in copts
    r["cog_lerc"] = "LERC" in copts
    r["cog_lerc_deflate"] = "LERC_DEFLATE" in copts
    r["cog_lerc_zstd"] = "LERC_ZSTD" in copts
    r["ovr_compress"] = "name='OVERVIEW_COMPRESS'" in copts
    r["validator"] = importlib.util.find_spec("osgeo_utils") is not None
    r["numpy"] = importlib.util.find_spec("numpy") is not None
except Exception as exc:
    r["gdal"] = None
    r["gtiff"] = False
    r["gdal_error"] = repr(exc)
try:
    import psutil
    r["psutil"] = psutil.__version__
except Exception:
    r["psutil"] = None
if "--env" in sys.argv:
    r["env"] = dict(os.environ)
print("@@PROBE@@" + json.dumps(r))
"""


PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def worker_cmd(eng, flag, cfg_path):
    """Command + environment to run ``python -m rasteropt <flag> <cfg_path>``
    in the engine interpreter (works from paths with spaces / '&')."""
    env = dict(eng.get("env") or os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = PROJECT_DIR + (os.pathsep + pp if pp else "")
    return [eng["python"], "-u", "-m", "rasteropt", flag, cfg_path], env


def norm_path(path):
    return os.path.normcase(os.path.abspath(path))


def console_python(exe):
    """Prefer python.exe over pythonw.exe so stdout pipes work reliably."""
    folder, name = os.path.split(exe)
    if name.lower() == "pythonw.exe":
        alt = os.path.join(folder, "python.exe")
        if os.path.exists(alt):
            return alt
    return exe


def discover_candidates():
    """Return candidate Python interpreters on this machine.

    Each entry is a dict with ``python``, ``kind`` ('python' | 'osgeo4w' | 'conda'),
    and optionally ``bat`` (for OSGeo4W/QGIS) or ``root`` (for Conda).
    """
    found, seen = [], set()

    def add(python_exe, kind, **extra):
        if not python_exe or not os.path.isfile(python_exe):
            return
        if "windowsapps" in python_exe.lower():  # Microsoft Store stub
            return
        key = norm_path(python_exe)
        if key in seen:
            return
        seen.add(key)
        found.append(dict(python=python_exe, kind=kind, **extra))

    # 1. Current interpreter
    add(console_python(sys.executable), "python")

    # 2. OSGeo4W and QGIS standalone installs
    roots = []
    for drive in ("C:\\", "D:\\"):
        roots += glob.glob(os.path.join(drive, "OSGeo4W*"))
    for pf in filter(
        None,
        {
            os.environ.get("ProgramFiles"),
            os.environ.get("ProgramW6432"),
            os.environ.get("ProgramFiles(x86)"),
        },
    ):
        roots += glob.glob(os.path.join(pf, "QGIS*"))
    for root in sorted(set(roots)):
        bat = os.path.join(root, "bin", "o4w_env.bat")
        py = os.path.join(root, "bin", "python.exe")
        if not os.path.isfile(py):
            pys = sorted(glob.glob(os.path.join(root, "apps", "Python3*", "python.exe")))
            py = pys[-1] if pys else py
        if os.path.isfile(bat) and os.path.isfile(py):
            add(py, "osgeo4w", bat=bat)

    # 3. Conda / Miniforge / Mambaforge environments that have osgeo
    home = os.path.expanduser("~")
    bases = []
    for name in ("miniconda3", "anaconda3", "miniforge3", "mambaforge", "Miniconda3", "Anaconda3"):
        for parent in (
            home,
            os.environ.get("LOCALAPPDATA", ""),
            os.environ.get("ProgramData", ""),
            "C:\\",
        ):
            if parent:
                bases.append(os.path.join(parent, name))
    for base in bases:
        if not os.path.isdir(base):
            continue
        for env_root in [base] + sorted(glob.glob(os.path.join(base, "envs", "*"))):
            if os.path.isdir(os.path.join(env_root, "Lib", "site-packages", "osgeo")):
                add(os.path.join(env_root, "python.exe"), "conda", root=env_root)

    # 4. Registered Pythons (py launcher and PATH)
    others = []
    if os.name == "nt":
        try:
            out = subprocess.run(
                ["py", "-0p"],
                capture_output=True,
                text=True,
                timeout=10,
                creationflags=CREATE_NO_WINDOW,
            ).stdout
            for line in out.splitlines():
                idx = line.lower().find(":\\")
                if idx > 0 and line.strip().lower().endswith(".exe"):
                    others.append(line[idx - 1 :].strip())
        except Exception:
            pass
        try:
            out = subprocess.run(
                ["where", "python"],
                capture_output=True,
                text=True,
                timeout=10,
                creationflags=CREATE_NO_WINDOW,
            ).stdout
            others += [ln.strip() for ln in out.splitlines() if ln.strip()]
        except Exception:
            pass
    for py in others:
        add(console_python(py), "python")

    return found


def conda_env(root):
    env = dict(os.environ)
    env.pop("PYTHONHOME", None)
    env.pop("PYTHONPATH", None)
    lib = os.path.join(root, "Library")
    env["PATH"] = os.pathsep.join(
        [
            root,
            os.path.join(lib, "mingw-w64", "bin"),
            os.path.join(lib, "usr", "bin"),
            os.path.join(lib, "bin"),
            os.path.join(root, "Scripts"),
            env.get("PATH", ""),
        ]
    )
    for var, sub in (
        ("GDAL_DATA", ("share", "gdal")),
        ("PROJ_DATA", ("share", "proj")),
        ("PROJ_LIB", ("share", "proj")),
    ):
        p = os.path.join(lib, *sub)
        if os.path.isdir(p):
            env[var] = p
    return env


def osgeo4w_env(root):
    """Build an OSGeo4W / QGIS environment directly in Python (no cmd.exe/pushd needed).

    Reads ``etc/ini/*.bat`` for ``SET KEY=VAL`` and ``PATH ...`` directives and
    fills standard GDAL / PROJ / Python variables so OSGeo4W works reliably even
    from UNC paths or restricted working directories.
    """
    root = os.path.normpath(root)
    env = dict(os.environ)
    env["OSGEO4W_ROOT"] = root
    env.pop("PYTHONHOME", None)
    env.pop("PYTHONPATH", None)

    path_parts = [os.path.join(root, "bin")]
    ini_dir = os.path.join(root, "etc", "ini")
    if os.path.isdir(ini_dir):
        for bat_path in sorted(glob.glob(os.path.join(ini_dir, "*.bat"))):
            try:
                with open(bat_path, "r", encoding="utf-8", errors="replace") as fh:
                    lines = fh.read().splitlines()
            except OSError:
                continue
            for raw in lines:
                line = raw.strip()
                if not line or line.lower().startswith("rem "):
                    continue
                low = line.lower()
                if low.startswith("set "):
                    assign = line[4:].strip()
                    if assign.startswith('"') and assign.endswith('"'):
                        assign = assign[1:-1]
                    k, sep, v = assign.partition("=")
                    if not sep or not k.strip():
                        continue
                    v = v.replace("%OSGEO4W_ROOT%", root).replace("%osgeo4w_root%", root)
                    key = k.strip()
                    if key.upper() == "PATH":
                        for seg in v.split(";"):
                            if seg and "%path%" not in seg.lower():
                                path_parts.append(seg)
                    else:
                        env[key] = v
                elif low.startswith("path "):
                    val = line[5:].strip().replace("%OSGEO4W_ROOT%", root).replace("%osgeo4w_root%", root)
                    for seg in val.split(";"):
                        if seg and "%path%" not in seg.lower():
                            path_parts.append(seg)

    # Ensure Python home & GDAL/PROJ defaults exist even if ini scripts were minimal
    if "PYTHONHOME" not in env:
        pys = sorted(glob.glob(os.path.join(root, "apps", "Python3*")))
        if pys:
            env["PYTHONHOME"] = pys[-1]
            path_parts.append(os.path.join(pys[-1], "Scripts"))
    for var, candidates in (
        ("GDAL_DATA", (os.path.join(root, "apps", "gdal", "share", "gdal"), os.path.join(root, "share", "gdal"))),
        ("GDAL_DRIVER_PATH", (os.path.join(root, "apps", "gdal", "lib", "gdalplugins"),)),
        ("PROJ_DATA", (os.path.join(root, "share", "proj"),)),
        ("PROJ_LIB", (os.path.join(root, "share", "proj"),)),
    ):
        if var not in env:
            for c in candidates:
                if os.path.isdir(c):
                    env[var] = c
                    break

    path_parts.append(env.get("PATH", ""))
    env["PATH"] = os.pathsep.join(dict.fromkeys(p for p in path_parts if p))
    env.setdefault("PYTHONUTF8", "1")
    return env


def _parse_probe_stdout(out):
    for line in out.splitlines():
        if line.startswith("@@PROBE@@"):
            return json.loads(line[len("@@PROBE@@") :])
    return None


def probe_candidate(cand):
    """Probe a Python interpreter for GDAL & GTiff compression capabilities."""
    cand = dict(cand)
    # one file per call: the GDAL dialog probes several interpreters at once
    # (threads of one process), and a shared name let one probe delete the
    # script another was about to run
    fd, probe_file = tempfile.mkstemp(prefix="rasteropt_probe_", suffix=".py")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(PROBE_CODE)
    try:
        if cand.get("kind") == "osgeo4w" and cand.get("bat"):
            bat = cand["bat"]
            root = os.path.dirname(os.path.dirname(bat))
            # First try direct Python-constructed OSGeo4W env (fast, avoids cmd/pushd issues)
            direct_env = osgeo4w_env(root)
            res = subprocess.run(
                [cand["python"], probe_file],
                capture_output=True,
                timeout=90,
                env=direct_env,
                stdin=subprocess.DEVNULL,
                creationflags=CREATE_NO_WINDOW,
            )
            info = _parse_probe_stdout(res.stdout.decode("utf-8", "replace"))
            if info and info.get("gdal"):
                cand["env"] = direct_env
                cand["info"] = info
                return cand
            # Fallback: execute o4w_env.bat inside cmd with cwd set to bin/
            cmd = 'cmd /d /s /c "call "{}" >nul 2>&1 && "{}" "{}" --env"'.format(
                bat, cand["python"], probe_file
            )
            res = subprocess.run(
                cmd,
                capture_output=True,
                timeout=90,
                cwd=os.path.dirname(bat),
                stdin=subprocess.DEVNULL,
                creationflags=CREATE_NO_WINDOW,
            )
            out = res.stdout.decode("utf-8", "replace")
            info = _parse_probe_stdout(out)
            if info:
                cand["env"] = info.pop("env", None) or direct_env
                cand["info"] = info
                return cand
            err_text = (res.stderr.decode("utf-8", "replace") or out or "probe failed").strip()
            cand["info"] = {"error": err_text[-300:]}
            return cand

        env = conda_env(cand["root"]) if cand.get("kind") == "conda" else None
        res = subprocess.run(
            [cand["python"], probe_file],
            capture_output=True,
            timeout=90,
            env=env,
            stdin=subprocess.DEVNULL,
            creationflags=CREATE_NO_WINDOW,
        )
        out = res.stdout.decode("utf-8", "replace")
        info = _parse_probe_stdout(out)
        if info:
            info.pop("env", None)
            cand["env"] = env
            cand["info"] = info
            return cand
        err_text = (res.stderr.decode("utf-8", "replace") or out or "probe failed").strip()
        cand["info"] = {"error": err_text[-300:]}
    except Exception as exc:
        cand["info"] = {"error": repr(exc)}
    finally:
        try:
            os.remove(probe_file)
        except OSError:
            pass
    return cand


def candidate_ok(cand):
    info = cand.get("info") or {}
    return bool(info.get("gdal")) and bool(info.get("gtiff"))


def find_gdal_wheel_url(tag, plat):
    """Look up a matching pre-built GDAL wheel from cgohlke/geospatial-wheels."""
    req = urllib.request.Request(
        WHEELS_API,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "Raster-Optimizer",
        },
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    suffix = "-{0}-{0}-{1}.whl".format(tag, plat).lower()
    for asset in data.get("assets", []):
        name = asset.get("name", "").lower()
        if name.startswith("gdal-") and name.endswith(suffix):
            return asset["browser_download_url"], data.get("tag_name", "")
    return None, data.get("tag_name", "")


def find_best_engine(saved=None):
    """Return the first working GDAL engine candidate, preferring saved and COG-capable."""
    if saved and os.path.isfile(saved.get("python", "")):
        c = probe_candidate(dict(saved))
        if candidate_ok(c):
            return c
    fallback = None
    for cand in discover_candidates():
        probed = probe_candidate(cand)
        if candidate_ok(probed):
            if (probed.get("info") or {}).get("cog"):
                return probed
            if fallback is None:
                fallback = probed
    return fallback
