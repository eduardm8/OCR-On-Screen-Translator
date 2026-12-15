"""Minimal stand-in for tkinter so app.py's logic can run without a display."""
import math
import re
import sys
import types


class Font:
    def __init__(self):
        self.size, self.weight = 10, "normal"
    def copy(self):
        f = Font(); f.size, f.weight = self.size, self.weight; return f
    def configure(self, **kw):
        self.size = kw.get("size", self.size); self.weight = kw.get("weight", self.weight)


class Misc:
    def __init__(self, master=None, **kw):
        self.master, self.opts, self.callbacks, self.children = master, dict(kw), {}, []
        self.w, self.h, self.x, self.y = 200, 100, 0, 0
        self.attrs, self.state_name, self.destroyed = {}, "normal", False
        self.content = []
        if master is not None:
            master.children.append(self)
    def config(self, **kw): self.opts.update(kw)
    configure = config
    def pack(self, **kw): pass
    def place(self, **kw): pass
    def destroy(self): self.destroyed = True
    def bind(self, seq, fn): self.callbacks[seq] = fn
    def focus_set(self): pass
    def attributes(self, name, value=None):
        if value is not None: self.attrs[name] = value
        return self.attrs.get(name)
    def geometry(self, spec):
        m = re.fullmatch(r"(?:(\d+)x(\d+))?(?:\+(-?\d+)\+(-?\d+))?", spec)
        assert m, spec
        if m.group(1): self.w, self.h = int(m.group(1)), int(m.group(2))
        if m.group(3): self.x, self.y = int(m.group(3)), int(m.group(4))
    def winfo_width(self): return self.w
    def winfo_height(self): return self.h
    def winfo_x(self): return self.x
    def winfo_y(self): return self.y
    winfo_rootx, winfo_rooty = winfo_x, winfo_y
    def winfo_screenwidth(self): return 1920
    def winfo_screenheight(self): return 1080
    def winfo_reqwidth(self): return 500
    def grid(self, **kw): pass
    def columnconfigure(self, *a, **k): pass
    def winfo_fpixels(self, spec): return Misc.dpi
    def update_idletasks(self): pass
    def update(self): pass
    def winfo_id(self): return 1
    def protocol(self, name, fn): self.callbacks[name] = fn
    def after(self, ms, fn=None, *args):
        Misc.pending.append((ms, fn, args)); return len(Misc.pending)
    def after_cancel(self, job): pass
    def state(self): return self.state_name
    def withdraw(self): self.state_name = "withdrawn"
    def deiconify(self): self.state_name = "normal"
    def lift(self): pass
    def overrideredirect(self, flag): pass
    def title(self, text): pass
    def mainloop(self): pass
    def tag_config(self, *a, **k): pass
    def create_polygon(self, *a, **k): self.content.append(("polygon", a))
    def create_oval(self, *a, **k): self.content.append(("oval", a))
    # Text / Entry
    def insert(self, index, text, tags=()): self.content.append((text, tags))
    def delete(self, a, b): self.content = []
    def get(self, *a): return self.opts.get("value", "")
    # Label: pretend text height from font size, wrap width and padding
    def winfo_reqheight(self):
        if "font" not in self.opts: return 600
        font, text, wrap = self.opts["font"], self.opts.get("text", ""), self.opts.get("wraplength", 0)
        px = abs(font.size)
        char_w, line_h = 0.55 * px, 1.4 * px
        per_line = max(1, int(wrap // char_w)) if wrap else 10 ** 9
        lines = sum(max(1, math.ceil(len(p) / per_line)) for p in text.split("\n"))
        return int(lines * line_h + 2 * self.opts.get("pady", 0))


Misc.pending = []
Misc.dpi = 96.0


class Menu(Misc):
    def __init__(self, master=None, **kw):
        super().__init__(master, **kw)
        self.entries, self.popped = [], None
    def add_command(self, **kw): self.entries.append(("command", kw))
    def add_checkbutton(self, **kw): self.entries.append(("check", kw))
    def add_separator(self): self.entries.append(("sep", {}))
    def entryconfig(self, index, **kw): self.entries[index][1].update(kw)
    def tk_popup(self, x, y): self.popped = (x, y)
    def grab_release(self): pass


class OptionMenu(Misc):
    def __init__(self, master, variable, value, *values, command=None, **kw):
        super().__init__(master, **kw)
        self.variable, self.values, self.command = variable, (value,) + values, command
    def choose(self, value):
        self.variable.set(value)
        if self.command: self.command(value)


class StringVar:
    def __init__(self, value=""): self.value = value
    def get(self): return self.value
    def set(self, value): self.value = value


class BooleanVar:
    def __init__(self, value=False): self.value = value
    def get(self): return self.value
    def set(self, value): self.value = value


class TclError(Exception):
    pass


def install():
    tk = types.ModuleType("tkinter")
    for name in ("Tk", "Toplevel", "Frame", "Label", "Entry", "Button", "Text", "Canvas", "LabelFrame", "Checkbutton"):
        setattr(tk, name, type(name, (Misc,), {}))
    tk.Menu, tk.BooleanVar, tk.StringVar, tk.OptionMenu, tk.TclError = Menu, BooleanVar, StringVar, OptionMenu, TclError
    dialogs = types.ModuleType("tkinter.filedialog")
    dialogs.askdirectory = lambda **kw: ""
    tk.filedialog = dialogs
    sys.modules["tkinter.filedialog"] = dialogs
    font_mod = types.ModuleType("tkinter.font")
    font_mod.nametofont = lambda name: Font()
    font_mod.Font = Font
    tk.font = font_mod
    sys.modules["tkinter"], sys.modules["tkinter.font"] = tk, font_mod
    return tk
