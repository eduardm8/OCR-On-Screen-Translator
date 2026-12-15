"""
Screen Translator (final system): live translation overlay

How to run
  1. pip install -r requirements.txt
  2. python app.py   (the first start downloads the OCR model)
  3. Click the gear icon above the box, paste your API key (or choose a local model server), click Apply.
  4. Drag the blue box over text on your screen; resize it from any edge or corner.
  5. The box translates whatever is under it automatically and shows the translation in place.
     The original text appears beside the box. Right-click the box for options.
"""
import math
import os
import queue
import statistics
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog
from tkinter import font as tkfont

import numpy as np

import screen_translator as engine

ALIGN_ALPHA = 0.30
ALIGN_COLOR = "#2f80ed"
ACTIVITY_COLORS = {"working": "#f5a623", "error": "#d93025", "paused": "#888888"}
MIN_BOX = 40
EDGE = 8
MIN_FONT_PX, MAX_FONT_PX = 9, 60
PANEL_WIDTH = 240
GEAR_SIZE = 26
GEAR_BG = "#303030"
SERVICE_LABELS = {"nrp": "NRP (course server)", "groq": "Groq (free)", "gemini": "Gemini (free tier)",
                  "local": "Local model server (Ollama, LM Studio)"}
SCAN_MS = 600
BLINK_SCAN_MS = 2500
BLINK_WAIT_MS = 150
SAME_PICTURE = 3.0
RETRY_AFTER_ERROR = 8.0


# Helpers: fonts, read-only text boxes, colours sampled from the captured text, and picture comparison.
def make_font(size, weight="normal"):
    font = tkfont.nametofont("TkDefaultFont").copy()
    font.configure(size=size, weight=weight)
    return font


def set_text(widget, parts):
    widget.config(state="normal")
    widget.delete("1.0", "end")
    for text, tag in parts:
        widget.insert("end", text, tag or ())
    widget.config(state="disabled")


def box_colors(image):
    """Background = typical colour of the captured area, text = black or white, whichever contrasts."""
    blue, green, red = (int(v) for v in np.median(image.reshape(-1, 3)[::7], axis=0))
    luminance = 0.299 * red + 0.587 * green + 0.114 * blue
    return f"#{red:02x}{green:02x}{blue:02x}", "#000000" if luminance > 140 else "#ffffff"


def signature(image):
    """Small grey version of a picture, cheap to compare."""
    step = max(1, image.shape[1] // 96)
    return image[::step, ::step].mean(axis=2)


def picture_difference(a, b):
    """Mean pixel difference (0-255) between two signatures; infinite if the sizes differ."""
    return float("inf") if a.shape != b.shape else float(np.abs(a - b).mean())


# Window edges: which sides the mouse is near, and the matching cursor.
def resize_zone(x, y, width, height, margin):
    return (x < margin, y < margin, x >= width - margin, y >= height - margin)


def zone_cursor(zone):
    left, top, right, bottom = zone
    if (left and top) or (right and bottom):
        return "size_nw_se"
    if (right and top) or (left and bottom):
        return "size_ne_sw"
    if left or right:
        return "size_we"
    if top or bottom:
        return "size_ns"
    return "fleur"


# Capture exclusion: on Windows 10 (2004+) the overlay can be hidden from screenshots, so it can sit on the text it reads.
def exclude_from_capture(window):
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes
    try:
        user32 = ctypes.windll.user32
        user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        user32.GetAncestor.restype = wintypes.HWND
        user32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
        user32.SetWindowDisplayAffinity.restype = wintypes.BOOL
        window.update_idletasks()
        hwnd = user32.GetAncestor(window.winfo_id(), 2)
        return bool(user32.SetWindowDisplayAffinity(hwnd, 0x11))
    except Exception:
        return False


def capture_exclusion_works(root, x, y, scale):
    """Shows a magenta probe window, captures it, applies the exclusion, captures again. True only if the
    probe is seen the first time and gone the second time."""
    probe = tk.Toplevel(root)
    probe.overrideredirect(True)
    probe.attributes("-topmost", True)
    probe.configure(bg="#ff00ff")
    probe.geometry(f"60x60+{x}+{y}")
    region = {"left": int(x * scale), "top": int(y * scale), "width": int(60 * scale), "height": int(60 * scale)}

    def magenta_share():
        probe.update()
        time.sleep(0.25)
        image = engine.capture(region).astype(int)
        return float(np.mean((image[:, :, 0] > 200) & (image[:, :, 1] < 80) & (image[:, :, 2] > 200)))

    try:
        if magenta_share() < 0.5 or not exclude_from_capture(probe):
            return False
        return magenta_share() < 0.1
    except Exception:
        return False
    finally:
        probe.destroy()


# Overlay: the borderless box over the text. Translucent when it has nothing to show, solid with the translation.
class Overlay:
    def __init__(self, master, x, y, width, height, unit, on_geometry, on_context):
        self.on_geometry, self.on_context = on_geometry, on_context
        self.edge = max(6, int(EDGE * unit))
        self.win = tk.Toplevel(master)
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        self.win.geometry(f"{width}x{height}+{x}+{y}")
        self.font = make_font(11, "bold")
        self.frame = tk.Frame(self.win, highlightthickness=2)
        self.frame.pack(fill="both", expand=True)
        self.label = tk.Label(self.frame, anchor="nw", justify="left", padx=6, pady=4, font=self.font)
        self.label.pack(fill="both", expand=True)

        self.mode, self.activity, self.idle_border = "align", "idle", "white"
        self.drag, self.cursor, self.size, self.layout_job, self.max_px = None, None, None, None, MAX_FONT_PX
        for widget in (self.frame, self.label):
            widget.bind("<Motion>", self.hover)
            widget.bind("<ButtonPress-1>", self.press)
            widget.bind("<B1-Motion>", self.drag_to)
            widget.bind("<ButtonRelease-1>", self.release)
            widget.bind("<Button-3>", self.context)
            widget.bind("<Button-2>", self.context)
        self.win.bind("<Configure>", self.on_configure)
        self.win.update_idletasks()
        self.show_align()

    def zone_at(self, event):
        return resize_zone(event.x_root - self.win.winfo_rootx(), event.y_root - self.win.winfo_rooty(),
                           self.win.winfo_width(), self.win.winfo_height(), self.edge)

    def hover(self, event):
        name = zone_cursor(self.zone_at(event))
        if self.drag is None and name != self.cursor:
            self.cursor = name
            for widget in (self.frame, self.label):
                try:
                    widget.config(cursor=name)
                except tk.TclError:
                    widget.config(cursor="fleur")

    def press(self, event):
        self.drag = {"zone": self.zone_at(event), "mouse": (event.x_root, event.y_root),
                     "box": (self.win.winfo_x(), self.win.winfo_y(), self.win.winfo_width(), self.win.winfo_height())}

    def drag_to(self, event):
        if self.drag is None:
            return
        dx, dy = event.x_root - self.drag["mouse"][0], event.y_root - self.drag["mouse"][1]
        x, y, width, height = self.drag["box"]
        left, top, right, bottom = self.drag["zone"]
        if not any(self.drag["zone"]):
            x, y = x + dx, y + dy
        else:
            if right:
                width = max(MIN_BOX, width + dx)
            if bottom:
                height = max(MIN_BOX, height + dy)
            if left:
                new_width = max(MIN_BOX, width - dx)
                x, width = x + width - new_width, new_width
            if top:
                new_height = max(MIN_BOX, height - dy)
                y, height = y + height - new_height, new_height
        self.win.geometry(f"{width}x{height}+{x}+{y}")

    def release(self, event):
        self.drag = None

    def context(self, event):
        self.on_context(event.x_root, event.y_root)

    def on_configure(self, event):
        if event.widget != self.win:
            return
        self.on_geometry()
        if (event.width, event.height) == self.size:
            return
        self.size = (event.width, event.height)
        if self.layout_job:
            self.win.after_cancel(self.layout_job)
        self.layout_job = self.win.after(120, self.layout)

    def layout(self):
        """Wraps the text to the box width and, once translated, picks the largest font that fits (up to the original text size)."""
        self.label.config(wraplength=max(self.win.winfo_width() - 24, 40))
        if self.mode != "result":
            return
        limit = self.win.winfo_height() - 8
        low, high, best = MIN_FONT_PX, self.max_px, MIN_FONT_PX
        while low <= high:
            middle = (low + high) // 2
            self.font.configure(size=-middle)
            self.label.update_idletasks()
            if self.label.winfo_reqheight() <= limit:
                best, low = middle, middle + 1
            else:
                high = middle - 1
        self.font.configure(size=-best)

    def set_activity(self, activity):
        """idle, working (amber border), error (red) or paused (grey)."""
        self.activity = activity
        self.frame.config(highlightbackground=ACTIVITY_COLORS.get(activity, self.idle_border))

    def show_align(self, message=""):
        self.mode, self.idle_border = "align", "white"
        self.win.attributes("-alpha", ALIGN_ALPHA)
        self.frame.config(bg=ALIGN_COLOR)
        self.font.configure(size=11, weight="bold")
        self.label.config(text=message, bg=ALIGN_COLOR, fg="white")
        self.set_activity(self.activity)
        self.layout()

    def show_result(self, text, background, foreground, text_px):
        self.mode, self.idle_border = "result", foreground
        self.max_px = max(MIN_FONT_PX, min(MAX_FONT_PX, int(text_px)))
        self.win.attributes("-alpha", 1.0)
        self.frame.config(bg=background)
        self.font.configure(weight="normal")
        self.label.config(text=text, bg=background, fg=foreground)
        self.set_activity(self.activity)
        self.layout()

    def bounds(self):
        return self.win.winfo_x(), self.win.winfo_y(), self.win.winfo_width(), self.win.winfo_height()

    def region(self):
        self.win.update_idletasks()
        return {"left": self.win.winfo_rootx(), "top": self.win.winfo_rooty(),
                "width": self.win.winfo_width(), "height": self.win.winfo_height()}

    def set_hidden(self, hidden):
        self.win.attributes("-alpha", 0.0 if hidden else (ALIGN_ALPHA if self.mode == "align" else 1.0))


# Side panel: shows the original (recognized) text next to the overlay and follows it around.
class SidePanel:
    def __init__(self, master, unit):
        self.unit = unit
        self.win = tk.Toplevel(master)
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        self.win.configure(bg="#f4f4f4")
        tk.Label(self.win, text="Original text (red = unsure)", anchor="w", bg="#f4f4f4",
                 font=make_font(9, "bold")).pack(fill="x", padx=8, pady=(6, 0))
        self.status = tk.Label(self.win, anchor="w", justify="left", bg="#f4f4f4", fg="gray30",
                               wraplength=int((PANEL_WIDTH - 20) * unit))
        self.status.pack(side="bottom", fill="x", padx=8, pady=6)
        self.text = tk.Text(self.win, wrap="word", state="disabled", relief="flat", bg="#f4f4f4",
                            font=make_font(10), height=1, width=1)
        self.text.tag_config("unsure", foreground="red", underline=True)
        self.text.pack(fill="both", expand=True, padx=8)

    def follow(self, x, y, width, height):
        panel_width = int(PANEL_WIDTH * self.unit)
        panel_x = x + width + 6
        if panel_x + panel_width > self.win.winfo_screenwidth():
            panel_x = max(0, x - panel_width - 6)
        self.win.geometry(f"{panel_width}x{max(height, int(140 * self.unit))}+{panel_x}+{y}")

    def show_lines(self, lines):
        parts = []
        for line in lines:
            parts += [(piece["text"] + " ", "unsure" if piece["conf"] < engine.LOW_CONF else "") for piece in line]
            parts.append(("\n", ""))
        set_text(self.text, parts)

    def set_status(self, text, error=False):
        self.status.config(text=text, fg="red" if error else "gray30")

    def set_visible(self, visible):
        if visible:
            self.win.deiconify()
        else:
            self.win.withdraw()


# Gear button: a small icon just outside the top-right corner of the box that opens the settings.
def draw_gear(canvas, size, color, background):
    centre, outer, inner, hole = size / 2, size * 0.44, size * 0.32, size * 0.13
    points = []
    for i in range(16):
        radius = outer if i % 2 == 0 else inner
        for angle in (2 * math.pi * i / 16, 2 * math.pi * (i + 1) / 16):
            points += [centre + radius * math.cos(angle), centre + radius * math.sin(angle)]
    canvas.create_polygon(points, fill=color, outline=color)
    canvas.create_oval(centre - hole, centre - hole, centre + hole, centre + hole, fill=background, outline=background)


class GearButton:
    def __init__(self, master, unit, command):
        self.size = int(GEAR_SIZE * unit)
        self.win = tk.Toplevel(master)
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        canvas = tk.Canvas(self.win, width=self.size, height=self.size, bg=GEAR_BG, highlightthickness=0, cursor="hand2")
        canvas.pack()
        draw_gear(canvas, self.size, "white", GEAR_BG)
        canvas.bind("<Button-1>", lambda event: command())

    def follow(self, x, y, width, height):
        gear_y = y - self.size - 4
        if gear_y < 0:
            gear_y = y + height + 4
        self.win.geometry(f"{self.size}x{self.size}+{x + width - self.size}+{gear_y}")


# Settings window: service and key, local model server, translate-from language, OCR model folder, original-text panel.
class SettingsDialog:
    def __init__(self, master, app, settings, unit):
        self.app = app
        self.win = tk.Toplevel(master)
        self.win.title("Settings")
        self.win.attributes("-topmost", True)
        self.win.protocol("WM_DELETE_WINDOW", self.close)
        wrap = int(500 * unit)

        self.service = tk.StringVar(value=SERVICE_LABELS[settings["service"]])
        self.key = tk.StringVar()
        self.show_key = tk.BooleanVar(value=False)
        self.url = tk.StringVar(value=settings["local_url"])
        self.model = tk.StringVar(value=settings["model"])
        self.source = tk.StringVar(value=engine.SOURCE_CHOICES[settings["source"]])
        self.folder = tk.StringVar(value=settings["ocr_folder"])
        self.show_original = tk.BooleanVar(value=settings["show_original"])

        def section(title):
            frame = tk.LabelFrame(self.win, text=title, padx=10, pady=6)
            frame.pack(fill="x", padx=12, pady=(10, 0))
            frame.columnconfigure(1, weight=1)
            return frame

        def field(parent, row, text):
            label = tk.Label(parent, text=text, anchor="w")
            label.grid(row=row, column=0, sticky="w", pady=(6, 0), padx=(0, 8))
            return label

        def hint(parent, row, text):
            tk.Label(parent, text=text, anchor="w", justify="left", wraplength=wrap, fg="gray30").grid(
                row=row, column=0, columnspan=3, sticky="w")

        translation = section("Translation")
        field(translation, 0, "Service")
        self.service_menu = tk.OptionMenu(translation, self.service, *SERVICE_LABELS.values(),
                                          command=lambda value: self.on_service())
        self.service_menu.grid(row=0, column=1, sticky="w", pady=(6, 0))
        self.key_label = field(translation, 1, "")
        self.key_entry = tk.Entry(translation, textvariable=self.key, show="*")
        self.key_entry.grid(row=1, column=1, sticky="ew", pady=(6, 0))
        tk.Checkbutton(translation, text="Show", variable=self.show_key, command=self.toggle_show_key).grid(row=1, column=2)
        hint(translation, 2, "Kept in memory only and never saved. Empty = keep the current key.")
        field(translation, 3, "Local server address")
        self.url_entry = tk.Entry(translation, textvariable=self.url)
        self.url_entry.grid(row=3, column=1, columnspan=2, sticky="ew", pady=(6, 0))
        hint(translation, 4, "Load a model in Ollama (http://localhost:11434/v1) or LM Studio (http://localhost:1234/v1) first.")
        field(translation, 5, "Model name (optional)")
        tk.Entry(translation, textvariable=self.model).grid(row=5, column=1, columnspan=2, sticky="ew", pady=(6, 0))
        hint(translation, 6, "Empty = automatic (local server: the first model it offers).")
        field(translation, 7, "Translate from")
        self.source_menu = tk.OptionMenu(translation, self.source, *engine.SOURCE_CHOICES.values())
        self.source_menu.grid(row=7, column=1, sticky="w", pady=(6, 0))
        hint(translation, 8, "Detect language reads any supported language; choosing one can be more accurate.")

        ocr = section("OCR (text reading)")
        field(ocr, 0, "OCR model folder")
        tk.Entry(ocr, textvariable=self.folder).grid(row=0, column=1, sticky="ew", pady=(6, 0))
        tk.Button(ocr, text="Browse...", command=self.browse).grid(row=0, column=2, padx=(6, 0), pady=(6, 0))
        hint(ocr, 1, "Optional. A folder with EasyOCR weight files (craft_mlt_25k.pth, latin_g2.pth). "
                     "Empty = default, downloaded automatically.")

        display = section("Display")
        tk.Checkbutton(display, text="Show the original text beside the box", variable=self.show_original,
                       anchor="w").grid(row=0, column=0, columnspan=3, sticky="w")

        self.message_label = tk.Label(self.win, anchor="w", justify="left", wraplength=wrap, fg="gray30")
        self.message_label.pack(fill="x", padx=14, pady=(10, 0))
        buttons = tk.Frame(self.win)
        buttons.pack(fill="x", padx=12, pady=10)
        tk.Button(buttons, text="Cancel", width=10, command=self.close).pack(side="right")
        self.apply_button = tk.Button(buttons, text="Apply", width=10, command=self.apply)
        self.apply_button.pack(side="right", padx=6)
        self.on_service()

        self.win.update_idletasks()
        height = min(self.win.winfo_reqheight(), self.win.winfo_screenheight() - int(80 * unit))
        self.win.geometry(f"{max(self.win.winfo_reqwidth(), int(540 * unit))}x{height}+60+60")

    def service_key(self):
        return next(key for key, text in SERVICE_LABELS.items() if text == self.service.get())

    def source_key(self):
        return next((key for key, text in engine.SOURCE_CHOICES.items() if text == self.source.get()), "auto")

    def on_service(self):
        key = self.service_key()
        local = key == "local"
        self.key_entry.config(state="disabled" if local else "normal")
        self.url_entry.config(state="normal" if local else "disabled")
        self.key_label.config(text="API key (not needed)" if local else f"API key ({engine.BACKENDS[key]['key_name']})")

    def toggle_show_key(self):
        self.key_entry.config(show="" if self.show_key.get() else "*")

    def browse(self):
        folder = filedialog.askdirectory(parent=self.win, title="Choose the OCR model folder")
        if folder:
            self.folder.set(folder)

    def values(self):
        return {"service": self.service_key(), "model": self.model.get().strip(),
                "local_url": self.url.get().strip() or engine.DEFAULT_SETTINGS["local_url"],
                "ocr_folder": self.folder.get().strip(), "show_original": bool(self.show_original.get()),
                "source": self.source_key()}

    def apply(self):
        self.app.start_apply(self.values(), self.key.get().strip())

    def message(self, text, error=False):
        self.message_label.config(text=text, fg="red" if error else "gray30")

    def close(self):
        self.win.destroy()
        self.app.settings_dialog = None


# App: the live loop. Settings are changed in the settings window; OCR and translation run in a thread and report
# back through a queue.
class App:
    def __init__(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self.unit = self.root.winfo_fpixels("1i") / 96
        self.events = queue.Queue()
        self.settings = engine.load_settings()
        engine.apply_settings(self.settings)
        self.client = self.overlay = self.panel = self.gear = self.menu = self.settings_dialog = None
        self.live, self.busy, self.scanning, self.force = True, False, False, False
        self.applying, self.excluded = False, True
        self.prev_sig = self.done_sig = None
        self.retry_at = 0.0
        self.colors = ("#ffffff", "#000000")
        self.cache, self.keys, self.status = {}, {}, ""

        import mss
        with mss.mss() as sct:
            monitor_width = sct.monitors[1]["width"]
        self.scale = monitor_width / self.root.winfo_screenwidth()

        self.root.after(50, self.start_live)
        self.root.after(100, self.poll)

    def px(self, value):
        return int(value * self.unit)

    def now(self):
        return time.time()

    def run(self):
        self.root.mainloop()

    def poll(self):
        try:
            while True:
                kind, data = self.events.get_nowait()
                getattr(self, "on_" + kind)(data)
        except queue.Empty:
            pass
        finally:
            self.root.after(100, self.poll)

    # Start-up: build the windows, load the OCR model, and connect right away if a key (or a local server) is available.
    def start_live(self):
        x = max(20, min(self.px(480), self.root.winfo_screenwidth() - self.px(500)))
        y = self.px(200)
        self.excluded = capture_exclusion_works(self.root, x, y, self.scale)
        self.overlay = Overlay(self.root, x, y, self.px(460), self.px(140), self.unit, self.follow, self.show_menu)
        self.panel = SidePanel(self.root, self.unit)
        self.gear = GearButton(self.root, self.unit, self.open_settings)
        if self.excluded:
            self.excluded = exclude_from_capture(self.overlay.win)
        self.follow()
        self.build_menu()
        self.panel.set_visible(self.settings["show_original"])
        self.set_state("Loading the OCR model (the first run downloads files)...")
        threading.Thread(target=self.load_ocr, daemon=True).start()

        key = os.environ.get(engine.CFG["key_name"], "").strip()
        if engine.BACKEND == "local" or key:
            self.start_apply(self.settings, key, startup=True)
        else:
            self.overlay.show_align("Click the gear icon to add your API key.")
        self.root.after(SCAN_MS, self.scan)

    def load_ocr(self):
        try:
            engine.get_reader()
            self.events.put(("ocr_ready", None))
        except Exception as error:
            self.events.put(("ocr_failed", engine.describe_error(error)))

    def on_ocr_ready(self, _):
        if self.client is not None:
            self.set_state("Ready. Place the box over some text; it translates by itself.")
        else:
            self.set_state("OCR is ready. Add your API key in settings (gear icon above the box).")

    def on_ocr_failed(self, message):
        self.overlay.set_activity("error")
        self.overlay.show_align("The OCR model could not be loaded. Open settings (gear icon).")
        self.set_state(message, error=True)

    # Settings: applied in a thread (connecting can take a while); a failed change is rolled back.
    def open_settings(self):
        if self.settings_dialog is not None:
            self.settings_dialog.win.lift()
            return
        self.settings_dialog = SettingsDialog(self.root, self, self.settings, self.unit)

    def report(self, text, error=False):
        if self.settings_dialog is not None:
            self.settings_dialog.message(text, error)
        else:
            self.set_state(text, error)

    def start_apply(self, values, typed_key, startup=False):
        if self.busy or self.applying:
            self.report("Wait for the current translation to finish, then press Apply again.", error=True)
            return
        service = values["service"]
        key = typed_key or self.keys.get(service, "") or os.environ.get(engine.BACKENDS[service]["key_name"], "").strip()
        if service != "local" and not key:
            self.report("Paste your API key first.", error=True)
            return
        need_connect = (self.client is None or bool(typed_key) or startup
                        or any(values[name] != self.settings[name] for name in ("service", "model", "local_url")))
        reload_ocr = values["ocr_folder"] != self.settings["ocr_folder"]
        self.applying = True
        self.report("Applying...")
        threading.Thread(target=self.apply_job, args=(values, key, need_connect, reload_ocr), daemon=True).start()

    def apply_job(self, values, key, need_connect, reload_ocr):
        saved = engine.snapshot()
        try:
            engine.apply_settings(values)
            client = None
            if need_connect:
                client = engine.make_client(key, ask=False)
                engine.connect(client, log=lambda text: self.events.put(("apply_status", text)))
            reader = engine.build_reader(values["ocr_folder"]) if reload_ocr else None
            self.events.put(("applied", {"values": values, "key": key, "client": client, "reader": reader}))
        except Exception as error:
            engine.restore(saved)
            self.events.put(("apply_failed", engine.describe_error(error)))

    def on_apply_status(self, text):
        self.report(text)

    def on_applied(self, data):
        self.applying = False
        values = data["values"]
        self.settings = values
        engine.save_settings(values)
        if data["client"] is not None:
            self.client = data["client"]
            if values["service"] != "local" and data["key"]:
                self.keys[values["service"]] = data["key"]
        if data["reader"] is not None:
            engine.set_reader(data["reader"])
        self.cache.clear()
        self.done_sig, self.retry_at = None, 0.0
        self.panel.set_visible(values["show_original"])
        self.panel_var.set(values["show_original"])
        self.overlay.set_activity("idle" if self.live else "paused")
        if self.overlay.mode == "align":
            self.overlay.show_align()
        self.set_state(f"Ready (model: {engine.MODEL}). Place the box over some text.")
        if self.settings_dialog is not None:
            self.settings_dialog.close()

    def on_apply_failed(self, message):
        self.applying = False
        self.report(message, error=True)
        if self.settings_dialog is None and self.client is None:
            self.overlay.show_align("Could not connect. Click the gear icon to check your settings.")

    def follow(self):
        if self.overlay is None:
            return
        bounds = self.overlay.bounds()
        if self.panel is not None:
            self.panel.follow(*bounds)
        if self.gear is not None:
            self.gear.follow(*bounds)

    def set_state(self, text, error=False):
        self.status = text
        self.panel.set_status(text, error)

    def build_menu(self):
        self.menu = tk.Menu(self.overlay.win, tearoff=0)
        self.live_var = tk.BooleanVar(value=True)
        self.panel_var = tk.BooleanVar(value=self.settings["show_original"])
        self.menu.add_command(label="", state="disabled")
        self.menu.add_separator()
        self.menu.add_checkbutton(label="Live translation", variable=self.live_var, command=self.toggle_live)
        self.menu.add_checkbutton(label="Show original text beside the box", variable=self.panel_var,
                                  command=self.toggle_panel)
        self.menu.add_command(label="Translate again now", command=self.rescan)
        self.menu.add_command(label="Settings...", command=self.open_settings)
        self.menu.add_separator()
        self.menu.add_command(label="Quit", command=self.root.destroy)

    def show_menu(self, x, y):
        self.menu.entryconfig(0, label=self.status[:80])
        try:
            self.menu.tk_popup(x, y)
        finally:
            self.menu.grab_release()

    def toggle_live(self):
        self.live = bool(self.live_var.get())
        self.overlay.set_activity("idle" if self.live else "paused")
        self.set_state("Live translation resumed." if self.live else "Live translation paused (right-click to resume).")

    def toggle_panel(self):
        self.settings["show_original"] = bool(self.panel_var.get())
        engine.save_settings(self.settings)
        self.panel.set_visible(self.settings["show_original"])

    def rescan(self):
        self.force, self.retry_at = True, 0.0

    # Scanning: take a picture of the area under the box, and only read it when it changed and then stayed still.
    def scan(self):
        try:
            if (self.client is not None and self.live and not self.busy and not self.applying and not self.scanning
                    and self.now() >= self.retry_at):
                self.scanning = True
                self.take_picture(self.on_picture)
        finally:
            self.root.after(SCAN_MS if self.excluded else BLINK_SCAN_MS, self.scan)

    def grab(self, region):
        try:
            return engine.capture(region)
        except Exception:
            return None

    def take_picture(self, done):
        region = {key: int(value * self.scale) for key, value in self.overlay.region().items()}
        if self.excluded:
            done(self.grab(region))
            return
        self.overlay.set_hidden(True)

        def finish():
            image = self.grab(region)
            self.overlay.set_hidden(False)
            done(image)

        self.root.after(BLINK_WAIT_MS, finish)

    def on_picture(self, image):
        self.scanning = False
        if image is None:
            self.fail("Screen capture failed.")
            return
        sig = signature(image)
        stable = self.prev_sig is not None and picture_difference(sig, self.prev_sig) <= SAME_PICTURE
        changed = self.done_sig is None or picture_difference(sig, self.done_sig) > SAME_PICTURE
        self.prev_sig = sig
        if (stable and changed) or self.force:
            self.force, self.done_sig, self.busy = False, sig, True
            self.colors = box_colors(image)
            self.overlay.set_activity("working")
            threading.Thread(target=self.work, args=(image,), daemon=True).start()

    def work(self, image):
        try:
            start = time.perf_counter()
            lines = engine.run_ocr(image)
            ocr_seconds = time.perf_counter() - start
            text = "\n".join(" ".join(piece["text"] for piece in line) for line in lines)
            if not text:
                self.events.put(("empty", None))
                return
            key = " ".join(text.split())
            if key not in self.cache:
                unsure = [piece["text"] for line in lines for piece in line if piece["conf"] < engine.LOW_CONF]
                start = time.perf_counter()
                result, _ = engine.translate(self.client, text, unsure, engine.source_name(), engine.TARGET_LANGUAGE)
                self.cache[key] = {"translation": result.translation, "language": result.source_language,
                                   "spans": result.uncertain_spans, "unsure_count": len(unsure),
                                   "ai_seconds": time.perf_counter() - start}
            self.events.put(("result", {**self.cache[key], "lines": lines, "ocr_seconds": ocr_seconds,
                                        "text_px": statistics.median(p["h"] for line in lines for p in line)}))
        except Exception as error:
            self.events.put(("failed", engine.describe_error(error)))

    def on_result(self, data):
        self.busy = False
        self.panel.show_lines(data["lines"])
        self.overlay.set_activity("idle" if self.live else "paused")
        self.overlay.show_result(data["translation"], *self.colors, data["text_px"] / self.scale)

        notes = f"OCR {data['ocr_seconds']:.1f} s, translation {data['ai_seconds']:.1f} s."
        if data["language"]:
            notes += f" Language: {data['language']}."
        if data["unsure_count"]:
            notes += f" {data['unsure_count']} unsure piece(s)."
        if data["spans"]:
            notes += " Unsure about: " + "; ".join(data["spans"]) + "."
        if "english" in data["language"].lower():
            notes += " Already English."
        self.set_state(notes + " Machine translation: check it.")

    def on_empty(self, _):
        self.busy = False
        self.panel.show_lines([])
        self.overlay.set_activity("idle" if self.live else "paused")
        self.overlay.show_align()
        self.set_state("No text found under the box.")

    def fail(self, message):
        self.busy = False
        self.retry_at = self.now() + RETRY_AFTER_ERROR
        self.done_sig = None
        self.overlay.set_activity("error")
        if self.overlay.mode == "align":
            self.overlay.show_align(message)
        self.set_state(f"{message} Retrying in a few seconds.", error=True)

    def on_failed(self, message):
        self.fail(message)


def main():
    engine.enable_dpi_awareness()
    App().run()


if __name__ == "__main__":
    main()
