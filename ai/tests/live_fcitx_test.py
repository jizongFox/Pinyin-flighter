"""Live check through the running fcitx5 (DBus front-end, like a GTK/Qt app would).

usage: /usr/bin/python3 tests/live_fcitx_test.py

Each scenario uses a new input context (= a new Rime session, so a fresh typing history):
types a context and commits it with space (predictions then show and are closed by the next letter), then types the pinyin (some with a typo). The candidates are read from
what fcitx5 hands to the GNOME panel (org.kde.impanel2.SetLookupTable), i.e. what would be on
screen. The final pinyin is cancelled with Escape, so nothing else is committed.
"""

import json
import re
import subprocess
import sys
import threading
import time

from gi.repository import Gio, GLib


class PanelMonitor:
    """Latest candidate list fcitx5 sends to the on-screen panel."""

    def __init__(self):
        self.latest: list[str] = []
        self.proc = subprocess.Popen(
            ["busctl", "--user", "monitor", "--json=short",
             "--match", "type='method_call',interface='org.kde.impanel2',member='SetLookupTable'"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        threading.Thread(target=self._read, daemon=True).start()
        time.sleep(0.5)

    def _read(self):
        for line in self.proc.stdout:
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if msg.get("member") == "SetLookupTable":
                self.latest = msg["payload"]["data"][1]

    def stop(self):
        self.proc.terminate()


panel = PanelMonitor()

FCITX = "org.fcitx.Fcitx5"
CLIENT_SIDE_PANEL = 1 << 39  # fcitx::CapabilityFlag::ClientSideInputPanel
PREEDIT = 1 << 1 | 1 << 4    # Preedit | FormattedPreedit
ESCAPE = 0xFF1B

bus = Gio.bus_get_sync(Gio.BusType.SESSION)


def call(path, iface, method, args=None, sig=None):
    return bus.call_sync(FCITX, path, iface, method, args, GLib.VariantType(sig) if sig else None,
                         Gio.DBusCallFlags.NONE, 5000, None)


def pump(seconds=0.05):
    ctx = GLib.MainContext.default()
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        ctx.iteration(False)
        time.sleep(0.005)


class InputContext:
    def __init__(self):
        path, _ = call("/org/freedesktop/portal/inputmethod", "org.fcitx.Fcitx.InputMethod1", "CreateInputContext",
                       GLib.Variant("(a(ss))", ([("program", "aipinyin-live-test")],)), "(oay)").unpack()
        self.path, self.commits, self.cands = path, [], []
        bus.signal_subscribe(FCITX, "org.fcitx.Fcitx.InputContext1", None, path, None,
                             Gio.DBusSignalFlags.NONE, self.on_signal)
        self.ic("SetCapability", GLib.Variant("(t)", (CLIENT_SIDE_PANEL | PREEDIT,)))
        self.ic("FocusIn")
        call("/controller", "org.fcitx.Fcitx.Controller1", "Activate")
        pump(0.3)

    def ic(self, method, args=None, sig=None):
        return call(self.path, "org.fcitx.Fcitx.InputContext1", method, args, sig)

    def on_signal(self, _conn, _sender, _path, _iface, name, params):
        if name == "CommitString":
            self.commits.append(params.unpack()[0])
        elif name == "UpdateClientSideUI":
            self.cands = [text for _label, text in params.unpack()[4]]

    def key(self, keyval) -> float:
        t = time.perf_counter()
        self.ic("ProcessKeyEvent", GLib.Variant("(uuubu)", (keyval, 0, 0, False, 0)), "(b)")
        ms = (time.perf_counter() - t) * 1000
        self.ic("ProcessKeyEvent", GLib.Variant("(uuubu)", (keyval, 0, 0, True, 0)), "(b)")
        return ms

    def type(self, text) -> list[float]:
        lat = [self.key(ord(c)) for c in text]
        pump(0.2)
        return lat

    def close(self):
        self.key(ESCAPE)
        self.ic("FocusOut")
        self.ic("DestroyIC")


def scenario(name, context_py, expect_first, typed="dongliang", within=1):
    ic = InputContext()
    try:
        cur = call("/controller", "org.fcitx.Fcitx.Controller1", "CurrentInputMethod", sig="(s)").unpack()[0]
        if context_py:
            ic.type(context_py)
            ic.key(ord(" "))
            pump(0.3)
        panel.latest = []
        lat = ic.type(typed)
        time.sleep(0.3)
        cands = panel.latest
        texts = [re.sub(r" 〔[a-z]+〕$", "", c) for c in cands]  # the panel shows a correction's pinyin after it
        ok = expect_first in texts[:within]
        print(f"{'PASS' if ok else 'FAIL'}  {name}: im={cur} committed={ic.commits} "
              f"on-screen candidates={cands[:4]}  per-key ms max={max(lat):.1f} mean={sum(lat) / len(lat):.1f}")
        return ok
    finally:
        ic.close()


def prediction_scenario():
    """联想: after committing with space, predictions are on screen; space then reaches the application."""
    ic = InputContext()
    try:
        ic.type("kaihui")
        panel.latest = []
        ms = ic.key(ord(" "))
        pump(0.3)
        preds = list(panel.latest)
        handled = ic.ic("ProcessKeyEvent", GLib.Variant("(uuubu)", (ord(" "), 0, 0, False, 0)), "(b)").unpack()[0]
        ic.ic("ProcessKeyEvent", GLib.Variant("(uuubu)", (ord(" "), 0, 0, True, 0)), "(b)")
        pump(0.3)
        ok = ic.commits == ["开会"] and len(preds) >= 3 and not handled and not ic.cands
        print(f"{'PASS' if ok else 'FAIL'}  联想: kaihui + space → predictions on screen={preds[:5]} "
              f"(commit key {ms:.1f} ms); space then passed to the app={not handled}, committed={ic.commits}")
        return ok
    finally:
        ic.close()


try:
    results = [
        prediction_scenario(),
        scenario("量化交易 → dongliang", "lianghuajiaoyi", "动量"),
        scenario("年轻人是国家的 → dongliang", "nianqingrenshiguojiade", "栋梁"),
        scenario("no context → dongliang", "", "栋梁"),
        scenario("typo: 今天 → wanshan (missing g), in the first two", "jintian", "晚上", typed="wanshan", within=2),
        scenario("typo: zuohou (o for i), in the first two", "", "最后", typed="zuohou", within=2),
        scenario("clean: 今天 → wanshang", "jintian", "晚上", typed="wanshang"),
    ]
finally:
    panel.stop()
sys.exit(0 if all(results) else 1)
