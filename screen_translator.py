"""Engine shared by app.py and the evaluation scripts: settings, screen capture, OCR and translation."""
import getpass
import json
import os
import re
import statistics
import string
import sys
import threading
import time

from pydantic import BaseModel, Field

# Settings: fixed values first, then the user settings that app.py lets you change (saved in settings.json, never the API key).
OCR_LANGUAGES = ["es", "fr", "de", "pt", "it", "en"]
TARGET_LANGUAGE = "English"
LOW_CONF = 0.50
MAX_TOKENS = 1000
TIMEOUT_SECONDS = 90
SETTINGS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "settings.json")

BACKENDS = {
    "nrp": {"url": "https://ellm.nrp-nautilus.io/v1", "key_name": "NRP_KEY",
            "models": ["gpt-oss", "qwen3", "qwen3-small"], "pause": 1},
    "groq": {"url": "https://api.groq.com/openai/v1", "key_name": "GROQ_API_KEY",
             "models": ["llama-3.3-70b-versatile", "llama-3.1-8b-instant"], "pause": 2},
    "gemini": {"url": "https://generativelanguage.googleapis.com/v1beta/openai/", "key_name": "GEMINI_API_KEY",
               "models": ["gemini-flash-lite-latest", "gemini-flash-latest"], "pause": 5},
    "local": {"url": "http://localhost:11434/v1", "key_name": "LOCAL_API_KEY", "models": [], "pause": 0, "timeout": 180},
}
LANG_NAMES = {"es": "Spanish", "en": "English", "fr": "French", "de": "German", "pt": "Portuguese", "it": "Italian"}
SOURCE_CHOICES = {"auto": "Detect language", **{code: LANG_NAMES[code] for code in ("es", "fr", "de", "pt", "it", "en")}}
DEFAULT_SETTINGS = {"service": "nrp", "model": "", "local_url": BACKENDS["local"]["url"], "ocr_folder": "",
                    "show_original": True, "source": "auto"}

SETTINGS = dict(DEFAULT_SETTINGS)
BACKEND, CFG, PAUSE = "nrp", dict(BACKENDS["nrp"]), BACKENDS["nrp"]["pause"]
MODEL = None


def apply_settings(settings):
    """Makes these settings the active ones (service, model, server address, source language)."""
    global SETTINGS, BACKEND, CFG, PAUSE
    SETTINGS = {key: settings.get(key, default) for key, default in DEFAULT_SETTINGS.items()}
    BACKEND = SETTINGS["service"] if SETTINGS["service"] in BACKENDS else "nrp"
    CFG = dict(BACKENDS[BACKEND])
    if BACKEND == "local":
        CFG["url"] = SETTINGS["local_url"].strip() or BACKENDS["local"]["url"]
    PAUSE = CFG["pause"]


def snapshot():
    return {"settings": dict(SETTINGS), "model": MODEL}


def restore(saved):
    """Puts back the settings and model saved by snapshot(), after a failed change."""
    global MODEL
    apply_settings(saved["settings"])
    MODEL = saved["model"]


def load_settings(path=SETTINGS_FILE):
    settings = dict(DEFAULT_SETTINGS)
    try:
        with open(path, encoding="utf-8") as file:
            saved = json.load(file)
        for key, default in DEFAULT_SETTINGS.items():
            if key in saved and type(saved[key]) is type(default):
                settings[key] = saved[key]
    except (OSError, ValueError, AttributeError, TypeError):
        pass
    if settings["service"] not in BACKENDS:
        settings["service"] = DEFAULT_SETTINGS["service"]
    if settings["source"] not in SOURCE_CHOICES:
        settings["source"] = "auto"
    return settings


def save_settings(settings, path=SETTINGS_FILE):
    """Saves the user settings. The API key is never part of them. Returns False if the file cannot be written."""
    try:
        with open(path, "w", encoding="utf-8") as file:
            json.dump({key: settings[key] for key in DEFAULT_SETTINGS}, file, indent=2)
        return True
    except OSError:
        return False


def source_name():
    """The source language for the translation prompt: 'auto' or a language name."""
    return LANG_NAMES.get(SETTINGS["source"], "auto")


apply_settings(DEFAULT_SETTINGS)


# Screen capture: DPI setup, region selector (used by collect_testset.py) and the grab itself.
def enable_dpi_awareness():
    """Makes Windows report real pixel sizes so window and screen coordinates match. Call before creating any window."""
    if sys.platform != "win32":
        return
    import ctypes
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def countdown(seconds):
    for i in range(int(seconds), 0, -1):
        print(f"  selector opens in {i}...", end="\r", flush=True)
        time.sleep(1)
    print(" " * 40, end="\r")


def select_region():
    """Full-screen drag selector. Returns {"left", "top", "width", "height"} or None (Esc or a plain click)."""
    import tkinter as tk
    import mss

    with mss.mss() as sct:
        monitor = sct.monitors[1]

    root = tk.Tk()
    root.attributes("-fullscreen", True)
    root.attributes("-topmost", True)
    root.attributes("-alpha", 0.3)
    root.configure(bg="black", cursor="crosshair")
    canvas = tk.Canvas(root, bg="black", highlightthickness=0)
    canvas.pack(fill="both", expand=True)
    tk.Label(root, text="Drag over the text.   Esc = cancel", bg="black", fg="white").place(x=20, y=20)

    scale = monitor["width"] / root.winfo_screenwidth()
    drag = {}

    def on_press(event):
        drag["x0"], drag["y0"] = event.x, event.y
        drag["box"] = canvas.create_rectangle(event.x, event.y, event.x, event.y, outline="red", width=2)

    def on_move(event):
        canvas.coords(drag["box"], drag["x0"], drag["y0"], event.x, event.y)

    def on_release(event):
        drag["x1"], drag["y1"] = event.x, event.y
        root.destroy()

    def on_escape(event):
        drag.clear()
        root.destroy()

    canvas.bind("<ButtonPress-1>", on_press)
    canvas.bind("<B1-Motion>", on_move)
    canvas.bind("<ButtonRelease-1>", on_release)
    root.bind("<Escape>", on_escape)
    root.mainloop()
    time.sleep(0.3)

    if "x1" not in drag:
        return None
    left, right = sorted((drag["x0"], drag["x1"]))
    top, bottom = sorted((drag["y0"], drag["y1"]))
    if right - left < 5 or bottom - top < 5:
        return None
    return {"left": int(monitor["left"] + left * scale), "top": int(monitor["top"] + top * scale),
            "width": int((right - left) * scale), "height": int((bottom - top) * scale)}


def capture(region):
    """Returns the region as a BGR NumPy image."""
    import mss
    import numpy as np

    with mss.mss() as sct:
        shot = sct.grab(region)
    return np.array(shot)[:, :, :3]


# OCR: EasyOCR runs locally. All Latin-script languages share one model, so supporting several costs no speed.
ACCENTS = {"es": "áéíóúüñÁÉÍÓÚÜÑ¿¡", "fr": "àâæçéèêëîïôœùûüÿÀÂÆÇÉÈÊËÎÏÔŒÙÛÜŸ«»", "de": "äöüßÄÖÜ",
           "pt": "áàâãçéêíóôõúüÁÀÂÃÇÉÊÍÓÔÕÚÜ", "it": "àèéìíîòóùúÀÈÉÌÍÎÒÓÙÚ"}


def allowed_characters(languages):
    """Every character the OCR may output. Passed explicitly so marks like ¿ and ¡ are never excluded."""
    chars = string.ascii_letters + string.digits + string.punctuation + " “”‘’–—…€°"
    return "".join(sorted(set(chars + "".join(ACCENTS.get(lang, "") for lang in languages))))


ALLOWED_CHARS = allowed_characters(OCR_LANGUAGES)


def ocr_allowlist():
    """All configured languages when detecting; just the chosen language (plus English) when one is selected."""
    if SETTINGS["source"] == "auto":
        return ALLOWED_CHARS
    return allowed_characters([SETTINGS["source"], "en"])


OPENING_MARK = {"?": "¿", "!": "¡"}
APPLE_WORDS = {"iphone", "ipad", "ipod", "ios", "ipados", "imac", "icloud", "itunes", "imessage", "imovie", "iwork"}
_reader = None
_reader_lock = threading.Lock()


def build_reader(folder=""):
    """Creates the OCR reader. With a folder, loads EasyOCR weight files from it and never downloads."""
    import easyocr
    options = {}
    if folder:
        if not os.path.isdir(folder):
            raise ServiceError(f"OCR model folder not found: {folder}")
        options = {"model_storage_directory": folder, "download_enabled": False}
    try:
        return easyocr.Reader(OCR_LANGUAGES, **options)
    except Exception as error:
        if folder:
            raise ServiceError("Could not load the OCR model from that folder. It needs EasyOCR's weight files "
                               "(craft_mlt_25k.pth and latin_g2.pth).") from error
        raise


def get_reader():
    global _reader
    with _reader_lock:
        if _reader is None:
            _reader = build_reader(SETTINGS["ocr_folder"])
        return _reader


def set_reader(reader):
    global _reader
    with _reader_lock:
        _reader = reader


def repair_punctuation(lines):
    """Safety net for Spanish opening marks read as another character: 'iDesea ahora?' becomes '¿Desea ahora?'."""
    for index, line in enumerate(lines):
        if index and not re.search(r"[.?!¿¡:]$", lines[index - 1][-1]["text"]):
            continue
        sentence = " ".join(p["text"] for later in lines[index:] for p in later)
        end = re.search(r"[.?!]", sentence[1:])
        mark = OPENING_MARK.get(end.group()) if end else None
        if mark is None or mark in sentence[:end.start() + 1]:
            continue
        first = line[0]["text"]
        if len(first) == 1 and first in "ijl|!?" and len(line) > 1 and line[1]["text"][:1].isupper():
            line[1]["text"] = mark + line[1]["text"]
            del line[0]
        elif len(first) > 1 and first.lower().rstrip(".,;:!?") not in APPLE_WORDS and (
                (first[0] in "ijl1|" and first[1].isupper()) or (OPENING_MARK.get(first[0]) == mark and first[1].isalpha())):
            line[0]["text"] = mark + first[1:]
    return lines


def run_ocr(image):
    """Returns a list of lines; each line is a list of pieces {"text", "conf", "x", "yc", "h"}."""
    pieces = []
    for box, text, conf in get_reader().readtext(image, allowlist=ocr_allowlist()):
        ys = [point[1] for point in box]
        xs = [point[0] for point in box]
        pieces.append({"text": text.strip(), "conf": float(conf), "x": min(xs),
                       "yc": sum(ys) / len(ys), "h": max(ys) - min(ys)})
    pieces = [p for p in pieces if p["text"]]
    if not pieces:
        return []

    pieces.sort(key=lambda p: p["yc"])
    typical_height = statistics.median(p["h"] for p in pieces)
    lines = [[pieces[0]]]
    for p in pieces[1:]:
        line_y = statistics.mean(q["yc"] for q in lines[-1])
        if abs(p["yc"] - line_y) <= 0.6 * typical_height:
            lines[-1].append(p)
        else:
            lines.append([p])
    lines = [sorted(line, key=lambda p: p["x"]) for line in lines]
    return repair_punctuation(lines) if SETTINGS["source"] in ("auto", "es") else lines


def cer(reference, ocr_text):
    """Character error rate of ocr_text against the correct text (0 = perfect)."""
    reference, ocr_text = " ".join(reference.split()), " ".join(ocr_text.split())
    previous = list(range(len(ocr_text) + 1))
    for i, ref_char in enumerate(reference, 1):
        current = [i]
        for j, ocr_char in enumerate(ocr_text, 1):
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (ref_char != ocr_char)))
        previous = current
    return previous[-1] / max(len(reference), 1)


# Translation: OpenAI-compatible chat API; the reply must be JSON that matches Translation.
class Translation(BaseModel):
    translation: str = Field(min_length=1)
    source_language: str = ""
    uncertain_spans: list[str] = []


class ServiceError(Exception):
    """A problem (AI service, OCR model, settings) whose message can be shown to the user as is."""


def make_prompt(target):
    return (
        "You translate text that was extracted from a screenshot by OCR. The OCR may contain "
        "mistakes (wrong letters, split or merged words, stray symbols). "
        f"Translate the intended meaning into {target}. Keep the line breaks. "
        "The text may be in any Latin-script language: detect it. The OCR often misreads the Spanish opening "
        "marks ¿ and ¡ as i, j, l or 1; treat them as punctuation. "
        "Do not add explanations or notes. Never invent text that is not present. "
        "If a word looks like an OCR error and you cannot tell what it was, keep it as written "
        "and list it in uncertain_spans.\n"
        "Reply with ONLY a JSON object, no markdown, in exactly this form:\n"
        '{"translation": "<text>", "source_language": "<language name>", "uncertain_spans": ["<text>"]}'
    )


def make_client(key=None, ask=True):
    """Creates the API client. Uses the given key, else the environment variable, else (if ask) asks in the terminal."""
    from openai import OpenAI
    if BACKEND == "local":
        return OpenAI(api_key=(key or "local").strip(), base_url=CFG["url"], max_retries=0)
    key = (key or os.environ.get(CFG["key_name"], "")).strip()
    if not key and ask:
        key = getpass.getpass(f"Paste your {CFG['key_name']} (typing is hidden): ").strip()
    if not key:
        raise ServiceError("No API key entered.")
    return OpenAI(api_key=key, base_url=CFG["url"], max_retries=0)


def connect(client, log=print):
    """Finds the first model that answers and stores it in MODEL. Raises ServiceError on failure."""
    global MODEL
    timeout = CFG.get("timeout", TIMEOUT_SECONDS)
    names = [SETTINGS["model"]] if SETTINGS["model"] else list(CFG["models"])
    if not names:
        try:
            names = [m.id for m in client.models.list().data]
        except Exception:
            raise ServiceError(f"Could not reach the model server at {CFG['url']}. Start Ollama or LM Studio, "
                               "load a model, and check the address in settings.")
        if not names:
            raise ServiceError("The model server is running but has no model loaded. Load one in Ollama or LM Studio.")

    rounds = 1 if BACKEND == "local" else 2
    for round_number in range(rounds):
        for name in names:
            try:
                client.chat.completions.create(model=name, max_tokens=MAX_TOKENS, timeout=timeout,
                                               messages=[{"role": "user", "content": "Say hello in one word."}])
                MODEL = name
                return name
            except Exception as error:
                status = getattr(error, "status_code", None)
                log(f"Model {name} failed: {type(error).__name__} {status or ''}")
                if status == 401:
                    raise ServiceError("The key was rejected (401). Check that you pasted the whole key.")
        if round_number == 0 and rounds > 1:
            log("No model answered. Waiting 15 s and trying once more...")
            time.sleep(15)

    message = "No model answered. The service is probably busy or down; try again in a few minutes."
    try:
        offered = ", ".join(sorted(m.id for m in client.models.list().data))
        message += f" Models offered right now: {offered}."
    except Exception:
        message += " The server did not return its model list, so it is not reachable."
    raise ServiceError(message)


def pick_model(client):
    """Command-line wrapper around connect() for evaluate.py."""
    try:
        print(f"Connected to '{BACKEND}', using model: {connect(client)}")
    except ServiceError as error:
        sys.exit(str(error))


def ask_ai(client, messages, max_tokens):
    """One chat call; retries twice, 15 s apart, when the service answers 'busy' (429 or 5xx)."""
    for attempt in range(3):
        try:
            response = client.chat.completions.create(model=MODEL, messages=messages, temperature=0,
                                                      max_tokens=max_tokens, timeout=CFG.get("timeout", TIMEOUT_SECONDS))
            text = response.choices[0].message.content or ""
            return re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()
        except Exception as error:
            status = getattr(error, "status_code", None)
            if status in (429, 500, 502, 503, 504) and attempt < 2:
                time.sleep(15)
            else:
                raise


def parse_answer(text):
    """Turns the model's reply into a Translation. Raises ValueError if it is not valid."""
    text = re.sub(r"^```(?:json)?|```$", "", text, flags=re.MULTILINE).strip()
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        raise ValueError("no JSON object in the reply")
    return Translation.model_validate_json(text[start:end + 1])


def translate(client, text, low_conf_pieces, source_name, target):
    """Returns (Translation, retries). Retries once on an empty or invalid reply, then raises RuntimeError."""
    source = "unknown, detect it from the text" if source_name == "auto" else source_name
    user_message = f"Source language: {source}\nTarget language: {target}\n\nOCR text:\n{text}"
    if low_conf_pieces:
        user_message += "\n\nLow-confidence OCR pieces (may be misread):\n" + "\n".join(f"- {p}" for p in low_conf_pieces)
    messages = [{"role": "system", "content": make_prompt(target)},
                {"role": "user", "content": user_message}]

    retries, max_tokens = 0, MAX_TOKENS
    for attempt in range(2):
        reply = ask_ai(client, messages, max_tokens)
        try:
            return parse_answer(reply), retries
        except ValueError:
            retries += 1
            if not reply:
                max_tokens *= 2
            else:
                messages += [{"role": "assistant", "content": reply},
                             {"role": "user", "content": "That was not valid. Reply with ONLY the JSON object."}]
    raise RuntimeError("The AI did not return a valid answer after a retry.")


def describe_error(error):
    """Short message for the user."""
    if isinstance(error, ServiceError):
        return str(error)
    status = getattr(error, "status_code", None)
    name = type(error).__name__
    if status == 401:
        return "The key was rejected (401). Check that you pasted the whole key."
    if status == 429:
        return "Rate limit reached (429). Wait a minute and try again."
    if status in (500, 502, 503, 504):
        return f"The AI service is busy or down ({status}). Try again in a few minutes."
    if name in ("APIConnectionError", "APITimeoutError") and BACKEND == "local":
        return "Could not reach the local model server (not running, wrong address, or too slow). Check Ollama or LM Studio."
    if name in ("APIConnectionError", "APITimeoutError"):
        return "Could not reach the AI service (connection problem or timeout). Check your internet and try again."
    if isinstance(error, RuntimeError):
        return str(error)
    return f"{name}: {error}"
