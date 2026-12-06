"""A small SDK for RustGIS process plugins in Python: the protocol, so a plugin is a function.

RustGIS starts the plugin's program once per command or tool call. It writes the request on
standard input; the program sends host requests and log lines, then its result, one JSON
object per line on standard output (RustGIS's docs/plugins.md, "Process plugins"). This module
does that. Keep it beside main.py: it needs nothing but the standard library.
"""

from __future__ import annotations

import base64
import json
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

__all__ = ["ABI", "Node", "Panel", "PluginError", "Request", "ToolOutput", "geojson", "host", "serve"]

ABI = 1
MANIFEST = Path(__file__).resolve().parent / "plugin.json"


class PluginError(Exception):
    """An error RustGIS answered to a host request."""


class _Transport:
    """The lines to and from RustGIS: standard input and the real standard output."""

    def __init__(self) -> None:
        self.input = sys.stdin
        self.output = sys.stdout

    def send(self, message: dict) -> None:
        self.output.write(json.dumps(message, ensure_ascii=False, separators=(",", ":")) + "\n")
        self.output.flush()

    def call(self, op: str, params: dict) -> Any:
        self.send({"call": {"op": op, "params": params}})
        line = self.input.readline()
        if not line:
            raise PluginError("RustGIS closed the connection")
        reply = json.loads(line)
        if "error" in reply:
            raise PluginError(str(reply["error"]))
        return reply.get("ok")


class _Host:
    """Requests to RustGIS. Commands can make them; tools can only log and report progress."""

    def __init__(self) -> None:
        self.transport: Any = _Transport()

    def call(self, op: str, params: dict | None = None) -> Any:
        return self.transport.call(op, params or {})

    def run(self, command: str, params: dict | None = None) -> Any:
        return self.call(command, params)

    def layers(self) -> list[dict]:
        return self.call("host.layers") or []

    def features(self, layer: str, selected: bool = False, limit: int | None = None) -> dict:
        params: dict[str, Any] = {"layer": layer, "selected": selected}
        if limit is not None:
            params["limit"] = limit
        return self.call("host.features", params)

    def view(self) -> dict:
        return self.call("host.view")

    def notify(self, text: str, error: bool = False) -> None:
        self.call("host.notify", {"text": text, "error": error})

    def add_layer(self, name: str, feature_collection: dict) -> Any:
        return self.call("host.addLayer", {"name": name, "geojson": feature_collection})

    def fetch(self, url: str) -> dict:
        return self.call("host.fetch", {"url": url})

    def log(self, text: str) -> None:
        self.transport.send({"log": text})

    def progress(self, text: str) -> None:
        self.transport.send({"progress": text})


host = _Host()


class Request:
    """A request from RustGIS: a command or a tool to run."""

    def __init__(self, raw: dict) -> None:
        self.kind: str = raw.get("kind", "command")
        self.id: str = raw.get("id", "")
        self.params: dict = raw.get("params") or {}
        self.layers: dict = raw.get("layers") or {}
        self.files: dict = raw.get("files") or {}
        self.lang: str = raw.get("lang") or "en"
        panel = raw.get("panel") or {}
        self.panel: dict = panel.get("values") or {}
        self.panel_changed: list[str] = panel.get("changed") or []

    def features(self, param: str) -> list[dict]:
        name = self.params.get(param)
        if not name:
            raise ValueError(f"'{param}' is required")
        if name not in self.layers:
            raise ValueError(f"no layer named '{name}'")
        return self.layers[name].get("features") or []

    def file(self, param: str) -> tuple[str, bytes]:
        f = self.files.get(param)
        if not f:
            raise ValueError(f"'{param}' is required")
        return f.get("name", "file"), base64.b64decode(f.get("data", ""))

    def tr(self, text: str, **args: Any) -> str:
        out = _translate(_i18n(), self.lang, text) or text
        for k, v in args.items():
            out = out.replace("{" + k + "}", str(v))
        return out

    def changed(self, widget: str) -> bool:
        return widget in self.panel_changed


_I18N: dict | None = None


def _i18n() -> dict:
    global _I18N
    if _I18N is None:
        try:
            _I18N = json.loads(MANIFEST.read_text(encoding="utf-8")).get("i18n") or {}
        except (OSError, ValueError):
            _I18N = {}
    return _I18N


def _translate(i18n: dict, lang: str, text: str) -> str | None:
    def base(code: str) -> str:
        return code.replace("_", "-").split("-")[0].lower()

    for want in (lambda k: k.lower() == lang.lower(), lambda k: k.lower() == base(lang), lambda k: base(k) == base(lang)):
        for code, table in i18n.items():
            if want(code) and isinstance(table, dict) and table.get(text):
                return table[text]
    return None


class ToolOutput:
    """What a tool returns: new layers and tables, or a selection, and messages."""

    def __init__(self) -> None:
        self._layers: list[dict] = []
        self._tables: list[dict] = []
        self._selection: dict | None = None
        self._messages: list[str] = []

    def layer(self, name: str, feature_collection: dict) -> ToolOutput:
        self._layers.append({"name": name, "geojson": feature_collection})
        return self

    def table(self, name: str, feature_collection: dict) -> ToolOutput:
        self._tables.append({"name": name, "geojson": feature_collection})
        return self

    def select(self, layer: str, rows: list[int]) -> ToolOutput:
        self._selection = {"layer": layer, "rows": list(rows)}
        return self

    def message(self, text: str) -> ToolOutput:
        self._messages.append(text)
        return self

    def to_dict(self) -> dict:
        out: dict[str, Any] = {"layers": self._layers, "tables": self._tables, "messages": self._messages}
        if self._selection is not None:
            out["selection"] = self._selection
        return out


@dataclass
class Node:
    id: str
    label: str
    count: int | None = None
    children: list[Node] = field(default_factory=list)

    def to_dict(self) -> dict:
        out: dict[str, Any] = {"id": self.id, "label": self.label}
        if self.count is not None:
            out["count"] = self.count
        if self.children:
            out["children"] = [c.to_dict() for c in self.children]
        return out


class Panel:
    def __init__(self) -> None:
        self.values: dict[str, Any] = {}
        self.items: dict[str, dict] = {}

    def value(self, widget: str, value: bool | int | str | None) -> Panel:
        self.values[widget] = value
        return self

    def text(self, widget: str, text: str) -> Panel:
        return self._item(widget, text=text)

    def label(self, widget: str, label: str | None) -> Panel:
        return self._item(widget, label=label)

    def enabled(self, widget: str, enabled: bool) -> Panel:
        return self._item(widget, enabled=enabled)

    def visible(self, widget: str, visible: bool) -> Panel:
        return self._item(widget, visible=visible)

    def slider(self, widget: str, lo: int, hi: int, labels: list[str] | None = None) -> Panel:
        fields: dict[str, Any] = {"min": lo, "max": hi}
        if labels:
            fields["labels"] = labels
        return self._item(widget, **fields)

    def nodes(self, widget: str, nodes: Iterable[Node]) -> Panel:
        return self._item(widget, nodes=[n.to_dict() for n in nodes])

    def _item(self, widget: str, **fields: Any) -> Panel:
        self.items.setdefault(widget, {}).update(fields)
        return self

    def to_dict(self) -> dict:
        return {"values": self.values, "items": self.items}

    def answer(self, answer: dict | None = None) -> dict:
        return {**(answer or {}), "panel": self.to_dict()}


class geojson:  # noqa: N801
    @staticmethod
    def collection(features: list[dict]) -> dict:
        return {"type": "FeatureCollection", "features": features}

    @staticmethod
    def feature(geometry: dict | None, properties: dict | None = None) -> dict:
        return {"type": "Feature", "geometry": geometry, "properties": properties or {}}

    @staticmethod
    def point(x: float, y: float) -> dict:
        return {"type": "Point", "coordinates": [x, y]}

    @staticmethod
    def polygon(ring: list[list[float]]) -> dict:
        ring = [list(p) for p in ring]
        if ring and ring[0] != ring[-1]:
            ring.append(ring[0])
        return {"type": "Polygon", "coordinates": [ring]}

    @staticmethod
    def positions(geometry: dict | None) -> list[list[float]]:
        out: list[list[float]] = []

        def walk(c: Any) -> None:
            if isinstance(c, list) and c and isinstance(c[0], (int, float)):
                out.append(c[:2])
            elif isinstance(c, list):
                for x in c:
                    walk(x)

        if geometry:
            if geometry.get("type") == "GeometryCollection":
                for g in geometry.get("geometries") or []:
                    out += geojson.positions(g)
            else:
                walk(geometry.get("coordinates"))
        return out


def _result(value: Any) -> Any:
    if isinstance(value, (ToolOutput, Panel)):
        return value.to_dict()
    return value


def serve(handler: Callable[[Request], Any]) -> None:
    transport = host.transport
    line = transport.input.readline()
    try:
        raw = json.loads(line)
    except ValueError as e:
        transport.send({"error": f"unreadable request: {e}"})
        return
    stdout, sys.stdout = sys.stdout, sys.stderr
    try:
        message = {"ok": _result(handler(Request(raw)))}
    except Exception as e:  # noqa: BLE001
        message = {"error": str(e) or type(e).__name__}
    finally:
        sys.stdout = stdout
    transport.send(message)
