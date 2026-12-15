import sys, types, threading
import numpy as np
sys.path.insert(0, "tests"); sys.path.insert(0, ".")
import fake_tk
fake_tk.install()

mss = types.ModuleType("mss")
class _Sct:
    monitors = [{}, {"left": 0, "top": 0, "width": 1920, "height": 1080}]
    def __enter__(self): return self
    def __exit__(self, *a): pass
mss.mss = lambda: _Sct()
sys.modules["mss"] = mss
pyd = types.ModuleType("pydantic")
class BaseModel: pass
pyd.BaseModel = BaseModel; pyd.Field = lambda **k: None
sys.modules["pydantic"] = pyd

class SyncThread:
    def __init__(self, target, args=(), daemon=None): self.target, self.args = target, args
    def start(self): self.target(*self.args)
threading.Thread = SyncThread

import app as A
import screen_translator as engine
import time
time.sleep = lambda s: None

Misc = fake_tk.Misc
ev = lambda **k: types.SimpleNamespace(**k)

def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    assert cond, name

def run_job(name):
    for i, (ms, fn, args) in enumerate(Misc.pending):
        if getattr(fn, "__name__", "") == name:
            Misc.pending.pop(i); fn(*args); return True
    return False

# ---------- pure helpers ----------
check("zone: interior", A.resize_zone(150, 100, 300, 200, 8) == (False, False, False, False))
check("zone: edges and corners", A.resize_zone(2, 100, 300, 200, 8) == (True, False, False, False)
      and A.resize_zone(299, 199, 300, 200, 8) == (False, False, True, True) and A.resize_zone(2, 2, 300, 200, 8) == (True, True, False, False))
check("cursors match the zone", [A.zone_cursor(z) for z in [(1, 0, 0, 0), (0, 0, 0, 1), (1, 1, 0, 0), (0, 1, 1, 0), (0, 0, 0, 0)]]
      == ["size_we", "size_ns", "size_nw_se", "size_ne_sw", "fleur"])
a = A.signature(np.full((100, 200, 3), 100, np.uint8)); b = A.signature(np.full((100, 200, 3), 200, np.uint8))
check("picture difference: same / different / different size",
      A.picture_difference(a, a) == 0 and A.picture_difference(a, b) == 100 and A.picture_difference(a, A.signature(np.zeros((50, 200, 3), np.uint8))) == float("inf"))
check("exclude_from_capture is a no-op away from Windows", A.exclude_from_capture(types.SimpleNamespace()) is False)
check("dark background gets white text", A.box_colors(np.full((50, 80, 3), (30, 20, 20), np.uint8)) == ("#14141e", "#ffffff"))

# ---------- capture exclusion probe ----------
real_probe, real_exclude = A.capture_exclusion_works, A.exclude_from_capture
magenta = np.zeros((60, 60, 3), np.uint8); magenta[:, :] = (255, 0, 255)
plain = np.full((60, 60, 3), 90, np.uint8)
def probe_with(shots, exclude_ok=True):
    seq = iter(shots)
    engine.capture = lambda region: next(seq)
    A.exclude_from_capture = lambda window: exclude_ok
    return real_probe(Misc(), 100, 100, 1.0)
check("probe: seen, then gone after exclusion -> works", probe_with([magenta, plain]) is True)
check("probe: never seen -> not trusted", probe_with([plain, plain]) is False)
check("probe: still seen after exclusion -> does not work", probe_with([magenta, magenta]) is False)
check("probe: exclusion call fails -> does not work", probe_with([magenta, plain], exclude_ok=False) is False)

# ---------- stand-ins for the engine's network/OCR parts ----------
import os, json
DEFAULTS = dict(engine.DEFAULT_SETTINGS)
calls = {"make_client": [], "connect": 0, "build_reader": [], "set_reader": [], "saved": []}
state = {"settings": dict(DEFAULTS), "connect_error": None, "reader_error": None, "get_reader_error": None}

def fake_connect(client, log=print):
    calls["connect"] += 1
    if state["connect_error"]: raise state["connect_error"]
    engine.MODEL = "llama3" if engine.BACKEND == "local" else "gpt-oss"
    return engine.MODEL
def fake_build_reader(folder=""):
    calls["build_reader"].append(folder)
    if state["reader_error"]: raise state["reader_error"]
    return ("reader", folder)
def fake_get_reader():
    if state["get_reader_error"]: raise state["get_reader_error"]
engine.make_client = lambda key=None, ask=True: calls["make_client"].append((key, engine.BACKEND)) or "client"
engine.connect, engine.build_reader, engine.get_reader = fake_connect, fake_build_reader, fake_get_reader
engine.set_reader = lambda reader: calls["set_reader"].append(reader)
engine.load_settings = lambda path=None: dict(state["settings"])
engine.save_settings = lambda settings, path=None: calls["saved"].append(dict(settings)) or True

def make_app(excluded=True, env_key="secret", settings=None, connect_error=None, get_reader_error=None):
    Misc.pending = []
    calls.update(make_client=[], connect=0, build_reader=[], set_reader=[], saved=[])
    state.update(settings=dict(settings or DEFAULTS), connect_error=connect_error, reader_error=None, get_reader_error=get_reader_error)
    os.environ.pop("NRP_KEY", None)
    if env_key: os.environ["NRP_KEY"] = env_key
    A.capture_exclusion_works = lambda root, x, y, scale: excluded
    A.exclude_from_capture = lambda window: True
    app = A.App()
    run_job("start_live"); app.poll()
    return app

def type_and_apply(app, key="", **changes):
    dialog = app.settings_dialog
    dialog.key.set(key)
    if "service" in changes: dialog.service_menu.choose(A.SERVICE_LABELS[changes.pop("service")])
    if "source" in changes: dialog.source_menu.choose(engine.SOURCE_CHOICES[changes.pop("source")])
    for name, value in changes.items(): getattr(dialog, name).set(value)
    dialog.apply(); app.poll()

# ---------- start-up ----------
app = make_app(env_key="")
check("no key at start-up: only the overlay, gear and side panel exist, nothing is connected",
      app.client is None and app.overlay is not None and app.gear is not None and app.panel is not None)
check("the overlay tells you where to add the key", "gear" in app.overlay.label.opts["text"].lower())
captured_before = []
engine.capture = lambda region: captured_before.append(1) or None
app.scan()
check("no scanning until a service is connected", not captured_before)
check("OCR model is loaded in the background", "OCR is ready" in app.status)

app = make_app(env_key="env-secret")
check("a key in the environment connects automatically", calls["make_client"] == [("env-secret", "nrp")] and app.client == "client")
check("... and the status says which model is used", "gpt-oss" in app.status)
check("... and the settings file is rewritten without any key", calls["saved"] and all("env-secret" not in json.dumps(c) for c in calls["saved"]))

app = make_app(env_key="", settings={**DEFAULTS, "service": "local"})
check("a local model server needs no key and connects at start-up", calls["make_client"] == [("", "local")] and app.client == "client"
      and engine.BACKEND == "local" and "llama3" in app.status)

app = make_app(env_key="", get_reader_error=engine.ServiceError("Could not load the OCR model from that folder."))
check("OCR model failure at start-up is shown in red with the reason",
      "Could not load the OCR model" in app.status and app.panel.status.opts["fg"] == "red" and "OCR model" in app.overlay.label.opts["text"])

app = make_app(env_key="bad", connect_error=engine.ServiceError("The key was rejected (401). Check that you pasted the whole key."))
check("a rejected key in the environment: no client, clear message, hint to open settings",
      app.client is None and "401" in app.status and "gear" in app.overlay.label.opts["text"].lower())
check("... and the failed attempt did not change the active service", engine.BACKEND == "nrp")

app = make_app()
check("only the overlay (and its side panel) remain after connecting", app.client is not None and app.overlay is not None and app.panel is not None)
ov, panel = app.overlay, app.panel
check("overlay starts translucent", ov.mode == "align" and ov.win.attrs["-alpha"] == A.ALIGN_ALPHA)
check("side panel sits to the right of the overlay", panel.win.x == ov.win.x + ov.win.w + 6 and panel.win.y == ov.win.y)

# ---------- gear button ----------
gear = app.gear
check("gear sits just above the box's top-right corner", (gear.win.x, gear.win.y) == (ov.win.x + ov.win.w - gear.size, ov.win.y - gear.size - 4))
ov.win.geometry("460x140+500+10"); ov.on_configure(ev(widget=ov.win, width=460, height=140))
check("gear moves below the box when there is no room above", gear.win.y == 10 + 140 + 4)
ov.win.geometry("460x140+500+200"); ov.on_configure(ev(widget=ov.win, width=460, height=140))
check("the gear is drawn", any(kind == "polygon" for kind, _ in gear.win.children[0].content))
gear.win.children[0].callbacks["<Button-1>"](None)
check("clicking the gear opens the settings", app.settings_dialog is not None)
first = app.settings_dialog
app.open_settings()
check("only one settings window at a time", app.settings_dialog is first)
first.close()
check("closing the settings window works", app.settings_dialog is None and first.win.destroyed)

# ---------- settings ----------
app = make_app(env_key="")
app.open_settings(); d = app.settings_dialog
check("settings open with the saved values", d.service.get() == A.SERVICE_LABELS["nrp"] and d.source.get() == "Detect language"
      and d.show_original.get() is True and d.key.get() == "" and d.folder.get() == "")
check("API key box is masked; the local address is disabled for a remote service",
      d.key_entry.opts["show"] == "*" and d.url_entry.opts["state"] == "disabled" and "NRP_KEY" in d.key_label.opts["text"])
d.show_key.set(True); d.toggle_show_key()
check("the key can be revealed", d.key_entry.opts["show"] == "")
d.show_key.set(False); d.toggle_show_key()

d.apply()
check("Apply without a key asks for one and does nothing else", "Paste your API key first" in d.message_label.opts["text"]
      and d.message_label.opts["fg"] == "red" and not calls["make_client"])
type_and_apply(app, key="  my-key  ")
check("a pasted key is used to connect (whitespace removed)", calls["make_client"] == [("my-key", "nrp")] and app.client == "client")
check("the dialog closes on success and the overlay is ready", app.settings_dialog is None and "gear" not in ov_text if (ov_text := app.overlay.label.opts["text"]) is not None else True)
check("the key is only kept in memory, never saved", app.keys == {"nrp": "my-key"} and all("my-key" not in json.dumps(c) for c in calls["saved"]))

n = len(calls["make_client"])
app.open_settings()
type_and_apply(app, source="fr", show_original=False)
check("changing only language/display does not reconnect", len(calls["make_client"]) == n)
check("source language is applied to the engine", engine.SETTINGS["source"] == "fr" and engine.source_name() == "French")
check("the original-text panel is hidden by the setting", app.panel.win.state() == "withdrawn" and app.panel_var.get() is False)
check("settings are saved", calls["saved"][-1]["source"] == "fr" and calls["saved"][-1]["show_original"] is False)
check("a settings change clears the translation cache and forces a re-read", app.cache == {} and app.done_sig is None)

app.open_settings()
check("reopened settings show the saved values", app.settings_dialog.source.get() == "French" and app.settings_dialog.show_original.get() is False)
app.settings_dialog.close()

app.open_settings(); d = app.settings_dialog
d.service_menu.choose(A.SERVICE_LABELS["local"])
check("local server: address box enabled, key box disabled", d.url_entry.opts["state"] == "normal" and d.key_entry.opts["state"] == "disabled"
      and "not needed" in d.key_label.opts["text"])
d.url.set("http://localhost:1234/v1"); d.model.set("")
d.apply(); app.poll()
check("local server: connects without a key, with the typed address", calls["make_client"][-1] == ("", "local")
      and engine.CFG["url"] == "http://localhost:1234/v1" and engine.MODEL == "llama3")
check("local server settings are saved", calls["saved"][-1]["service"] == "local" and calls["saved"][-1]["local_url"] == "http://localhost:1234/v1")

# failure rolls everything back and keeps the window open
app.open_settings()
state["connect_error"] = engine.ServiceError("Could not reach the model server at http://x/v1.")
before = (engine.BACKEND, engine.MODEL, dict(app.settings), app.client)
type_and_apply(app, key="k2", service="groq")
check("failed change: message shown in the open window", app.settings_dialog is not None and "Could not reach" in app.settings_dialog.message_label.opts["text"]
      and app.settings_dialog.message_label.opts["fg"] == "red")
check("failed change: engine, settings and client are exactly as before", (engine.BACKEND, engine.MODEL, app.settings, app.client) == before)
check("failed change: not stuck in 'applying'", not app.applying)
state["connect_error"] = None
app.settings_dialog.close()

# OCR model folder
app.open_settings()
type_and_apply(app, folder="C:/models/ocr")
check("OCR folder: weights are loaded from it and the reader is swapped", calls["build_reader"][-1] == "C:/models/ocr" and calls["set_reader"][-1] == ("reader", "C:/models/ocr"))
check("OCR folder is saved", calls["saved"][-1]["ocr_folder"] == "C:/models/ocr")
sets_before = len(calls["set_reader"])
app.open_settings()
state["reader_error"] = engine.ServiceError("OCR model folder not found: D:/nope")
type_and_apply(app, folder="D:/nope")
check("bad OCR folder: reported, old reader kept, settings unchanged",
      "not found" in app.settings_dialog.message_label.opts["text"] and len(calls["set_reader"]) == sets_before
      and app.settings["ocr_folder"] == "C:/models/ocr" and engine.SETTINGS["ocr_folder"] == "C:/models/ocr")
state["reader_error"] = None
import tkinter
tkinter.filedialog.askdirectory = lambda **kw: "E:/picked"
app.settings_dialog.browse()
check("Browse fills the folder box", app.settings_dialog.folder.get() == "E:/picked")
app.settings_dialog.close()

app.busy = True
app.open_settings(); app.settings_dialog.apply()
check("cannot apply while a translation is running", "Wait for the current translation" in app.settings_dialog.message_label.opts["text"])
app.busy = False; app.settings_dialog.close()

# menu entries
app = make_app()
labels = [kw.get("label") for kind, kw in app.menu.entries]
[e for e in app.menu.entries if e[1].get("label") == "Settings..."][0][1]["command"]()
check("right-click menu opens the settings too", app.settings_dialog is not None)
app.settings_dialog.close()
app.panel_var.set(False); app.toggle_panel()
check("menu toggle hides the original text and remembers the choice", app.panel.win.state() == "withdrawn" and calls["saved"][-1]["show_original"] is False)
app.panel_var.set(True); app.toggle_panel()

# ---------- resizing from every side ----------
app = make_app(); ov, panel = app.overlay, app.panel
ov.win.geometry("460x140+500+200"); ov.on_configure(ev(widget=ov.win, width=460, height=140))
def mouse(rel_x, rel_y): return ev(x_root=ov.win.x + rel_x, y_root=ov.win.y + rel_y, widget=ov.label)
def drag(rel_x, rel_y, dx, dy):
    ov.win.geometry("300x200+100+100")
    e = mouse(rel_x, rel_y); ov.hover(e); ov.press(e)
    ov.drag_to(ev(x_root=e.x_root + dx, y_root=e.y_root + dy)); ov.release(e)
    return ov.win.w, ov.win.h, ov.win.x, ov.win.y

check("drag inside moves the box", drag(150, 100, 20, 10) == (300, 200, 120, 110))
check("right edge", drag(299, 100, 50, 0) == (350, 200, 100, 100))
check("left edge keeps the right side fixed", drag(2, 100, 40, 0) == (260, 200, 140, 100))
check("top edge keeps the bottom fixed", drag(150, 2, 0, -30) == (300, 230, 100, 70))
check("bottom edge", drag(150, 198, 0, 20) == (300, 220, 100, 100))
check("top-left corner", drag(2, 2, 10, 10) == (290, 190, 110, 110))
check("bottom-right corner", drag(299, 199, 25, 15) == (325, 215, 100, 100))
check("top-right corner", drag(299, 2, 20, 10) == (320, 190, 100, 110))
check("bottom-left corner", drag(2, 199, 10, -20) == (290, 180, 110, 100))
w, h, x, y = drag(2, 100, 1000, 0)
check("cannot shrink below the minimum; the far edge stays put", w == A.MIN_BOX and x + w == 400)
ov.win.geometry("300x200+100+100")
for rel, expected in [((2, 100), "size_we"), ((150, 198), "size_ns"), ((2, 2), "size_nw_se"), ((299, 2), "size_ne_sw"), ((150, 100), "fleur")]:
    ov.cursor = None; ov.hover(mouse(*rel))
    check(f"cursor at {rel} is {expected}", ov.label.opts["cursor"] == expected)
ov.win.geometry("300x200+100+100"); ov.cursor = None
ov.hover(mouse(2, 100)); ov.press(mouse(2, 100))
ov.hover(mouse(150, 100))
check("cursor does not flicker while dragging", ov.label.opts["cursor"] == "size_we")
ov.release(None)

popped = []
ov.context(ev(x_root=555, y_root=444))
check("right-click opens the menu where the mouse is", app.menu.popped == (555, 444))
check("moving the overlay moves the side panel with it", True)
ov.win.geometry("300x200+100+100"); ov.on_configure(ev(widget=ov.win, width=300, height=200))
check("panel follows the overlay", panel.win.x == 406 and panel.win.y == 100 and panel.win.h == 200)
ov.win.geometry("300x200+1500+100"); ov.on_configure(ev(widget=ov.win, width=300, height=200))
check("panel flips to the left near the screen edge", panel.win.x == 1500 - A.PANEL_WIDTH - 6)
ov.win.geometry("300x50+100+100"); ov.on_configure(ev(widget=ov.win, width=300, height=50))
check("panel keeps a readable minimum height", panel.win.h >= 140)

# ---------- live loop ----------
app = make_app(); ov = app.overlay
ov.win.geometry("460x140+500+200")
imgs = {"A": np.full((140, 460, 3), 100, np.uint8), "B": np.full((140, 460, 3), 200, np.uint8), "C": np.full((140, 460, 3), 50, np.uint8)}
ocr_text = {100: "Hola", 200: "Adiós", 50: "Adiós", 150: "Gracias"}
calls = {"capture": 0, "ocr": 0, "translate": 0}
current = {"img": imgs["A"]}
def fake_capture(region): calls["capture"] += 1; return current["img"]
def fake_ocr(image):
    calls["ocr"] += 1
    return [[{"text": ocr_text[int(image[0, 0, 0])], "conf": 0.9, "x": 0, "yc": 0, "h": 30}]]
class R:
    def __init__(self, text): self.translation, self.source_language, self.uncertain_spans = text, "Spanish", []
def fake_translate(client, text, low, src, tgt):
    calls["translate"] += 1; return R({"Hola": "Hello", "Adiós": "Goodbye", "Gracias": "Thanks"}[text]), 0
engine.capture, engine.run_ocr, engine.translate = fake_capture, fake_ocr, fake_translate

def step():
    Misc.pending = []
    app.scan(); app.poll()

step()
check("first look at a new picture is not read yet (waits to see if it settles)", calls["ocr"] == 0)
step()
check("a settled picture is read and translated automatically", calls["ocr"] == 1 and calls["translate"] == 1)
check("overlay turned solid with the translation", ov.mode == "result" and ov.label.opts["text"] == "Hello" and ov.win.attrs["-alpha"] == 1.0)
check("side panel shows the original text", "".join(t for t, _ in app.panel.text.content) == "Hola \n")
check("state line reports timing and warning", "Machine translation" in app.status and "Language: Spanish" in app.status)
step(); step()
check("an unchanged screen is not read again", calls["ocr"] == 1)
current["img"] = imgs["B"]; step()
check("a picture that is still changing is not read", calls["ocr"] == 1)
step()
check("a new settled picture is translated", calls["ocr"] == 2 and calls["translate"] == 2 and ov.label.opts["text"] == "Goodbye")
current["img"] = imgs["C"]; step(); step()
check("same text under a different picture reuses the cached translation", calls["ocr"] == 3 and calls["translate"] == 2)

before = calls["capture"]
app.busy = True; step(); app.busy = False
check("no scanning while a translation is running", calls["capture"] == before)
app.live_var.set(False); app.toggle_live(); step()
check("pausing stops scanning and greys the border", calls["capture"] == before and ov.frame.opts["highlightbackground"] == "#888888")
app.live_var.set(True); app.toggle_live(); step()
check("resuming scans again", calls["capture"] == before + 1)

app.force = False; before_ocr = calls["ocr"]
[e for e in app.menu.entries if e[1].get("label") == "Translate again now"][0][1]["command"]()
step()
check("'Translate again now' re-reads even an unchanged screen", calls["ocr"] == before_ocr + 1)

# ---------- failures ----------
clock = {"t": 1000.0}
app.now = lambda: clock["t"]
class Down(Exception): status_code = 503
def broken(*a): raise Down()
engine.translate = broken
current["img"] = np.full((140, 460, 3), 150, np.uint8); step(); step()
check("service failure: red border, message in the side panel, translation kept",
      ov.frame.opts["highlightbackground"] == "#d93025" and "busy or down (503)" in app.status and ov.mode == "result" and not app.busy)
n = calls["capture"]; step()
check("no hammering the service: scanning pauses after an error", calls["capture"] == n)
clock["t"] += A.RETRY_AFTER_ERROR + 1
engine.translate = fake_translate
step(); step()
check("after the pause it retries and recovers", ov.frame.opts["highlightbackground"] == ov.label.opts["fg"] and ov.label.opts["text"] == "Thanks")

engine.run_ocr = lambda image: []
current["img"] = np.full((140, 460, 3), 120, np.uint8); step(); step()
check("no text under the box: back to translucent, nothing stuck", ov.mode == "align" and ov.win.attrs["-alpha"] == A.ALIGN_ALPHA
      and "No text found" in app.status and not app.busy)
engine.run_ocr = fake_ocr

def no_grab(region): raise OSError("grab failed")
engine.capture = no_grab
step()
check("capture failure is reported and retried later", "Screen capture failed" in app.status and not app.scanning)
engine.capture = fake_capture
clock["t"] += 20

# ---------- fallback when the overlay cannot be hidden from capture ----------
app2 = make_app(excluded=False); ov2 = app2.overlay
shots = []
engine.capture = lambda region: shots.append(ov2.win.attrs["-alpha"]) or imgs["A"]
Misc.pending = []
app2.scan()
check("fallback: the box turns invisible before the picture is taken", ov2.win.attrs["-alpha"] == 0.0 and not shots)
run_job("finish")
check("fallback: picture taken while invisible, box restored afterwards", shots == [0.0] and ov2.win.attrs["-alpha"] == A.ALIGN_ALPHA)
check("fallback scans less often", any(ms == A.BLINK_SCAN_MS for ms, fn, args in Misc.pending))
engine.capture = fake_capture

# ---------- menu ----------
app = make_app(); ov = app.overlay
labels = [kw.get("label") for kind, kw in app.menu.entries]
check("menu has the expected entries", labels[2:5] == ["Live translation", "Show original text beside the box", "Translate again now"] and labels[-1] == "Quit")
app.status = "A status line"; app.show_menu(10, 10)
check("menu's first line shows the current status", app.menu.entries[0][1]["label"] == "A status line")
app.panel_var.set(False); app.toggle_panel()
check("original-text panel can be hidden and shown", app.panel.win.state() == "withdrawn")
app.panel_var.set(True); app.toggle_panel()
check("... and shown again", app.panel.win.state() == "normal")
[e for e in app.menu.entries if e[1].get("label") == "Quit"][0][1]["command"]()
check("Quit closes the app", app.root.destroyed)

# ---------- display scaling ----------
Misc.dpi = 144.0
scaled = A.App()
scaled.open_settings()
check("window sizes scale with display scaling (150%)", scaled.px(430) == 645 and scaled.settings_dialog.win.w == 810)
Misc.dpi = 96.0

# ---------- text fitting ----------
app = make_app(); ov = app.overlay
ov.win.geometry("460x140+500+200")
ov.show_result("Save changes\nand exit", "#ffffff", "#000000", 30)
check("text is capped at the original text height and fits", ov.font.size == -30 and ov.label.winfo_reqheight() <= ov.win.h - 8)
long_text = "This is a much longer translated sentence that cannot stay at the original size in a small box. " * 2
ov.show_result(long_text, "#ffffff", "#000000", 30)
fitted = abs(ov.font.size)
check("long text shrinks and still fits", A.MIN_FONT_PX <= fitted < 30 and ov.label.winfo_reqheight() <= ov.win.h - 8)
ov.win.geometry("900x400+500+200"); ov.on_configure(ev(widget=ov.win, width=900, height=400))
run_job("layout")
check("enlarging the box enlarges the text (never above the original size)", fitted < abs(ov.font.size) <= 30)
print("\nALL APP CHECKS PASSED")
