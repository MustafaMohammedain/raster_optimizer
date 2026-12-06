"""Double-click to launch Raster Optimizer.

Keep the `rasteropt` folder next to this file. Drop raster files or folders
onto this .pyw (or use "Open with") to launch with them queued.
"""
import os
import sys
import traceback

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    from rasteropt.app import main
    main()
except Exception:
    message = traceback.format_exc()
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(0, message, "Raster Optimizer", 0x10)
    except Exception:
        print(message, file=sys.stderr)
