"""Authenticated, frame-owned pipe for viewing and acting in live TSaR WebView windows."""
import base64
import ctypes
import ctypes.wintypes as W
import http.client
import io
import json
import multiprocessing.connection
import os
import secrets
import threading
import time
import urllib.request

from PIL import Image



class BrokerError(ValueError):
    pass


class Point(ctypes.Structure):
    _fields_ = [("x", W.LONG), ("y", W.LONG)]


class KeyInput(ctypes.Structure):
    _fields_ = [("wVk", W.WORD), ("wScan", W.WORD), ("dwFlags", W.DWORD), ("time", W.DWORD),
                ("dwExtraInfo", ctypes.c_size_t)]


class MouseInput(ctypes.Structure):
    _fields_ = [("dx", W.LONG), ("dy", W.LONG), ("mouseData", W.DWORD), ("dwFlags", W.DWORD),
                ("time", W.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class InputUnion(ctypes.Union):
    _fields_ = [("ki", KeyInput), ("mi", MouseInput)]


class Input(ctypes.Structure):
    _fields_ = [("type", W.DWORD), ("u", InputUnion)]


class BitmapInfoHeader(ctypes.Structure):
    _fields_ = [("biSize", W.DWORD), ("biWidth", W.LONG), ("biHeight", W.LONG),
                ("biPlanes", W.WORD), ("biBitCount", W.WORD), ("biCompression", W.DWORD),
                ("biSizeImage", W.DWORD), ("biXPelsPerMeter", W.LONG), ("biYPelsPerMeter", W.LONG),
                ("biClrUsed", W.DWORD), ("biClrImportant", W.DWORD)]


class BitmapInfo(ctypes.Structure):
    _fields_ = [("bmiHeader", BitmapInfoHeader)]


MOUSE_LEFT_DOWN, MOUSE_LEFT_UP = 0x0002, 0x0004
KEYEVENTF_EXTENDEDKEY, KEYEVENTF_KEYUP, KEYEVENTF_UNICODE = 0x1, 0x2, 0x4
GA_ROOT = 2
PW_RENDERFULLCONTENT = 0x2
MAX_TYPE = 500
PROBE_S = 2
# The most a request may have spent (room liveness probes, window checks, the page guard) before the broker will still send input.
# The client gives up at 3 s, so a later send could land after the caller was told it failed and invite a duplicate retry. This
# bounds the broker's own work; it is not a delivery guarantee. Not covered: a request queued behind a blocked handle, and the gap
# between the final check and SendInput. HOME broker/client protocol; TRIGGER observed late input after this bound.
INPUT_BUDGET_S = 2.5
# key name -> (virtual key, extended). No chords: a key press carries no modifier.
KEYS = {"Enter": (0x0D, False), "Tab": (0x09, False), "Escape": (0x1B, False), "Backspace": (0x08, False),
        "ArrowLeft": (0x25, True), "ArrowUp": (0x26, True), "ArrowRight": (0x27, True), "ArrowDown": (0x28, True)}
# The one word that issues the owner's overrule when typed into its box. A single type call containing it is refused. Per call only:
# text assembled across several calls is not caught, and nothing here permits assembling it.
FORBIDDEN_TEXT = "chimichanga"

# Run in the target WebView in the same broker call as the input. Answers JSON {ok, reason, tag, id}; anything else refuses.
# A secret-shaped target is a password or one-time-code field, or anything inside an iframe/frame/object/embed (where a
# human-verification widget lives). `where` is "point" (click: the element under the pixel) or "focus" (type/key: the focused
# element, which must also take text).
GUARD_JS = """(function(where, x, y){
  function refuse(reason, el){ return JSON.stringify({ok: false, reason: reason, tag: el && el.tagName || null, id: el && el.id || null}); }
  if (window.self !== window.top) return refuse("the page is itself inside a frame", null);
  var el;
  if (where === "point") {
    var r = window.devicePixelRatio || 1;
    el = document.elementFromPoint(x / r, y / r);
  } else {
    el = document.activeElement;
    while (el && el.shadowRoot && el.shadowRoot.activeElement) el = el.shadowRoot.activeElement;
  }
  if (!el) return refuse("no element at the target", null);
  if (/^(IFRAME|FRAME|OBJECT|EMBED)$/.test(el.tagName)) return refuse("a framed page is never driven", el);
  for (var n = el, d = 0; n && d < 64; n = n.parentElement, d++) {
    if (n.tagName === "INPUT" || n.tagName === "TEXTAREA") {
      var type = (n.getAttribute("type") || "text").toLowerCase();
      var ac = (n.getAttribute("autocomplete") || "").toLowerCase();
      if (type === "password" || ac.indexOf("password") >= 0 || ac.indexOf("one-time-code") >= 0)
        return refuse("a password or one-time-code field", n);
    }
  }
  if (where === "focus") {
    var t = el.tagName, ty = (el.getAttribute("type") || "text").toLowerCase();
    var text = (t === "INPUT" && ["text", "search", "url", "tel", "email", "number"].indexOf(ty) >= 0) || t === "TEXTAREA" || el.isContentEditable === true;
    if (!text) return refuse("the focused element does not take text", el);
  }
  return JSON.stringify({ok: true, tag: el.tagName, id: el.id || null});
})"""


class Windows:
    """The native operations, kept separate so refusal paths can be tested without input."""

    def __init__(self):
        self.u32 = ctypes.windll.user32
        self.u32.GetForegroundWindow.restype = W.HWND
        self.u32.GetAncestor.restype = W.HWND

    def checked(self, window, focus=False):
        native = getattr(window, "native", None)
        webview = getattr(native, "webview", None)
        if native is None or webview is None:
            raise BrokerError("frame window or WebView is closed")
        hwnd, child = int(native.Handle.ToInt64()), int(webview.Handle.ToInt64())
        if not hwnd or not child or not self.u32.IsWindow(W.HWND(hwnd)) or not self.u32.IsWindow(W.HWND(child)):
            raise BrokerError("frame HWND is gone")
        pid = W.DWORD()
        self.u32.GetWindowThreadProcessId(W.HWND(hwnd), ctypes.byref(pid))
        if pid.value != os.getpid() or int(self.u32.GetAncestor(W.HWND(child), GA_ROOT)) != hwnd:
            raise BrokerError("frame HWND belongs to another process or window")
        if focus:
            foreground = self.u32.GetForegroundWindow()
            if not foreground:
                raise BrokerError("no foreground window (locked or switching)")
            if int(self.u32.GetAncestor(foreground, GA_ROOT) or 0) != hwnd:
                raise BrokerError("target frame is not foreground")
        rect = W.RECT()
        if not self.u32.GetClientRect(W.HWND(child), ctypes.byref(rect)):
            raise BrokerError("WebView client bounds unavailable")
        width, height = rect.right - rect.left, rect.bottom - rect.top
        if width < 1 or height < 1:
            raise BrokerError("WebView client is empty")
        return hwnd, child, width, height

    def click(self, child, x, y):
        pt = Point(x, y)
        if not self.u32.ClientToScreen(W.HWND(child), ctypes.byref(pt)) or not self.u32.SetCursorPos(pt.x, pt.y):
            raise BrokerError("could not position pointer in WebView")
        seq = (Input * 2)()
        seq[0].type, seq[0].u.mi = 0, MouseInput(0, 0, 0, MOUSE_LEFT_DOWN, 0, 0)
        seq[1].type, seq[1].u.mi = 0, MouseInput(0, 0, 0, MOUSE_LEFT_UP, 0, 0)
        if self.u32.SendInput(2, seq, ctypes.sizeof(Input)) != 2:
            raise BrokerError("click input was not fully sent")

    def _send_keys(self, events):
        """events: (vk, scan, flags) triples, sent in one SendInput so a partial send is detected."""
        seq = (Input * len(events))()
        for slot, (vk, scan, flags) in zip(seq, events):
            slot.type, slot.u.ki = 1, KeyInput(vk, scan, flags, 0, 0)
        if self.u32.SendInput(len(events), seq, ctypes.sizeof(Input)) != len(events):
            raise BrokerError("key input was not fully sent")

    def type_text(self, text):
        """Printable text as Unicode key events (UTF-16 units), no virtual keys and no modifiers."""
        units = text.encode("utf-16-le")
        events = []
        for i in range(0, len(units), 2):
            unit = int.from_bytes(units[i:i + 2], "little")
            events += [(0, unit, KEYEVENTF_UNICODE), (0, unit, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP)]
        self._send_keys(events)

    def press(self, key):
        vk, extended = KEYS[key]
        flags = KEYEVENTF_EXTENDEDKEY if extended else 0
        self._send_keys([(vk, 0, flags), (vk, 0, flags | KEYEVENTF_KEYUP)])

    @staticmethod
    def _encode_capture(image, client_box, expected_size):
        image = image.crop(client_box).convert("RGB")
        if image.size != expected_size:
            raise BrokerError("PrintWindow client capture has wrong dimensions")
        if all(low == high for low, high in image.getextrema()):
            raise BrokerError("PrintWindow(PW_RENDERFULLCONTENT) returned a uniform RGB image")
        out = io.BytesIO()
        image.save(out, format="PNG")
        return out.getvalue()

    @staticmethod
    def screenshot(child, width, height):
        u32, gdi = ctypes.windll.user32, ctypes.windll.gdi32
        u32.GetWindowRect.argtypes = [W.HWND, ctypes.POINTER(W.RECT)]
        u32.ClientToScreen.argtypes = [W.HWND, ctypes.POINTER(Point)]
        u32.GetWindowDC.argtypes = [W.HWND]
        u32.GetWindowDC.restype = ctypes.c_void_p
        u32.PrintWindow.argtypes = [W.HWND, ctypes.c_void_p, W.UINT]
        u32.ReleaseDC.argtypes = [W.HWND, ctypes.c_void_p]
        gdi.CreateCompatibleDC.argtypes = [ctypes.c_void_p]
        gdi.CreateCompatibleDC.restype = ctypes.c_void_p
        gdi.CreateDIBSection.argtypes = [ctypes.c_void_p, ctypes.POINTER(BitmapInfo), W.UINT,
                                         ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p, W.DWORD]
        gdi.CreateDIBSection.restype = ctypes.c_void_p
        gdi.SelectObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        gdi.SelectObject.restype = ctypes.c_void_p
        gdi.DeleteObject.argtypes = [ctypes.c_void_p]
        gdi.DeleteDC.argtypes = [ctypes.c_void_p]

        window_rect = W.RECT()
        client_origin = Point(0, 0)
        if not u32.GetWindowRect(W.HWND(child), ctypes.byref(window_rect)) \
                or not u32.ClientToScreen(W.HWND(child), ctypes.byref(client_origin)):
            raise BrokerError("WebView client position unavailable for PrintWindow")
        bitmap_width = window_rect.right - window_rect.left
        bitmap_height = window_rect.bottom - window_rect.top
        left = client_origin.x - window_rect.left
        top = client_origin.y - window_rect.top
        if bitmap_width < 1 or bitmap_height < 1 or left < 0 or top < 0 \
                or left + width > bitmap_width or top + height > bitmap_height:
            raise BrokerError("WebView client is outside PrintWindow bitmap")

        info = BitmapInfo()
        info.bmiHeader.biSize = ctypes.sizeof(BitmapInfoHeader)
        info.bmiHeader.biWidth = bitmap_width
        info.bmiHeader.biHeight = -bitmap_height  # top-down BGRA pixels
        info.bmiHeader.biPlanes = 1
        info.bmiHeader.biBitCount = 32
        bits = ctypes.c_void_p()
        window_dc = memory_dc = bitmap = old_bitmap = None
        try:
            window_dc = u32.GetWindowDC(W.HWND(child))
            if not window_dc:
                raise BrokerError("PrintWindow could not get WebView DC")
            memory_dc = gdi.CreateCompatibleDC(window_dc)
            if not memory_dc:
                raise BrokerError("PrintWindow could not create memory DC")
            bitmap = gdi.CreateDIBSection(window_dc, ctypes.byref(info), 0, ctypes.byref(bits), None, 0)
            if not bitmap or not bits.value:
                raise BrokerError("PrintWindow could not create bitmap")
            old_bitmap = gdi.SelectObject(memory_dc, bitmap)
            if not old_bitmap or old_bitmap == ctypes.c_void_p(-1).value:
                raise BrokerError("PrintWindow could not select bitmap")
            if not u32.PrintWindow(W.HWND(child), memory_dc, PW_RENDERFULLCONTENT):
                raise BrokerError("PrintWindow(PW_RENDERFULLCONTENT) failed")
            pixels = ctypes.string_at(bits, bitmap_width * bitmap_height * 4)
            image = Image.frombytes("RGB", (bitmap_width, bitmap_height), pixels, "raw", "BGRX")
            return Windows._encode_capture(image, (left, top, left + width, top + height), (width, height))
        finally:
            if old_bitmap and old_bitmap != ctypes.c_void_p(-1).value:
                gdi.SelectObject(memory_dc, old_bitmap)
            if bitmap:
                gdi.DeleteObject(bitmap)
            if memory_dc:
                gdi.DeleteDC(memory_dc)
            if window_dc:
                u32.ReleaseDC(W.HWND(child), window_dc)


class Broker:
    def __init__(self, frame, native=None, room_alive=None):
        self.frame, self.native = frame, native or Windows()
        self.room_alive = room_alive or self._room_alive
        self.clock = time.monotonic          # injectable so the input budget can be tested without waiting
        self.key = secrets.token_bytes(32)
        self.address = rf"\\.\pipe\tsar-frame-{os.getpid()}-{secrets.token_hex(8)}"
        self.listener = None
        self.stop = threading.Event()

    def _room_alive(self):
        """True when any registered up room answers: the room the window shows, else another. Not the start home, which a room
        outliving it should not close frame control; no room up, or an unreadable room list, is False."""
        for origin in self.frame.live_origins():
            try:
                with urllib.request.urlopen(origin, timeout=1) as response:
                    if response.status == 200:
                        return True
            except (OSError, ValueError, http.client.HTTPException):    # a malformed reply from one origin must not hide a live one
                continue
        return False

    def start(self):
        self.listener = multiprocessing.connection.Listener(self.address, family="AF_PIPE", authkey=self.key)
        threading.Thread(target=self._serve, name="frame-broker", daemon=True).start()
        return {"address": self.address, "key": self.key.hex()}

    def close(self):
        self.stop.set()
        if self.listener:
            self.listener.close()

    def _serve(self):
        while not self.stop.is_set():
            try:
                conn = self.listener.accept()
            except multiprocessing.AuthenticationError:     # a client with a stale or wrong key: refuse it and keep serving, unless close() is what ended the accept
                if self.stop.is_set():
                    return
                continue
            except (OSError, EOFError):
                return
            with conn:
                try:
                    if not conn.poll(3):
                        raise BrokerError("request timed out")
                    conn.send({"ok": True, "result": self.handle(conn.recv())})
                except Exception as e:  # noqa: BLE001 - one malformed request cannot stop the broker thread
                    try:
                        conn.send({"ok": False, "error": str(e)})
                    except (OSError, EOFError):
                        pass

    def _window(self, target):
        if not isinstance(target, dict) or set(target) != {"hwnd", "url"} or type(target["hwnd"]) is not int \
                or not isinstance(target["url"], str):
            raise BrokerError("target needs exact hwnd and url from frame_windows")
        with self.frame.pop_lock:
            windows = [self.frame.window, *self.frame.popouts.values()]
        for window in windows:
            native = getattr(window, "native", None)
            if native is None or int(native.Handle.ToInt64()) != target["hwnd"]:
                continue
            try:
                url = window.get_current_url()
            except Exception as e:
                raise BrokerError("target URL unavailable") from e
            if url != target["url"] or self.frame.allowed(url) is None:
                raise BrokerError("target URL or origin changed")
            return window, url
        raise BrokerError("target is no longer a frame window")

    @staticmethod
    def _guard(window, where, x=0, y=0):
        """Run GUARD_JS in the target page and return its {tag, id}. Fail-closed: a page that errors, hangs past PROBE_S, or
        answers anything but {ok: true} refuses the input. evaluate_js blocks the caller, so it runs on a worker we can give up on."""
        box = []

        def run():
            try:
                box.append(window.evaluate_js(f"{GUARD_JS}({where!r}, {int(x)}, {int(y)})"))
            except Exception as e:  # noqa: BLE001 - any page failure is a refusal
                box.append(e)
        worker = threading.Thread(target=run, name="frame-guard", daemon=True)
        worker.start()
        worker.join(PROBE_S)
        if not box:
            raise BrokerError("input refused: the page did not answer the safety check")
        try:
            verdict = json.loads(box[0])
        except (TypeError, ValueError):
            raise BrokerError("input refused: the page's safety check failed") from None
        if not isinstance(verdict, dict) or verdict.get("ok") is not True:
            reason = verdict.get("reason") if isinstance(verdict, dict) else None
            raise BrokerError(f"input refused: {reason if isinstance(reason, str) else 'unrecognised safety answer'}")
        return {"tag": verdict.get("tag"), "id": verdict.get("id")}

    def _ready(self, window, started):
        """The last gate before input: the target must still be the foreground frame (the page guard can be slow, and focus may have
        moved), and the request must still be inside INPUT_BUDGET_S counted from its entry. -> checked()'s hwnd, child, width, height."""
        ready = self.native.checked(window, focus=True)
        if self.clock() - started > INPUT_BUDGET_S:
            raise BrokerError(f"input refused: the broker ran out of time before sending (its own bound is {INPUT_BUDGET_S} s; "
                              "the client gives up at 3 s)")
        return ready

    def handle(self, request):
        started = self.clock()               # first, so the room liveness probes and every window or guard call count against the budget
        ops = {"windows": set(), "screenshot": {"target"}, "click": {"target", "x", "y"},
               "type": {"target", "text"}, "key": {"target", "key"}}
        if not isinstance(request, dict) or request.get("op") not in ops:
            raise BrokerError("unknown frame operation")
        op = request["op"]
        if self.frame.quitting or self.frame.stop.is_set():
            raise BrokerError("frame is closing")
        if not self.room_alive():
            raise BrokerError("room is not answering; frame control is closed")
        if op == "windows":
            with self.frame.pop_lock:
                windows = [self.frame.window, *self.frame.popouts.values()]
            rows = []
            for window in windows:
                try:
                    url = window.get_current_url()
                    if self.frame.allowed(url) is None:
                        continue
                    hwnd, _, width, height = self.native.checked(window)
                    rows.append({"hwnd": hwnd, "url": url, "width": width, "height": height})
                except Exception:  # noqa: BLE001 - a window may close while inventory is read
                    continue
            return {"windows": rows}
        if set(request) != {"op", *ops[op]}:
            raise BrokerError("unexpected frame operation fields")
        if op == "type":
            text = request["text"]
            if not isinstance(text, str) or not text or len(text) > MAX_TYPE or not text.isprintable():
                raise BrokerError(f"type text is 1 to {MAX_TYPE} printable characters")
            if FORBIDDEN_TEXT in text.lower():
                raise BrokerError("input refused: that text issues the owner's overrule")
        if op == "key" and (not isinstance(request["key"], str) or request["key"] not in KEYS):
            raise BrokerError(f"key is one of {sorted(KEYS)}")
        window, url = self._window(request["target"])
        hwnd, child, width, height = self.native.checked(window, focus=op != "screenshot")
        if op == "screenshot":
            png = self.native.screenshot(child, width, height)
            return {"hwnd": hwnd, "url": url, "width": width, "height": height,
                    "png": base64.b64encode(png).decode("ascii")}
        if op == "click":
            x, y = request["x"], request["y"]
            if type(x) is not int or type(y) is not int or not (0 <= x < width and 0 <= y < height):
                raise BrokerError("click outside the WebView client bounds")
            hit = self._guard(window, "point", x, y)
            hwnd, child, width, height = self._ready(window, started)
            if not (0 <= x < width and 0 <= y < height):         # the window was resized while the guard ran
                raise BrokerError("click outside the WebView client bounds")
            self.native.click(child, x, y)
            return {"hwnd": hwnd, "url": url, "action": "click", "x": x, "y": y, "element": hit}
        hit = self._guard(window, "focus")
        self._ready(window, started)
        if op == "type":
            self.native.type_text(request["text"])
            return {"hwnd": hwnd, "url": url, "action": "type", "chars": len(request["text"]), "element": hit}
        self.native.press(request["key"])
        return {"hwnd": hwnd, "url": url, "action": "key", "key": request["key"], "element": hit}
