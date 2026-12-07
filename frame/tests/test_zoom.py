"""frame/host.py ZOOM_WHEEL (P38-11): Shift+wheel zooms any page the frame loads. The injected script runs under node in a
vm sandbox with a stubbed window, document and localStorage, so what is pinned is its behavior, not its text. No Frame and
no WebView2; the real notch is the owner's wheel on the frame.

    frame\\.venv\\Scripts\\python -m unittest frame.tests.test_zoom
"""
import json
import os
import shutil
import subprocess
import unittest

from frame import host

NODE = shutil.which("node")

# A page's own handler (the code map's stage zoom) is the first listener a wheel meets, and it calls preventDefault: the
# `owned` event says so before the window's listener sees it, as the bubbling order delivers it.
HARNESS = r"""
const vm = require("vm");
const snippet = process.env.ZOOM_JS, seed = JSON.parse(process.env.ZOOM_SEED);
const store = new Map(Object.entries(seed)), listeners = [], root = {style: {}};
const sandbox = {
  location: {origin: "http://127.0.0.1:8787", pathname: "/"},
  document: {documentElement: root},
  localStorage: {getItem: (k) => (store.has(k) ? store.get(k) : null), setItem: (k, v) => store.set(k, v)},
  addEventListener: (type, fn, opts) => listeners.push({type, fn, opts}),
};
sandbox.window = sandbox;
vm.createContext(sandbox);
const install = () => vm.runInContext(snippet, sandbox);
const wheel = (props, owned = false) => {
  const e = {shiftKey: false, ctrlKey: false, altKey: false, deltaX: 0, deltaY: 0, defaultPrevented: owned, prevented: false,
            preventDefault() { this.prevented = true; }, ...props};
  listeners.filter((l) => l.type === "wheel").forEach((l) => l.fn(e));
  return e.prevented;
};
install();
const out = {};
const zoom = () => root.style.zoom;
out.listener = listeners.map((l) => ({type: l.type, opts: l.opts}));
out.start = zoom() ?? null;
out.up = [wheel({shiftKey: true, deltaY: -100}), zoom(), store.get("tsar.zoom:http://127.0.0.1:8787/")];
out.down = [wheel({shiftKey: true, deltaY: 100}), zoom()];
out.downOnX = [wheel({shiftKey: true, deltaX: 100}), zoom()];            // Chromium moves a shift notch to deltaX
out.plain = [wheel({deltaY: -100}), zoom()];
out.ctrl = [wheel({shiftKey: true, ctrlKey: true, deltaY: -100}), zoom()];
out.alt = [wheel({shiftKey: true, altKey: true, deltaY: -100}), zoom()];
out.noDelta = [wheel({shiftKey: true}), zoom()];
out.owned = [wheel({shiftKey: true, deltaY: -100}, true), zoom()];       // the code map's stage handler already took it
for (let i = 0; i < 40; i++) wheel({shiftKey: true, deltaY: -100});
out.max = zoom();
for (let i = 0; i < 80; i++) wheel({shiftKey: true, deltaY: 100});
out.min = zoom();
install();
out.listenersAfterReinstall = listeners.length;
out.saved = store.get("tsar.zoom:http://127.0.0.1:8787/");
console.log(JSON.stringify(out));
"""

RESTORE = r"""
const vm = require("vm");
const snippet = process.env.ZOOM_JS, seed = process.env.ZOOM_SEED, path = process.env.ZOOM_PATH;
const root = {style: {}};
vm.runInContext(snippet, vm.createContext({
  location: {origin: "http://127.0.0.1:8787", pathname: path}, document: {documentElement: root},
  localStorage: {getItem: (k) => (k === "tsar.zoom:http://127.0.0.1:8787/saved" ? seed : null), setItem() { throw new Error("full"); }},
  addEventListener() {}, window: {},
}));
console.log(JSON.stringify(root.style.zoom ?? null));
"""


def run(script, seed, path=""):
    env = {**os.environ, "ZOOM_JS": host.ZOOM_WHEEL, "ZOOM_SEED": seed, "ZOOM_PATH": path}
    done = subprocess.run([NODE, "-e", script], capture_output=True, text=True, timeout=30, env=env)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


@unittest.skipUnless(NODE, "node is the instrument that runs the page script")
class ZoomWheel(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.out = run(HARNESS, "{}")

    def test_it_is_one_bubble_phase_non_passive_wheel_listener_so_a_pages_own_preventDefault_is_seen(self):
        self.assertEqual(self.out["listener"], [{"type": "wheel", "opts": {"passive": False}}])     # no `capture`: it runs after the stage's
        self.assertEqual(self.out["listenersAfterReinstall"], 1)                                      # every load runs the script once more

    def test_shift_wheel_steps_ten_percent_each_way_and_stops_the_browser_s_own_scroll(self):
        self.assertIsNone(self.out["start"])
        self.assertEqual(self.out["up"], [True, 1.1, "1.1"])
        self.assertEqual(self.out["down"], [True, 1])
        self.assertEqual(self.out["downOnX"], [True, 0.91])                                           # the notch Chromium reports on deltaX

    def test_a_wheel_that_is_not_a_plain_shift_wheel_is_left_alone(self):
        for name in ("plain", "ctrl", "alt", "noDelta"):
            with self.subTest(name):
                self.assertEqual(self.out[name], [False, 0.91])

    def test_a_wheel_a_page_already_took_is_not_zoomed_again(self):
        self.assertEqual(self.out["owned"], [False, 0.91])

    def test_the_zoom_is_clamped_and_the_last_value_is_what_is_kept(self):
        self.assertEqual((self.out["max"], self.out["min"]), (2, 0.5))
        self.assertEqual(self.out["saved"], "0.5")

    def test_a_kept_zoom_is_put_back_on_load_and_a_bad_or_unreadable_one_is_not(self):
        for seed, want in (("1.5", 1.5), ("9", 2), ("0.1", 0.5), ("junk", None), ("0", None)):
            with self.subTest(seed):
                self.assertEqual(run(RESTORE, seed, "/saved"), want)
        self.assertIsNone(run(RESTORE, "1.5", "/other"))                          # per page, not per origin

    def test_the_script_touches_no_network_and_reads_nothing_but_its_own_key(self):
        for banned in ("fetch(", "XMLHttpRequest", "cookie", "innerText", ".value"):
            self.assertNotIn(banned, host.ZOOM_WHEEL)


if __name__ == "__main__":
    unittest.main()
