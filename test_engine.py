import sys, types, json, os, io, contextlib
sys.path.insert(0, ".")
pyd = types.ModuleType("pydantic")
class BaseModel:
    def __init__(self, **kw): self.translation = kw.get("translation"); self.uncertain_spans = kw.get("uncertain_spans", []); self.source_language = kw.get("source_language", "")
    @classmethod
    def model_validate_json(cls, s):
        d = json.loads(s)
        if not d.get("translation"): raise ValueError("empty")
        return cls(**d)
pyd.BaseModel = BaseModel; pyd.Field = lambda **k: None
sys.modules["pydantic"] = pyd
import screen_translator as st
st.time.sleep = lambda s: None

def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name); assert cond, name
def resp(c): return types.SimpleNamespace(choices=[types.SimpleNamespace(message=types.SimpleNamespace(content=c))])
class Err(Exception):
    def __init__(self, code=None): self.status_code = code
class APIConnectionError(Exception): pass
class Fake:
    def __init__(self, script, models=None):
        self.script, self.seen = list(script), []
        self.chat = types.SimpleNamespace(completions=types.SimpleNamespace(create=self._c))
        self._models = models
        self.models = types.SimpleNamespace(list=self._list)
    def _c(self, **kw):
        self.seen.append(kw["model"]); self.seen_messages = getattr(self, "seen_messages", []) + [kw["messages"]]; item = self.script.pop(0)
        if isinstance(item, Exception): raise item
        return resp(item)
    def _list(self):
        if self._models is None: raise Err()
        return types.SimpleNamespace(data=[types.SimpleNamespace(id=m) for m in self._models])
good = '<think>x</think>```json\n{"translation": "hello", "source_language": "Spanish", "uncertain_spans": ["mundo"]}\n```'
quiet = lambda *a: None

# connect
st.MODEL = None
c = Fake([Err(502), APIConnectionError(), Err(503), "hi"])
check("connect: recovers in round 2", st.connect(c, log=quiet) == "gpt-oss" and st.MODEL == "gpt-oss" and len(c.seen) == 4)
c = Fake([Err(401)])
try: st.connect(c, log=quiet); check("401 raises", False)
except st.ServiceError as e: check("connect: 401 raises ServiceError at once", "401" in str(e) and len(c.seen) == 1)
c = Fake([Err(503)] * 6, models=["gpt-oss-120b", "qwen3"])
try: st.connect(c, log=quiet); check("down raises", False)
except st.ServiceError as e: check("connect: service down lists the models offered", "gpt-oss-120b" in str(e) and len(c.seen) == 6)
c = Fake([Err()] * 6, models=None)
try: st.connect(c, log=quiet); check("unreachable raises", False)
except st.ServiceError as e: check("connect: unreachable server is explained", "not reachable" in str(e))
logged = []
c = Fake([Err(502), "hi"]); st.connect(c, log=logged.append)
check("connect: progress messages go to the log callback", any("gpt-oss failed" in m for m in logged))
c = Fake([Err(503)] * 6)
buf = io.StringIO()
try:
    with contextlib.redirect_stdout(buf): st.pick_model(c)
except SystemExit as e: check("pick_model (command line) exits with the message", "busy or down" in str(e))

# make_client
openai_stub = types.ModuleType("openai")
openai_stub.OpenAI = lambda api_key, base_url, **kw: types.SimpleNamespace(api_key=api_key, base_url=base_url, **kw)
sys.modules["openai"] = openai_stub
os.environ.pop("NRP_KEY", None)
check("make_client: explicit key is stripped and NRP url used",
      st.make_client("  k  ").api_key == "k" and "nrp-nautilus" in st.make_client("k").base_url)
os.environ["NRP_KEY"] = "from-env"
check("make_client: falls back to the environment variable", st.make_client().api_key == "from-env")
del os.environ["NRP_KEY"]; st.getpass.getpass = lambda prompt: ""
try: st.make_client(); check("no key raises", False)
except st.ServiceError: check("make_client: no key anywhere raises ServiceError", True)

# translate
st.MODEL = "m"
tr, r = st.translate(Fake([good]), "hola", [], "Spanish", "English")
check("translate: strips <think> and code fences", tr.translation == "hello" and r == 0)
c = Fake([Err(429), good]); tr, r = st.translate(c, "hola", [], "Spanish", "English")
check("translate: waits out a 429 and retries", tr.translation == "hello" and len(c.seen) == 2)
c = Fake(["", good]); tr, r = st.translate(c, "hola", [], "Spanish", "English")
check("translate: empty reply retried with more room", r == 1)
c = Fake(["not json", good]); tr, r = st.translate(c, "hola", [], "Spanish", "English")
check("translate: invalid JSON retried once", r == 1)
try: st.translate(Fake(["x", "y"]), "hola", [], "Spanish", "English"); check("fails", False)
except RuntimeError: check("translate: two invalid replies raise RuntimeError", True)
try: st.translate(Fake([Err(500)] * 3), "hola", [], "Spanish", "English"); check("fails", False)
except Err: check("translate: persistent 5xx is raised after 3 tries", True)

# describe_error
d = st.describe_error
check("describe_error: 401", "rejected" in d(Err(401)))
check("describe_error: 429", "Rate limit" in d(Err(429)))
check("describe_error: 5xx", "busy or down (503)" in d(Err(503)))
check("describe_error: connection errors", "Could not reach" in d(APIConnectionError()))
check("describe_error: RuntimeError passes its text", d(RuntimeError("nope")) == "nope")
check("describe_error: unknown errors show their type", d(KeyError("x")).startswith("KeyError"))

# OCR: reading order, allowed characters, CER
seen_kwargs = {}
class FR:
    def readtext(self, img, **kw):
        seen_kwargs.update(kw)
        return [([[60,1],[120,1],[120,11],[60,11]], "mundo", 0.3), ([[0,0],[50,0],[50,10],[0,10]], "Hola", 0.9), ([[0,30],[80,30],[80,40],[0,40]], "Adios", 0.8)]
st._reader = FR()
lines = st.run_ocr(None)
check("run_ocr: reading order (lines top to bottom, left to right)", [[p["text"] for p in l] for l in lines] == [["Hola", "mundo"], ["Adios"]])
check("run_ocr: passes the explicit allowed-character list to the OCR", seen_kwargs.get("allowlist") == st.ALLOWED_CHARS)
check("allowed characters include the Spanish opening marks and accents", all(c in st.ALLOWED_CHARS for c in "¿¡ñáéíóúü"))
check("allowed characters cover the other configured languages", all(c in st.ALLOWED_CHARS for c in "çœßäöàèìùãõ"))
check("allowed characters are only Latin-script (no Cyrillic/CJK)", not any(ord(c) > 0x2100 for c in st.ALLOWED_CHARS))
check("a Spanish-only list is smaller than the multi-language one", len(st.allowed_characters(["es"])) < len(st.ALLOWED_CHARS))
check("cer", st.cer("hola mundo", "hola mundo") == 0 and round(st.cer("hola mundo", "hoia mundo"), 2) == 0.1)

# Spanish opening-mark repair
def lines_of(*rows): return [[{"text": t, "conf": 0.9, "x": i, "yc": 0, "h": 10} for i, t in enumerate(row)] for row in rows]
def joined(lines): return [" ".join(p["text"] for p in line) for line in lines]
fix = lambda *rows: joined(st.repair_punctuation(lines_of(*rows)))
check("repair: 'iDesea ...?' -> '¿Desea ...?' (the reported bug)", fix(["iDesea", "cerrar", "la", "sesión", "ahora?"]) == ["¿Desea cerrar la sesión ahora?"])
check("repair: mark detected as its own piece is merged", fix(["i", "Desea cerrar ahora?"]) == ["¿Desea cerrar ahora?"])
check("repair: exclamation", fix(["iHola", "amigo!"]) == ["¡Hola amigo!"])
check("repair: '?' or '!' used as the opening mark", fix(["?Cómo", "estás?"]) == ["¿Cómo estás?"] and fix(["!Hola!"]) == ["¡Hola!"])
check("repair: j, l, 1 and | variants", all(fix([m + "Qué", "tal?"]) == ["¿Qué tal?"] for m in "jl1|"))
check("repair: second sentence on a later line", fix(["Hola."], ["iQué", "tal?"]) == ["Hola.", "¿Qué tal?"])
check("repair: sentence split over two lines", fix(["iDesea", "cerrar"], ["la", "sesión?"]) == ["¿Desea cerrar", "la sesión?"])
check("no repair: already has the mark", fix(["¿Desea", "ahora?"]) == ["¿Desea ahora?"])
check("no repair: statements", fix(["iDesea", "ahora."]) == ["iDesea ahora."])
check("no repair: Apple product names", fix(["iPhone", "o", "Android?"]) == ["iPhone o Android?"] and fix(["iOS?"]) == ["iOS?"])
check("no repair: English all caps question", fix(["IS", "IT", "READY?"]) == ["IS IT READY?"])
check("no repair: ordinary lowercase words", fix(["inicio", "de", "sesión?"]) == ["inicio de sesión?"])
check("no repair: mid-sentence line start", fix(["Si", "no", "sabes,"], ["iCómo", "lo", "haces?"]) == ["Si no sabes,", "iCómo lo haces?"])
check("no repair: other languages' questions", fix(["Il", "vient", "demain?"]) == ["Il vient demain?"] and fix(["Ist", "das", "gut?"]) == ["Ist das gut?"])
check("repair: runs on the real pipeline output", joined(
    (lambda: (setattr(st, "_reader", types.SimpleNamespace(readtext=lambda img, **kw: [([[0,0],[90,0],[90,10],[0,10]], "iDesea", 0.9), ([[100,0],[190,0],[190,10],[100,10]], "salir?", 0.9)])), st.run_ocr(None))[1])()) == ["¿Desea salir?"])

# prompt and language handling
check("prompt: asks the model to detect the language and handle ¿ ¡", "detect it" in st.make_prompt("English") and "¿" in st.make_prompt("English"))
st.MODEL = "m"
c = Fake([good]); st.translate(c, "bonjour", [], "auto", "English")
check("translate: source 'auto' asks the model to detect the language", "detect it from the text" in c.seen_messages[0][1]["content"])
# ---------- settings: load, save, apply, roll back ----------
import tempfile
tmp = tempfile.mkdtemp()
path = os.path.join(tmp, "settings.json")
check("load_settings: missing file gives the defaults", st.load_settings(path) == st.DEFAULT_SETTINGS)
open(path, "w").write("{not json")
check("load_settings: corrupt file gives the defaults", st.load_settings(path) == st.DEFAULT_SETTINGS)
json.dump({"service": "groq", "source": "fr", "show_original": False, "ocr_folder": "C:/ocr", "model": "m1",
           "local_url": "http://h:1/v1", "api_key": "SECRET", "unknown": 1}, open(path, "w"))
loaded = st.load_settings(path)
check("load_settings: reads known values and ignores unknown ones", loaded["service"] == "groq" and loaded["source"] == "fr"
      and loaded["show_original"] is False and loaded["ocr_folder"] == "C:/ocr" and "api_key" not in loaded and "unknown" not in loaded)
json.dump({"service": "bogus", "source": "xx", "show_original": "yes", "model": 5}, open(path, "w"))
loaded = st.load_settings(path)
check("load_settings: invalid values fall back to the defaults", loaded == st.DEFAULT_SETTINGS)
check("save_settings: writes only the known settings, never a key", st.save_settings({**st.DEFAULT_SETTINGS, "api_key": "SECRET", "key": "SECRET"}, path)
      and "SECRET" not in open(path).read() and set(json.load(open(path))) == set(st.DEFAULT_SETTINGS))
check("save_settings: reports failure instead of crashing", st.save_settings(st.DEFAULT_SETTINGS, os.path.join(tmp, "no", "such", "dir", "s.json")) is False)

st.apply_settings({**st.DEFAULT_SETTINGS, "service": "local", "local_url": "http://localhost:1234/v1"})
check("apply_settings: local server uses the typed address and no pause", st.BACKEND == "local" and st.CFG["url"] == "http://localhost:1234/v1" and st.PAUSE == 0)
st.apply_settings({**st.DEFAULT_SETTINGS, "service": "local", "local_url": "  "})
check("apply_settings: blank local address falls back to the default", st.CFG["url"] == "http://localhost:11434/v1")
check("apply_settings does not modify the shared backend table", st.BACKENDS["local"]["url"] == "http://localhost:11434/v1")
st.apply_settings({**st.DEFAULT_SETTINGS, "service": "bogus"})
check("apply_settings: unknown service falls back to NRP", st.BACKEND == "nrp")
st.apply_settings(st.DEFAULT_SETTINGS); st.MODEL = "gpt-oss"
saved_state = st.snapshot()
st.apply_settings({**st.DEFAULT_SETTINGS, "service": "groq", "source": "de"}); st.MODEL = "other"
st.restore(saved_state)
check("snapshot/restore puts back service, settings and model", st.BACKEND == "nrp" and st.SETTINGS["source"] == "auto" and st.MODEL == "gpt-oss")
st.apply_settings({**st.DEFAULT_SETTINGS, "source": "es"})
check("source_name: language name, or 'auto'", st.source_name() == "Spanish")
st.apply_settings(st.DEFAULT_SETTINGS)
check("source_name: auto by default", st.source_name() == "auto")

# ---------- local model server ----------
st.apply_settings({**st.DEFAULT_SETTINGS, "service": "local"})
check("make_client: a local server needs no key", st.make_client().api_key == "local" and st.make_client().base_url == "http://localhost:11434/v1")
check("make_client: SDK retries are off (we do our own)", st.make_client().max_retries == 0)
c = Fake(["hi"], models=["llama3.2:3b", "qwen2.5:7b"])
check("connect (local, no model typed): uses the first model the server offers", st.connect(c, log=quiet) == "llama3.2:3b")
c = Fake(["hi"], models=["a", "b"]); st.apply_settings({**st.DEFAULT_SETTINGS, "service": "local", "model": "qwen2.5:7b"})
check("connect (local, model typed): uses exactly that model", st.connect(c, log=quiet) == "qwen2.5:7b" and c.seen == ["qwen2.5:7b"])
st.apply_settings({**st.DEFAULT_SETTINGS, "service": "local"})
try: st.connect(Fake([], models=None), log=quiet); check("unreachable raises", False)
except st.ServiceError as e: check("connect (local): unreachable server is explained", "Ollama or LM Studio" in str(e) and "localhost:11434" in str(e))
try: st.connect(Fake([], models=[]), log=quiet); check("empty raises", False)
except st.ServiceError as e: check("connect (local): no model loaded is explained", "no model loaded" in str(e))
c = Fake([Err(500)], models=["a"])
try: st.connect(c, log=quiet); check("fail raises", False)
except st.ServiceError: check("connect (local): one round only, no 15 s waiting", len(c.seen) == 1)
check("describe_error (local): connection problems point at the local server",
      "local model server" in st.describe_error(APIConnectionError()))
st.apply_settings(st.DEFAULT_SETTINGS)
check("describe_error (remote): unchanged wording", "AI service" in st.describe_error(APIConnectionError()))

os.environ.pop("NRP_KEY", None)
try: st.make_client(ask=False); check("no key raises", False)
except st.ServiceError as e: check("make_client(ask=False): never prompts the terminal, raises instead", "No API key" in str(e))

# ---------- OCR: model folder, per-language characters ----------
easyocr_stub = types.ModuleType("easyocr")
built = []
def Reader(languages, **options):
    built.append((languages, options))
    if options.get("model_storage_directory") == str(tmp) + "/broken": raise FileNotFoundError("Missing latin_g2.pth")
    return ("reader", options)
easyocr_stub.Reader = Reader
sys.modules["easyocr"] = easyocr_stub
folder = os.path.join(tmp, "weights"); os.makedirs(folder)
broken = os.path.join(tmp, "broken"); os.makedirs(broken)
check("build_reader: default downloads as usual", st.build_reader()[1] == {} and built[-1][0] == st.OCR_LANGUAGES)
check("build_reader: a folder loads local weights and never downloads",
      st.build_reader(folder)[1] == {"model_storage_directory": folder, "download_enabled": False})
try: st.build_reader(os.path.join(tmp, "missing")); check("missing folder raises", False)
except st.ServiceError as e: check("build_reader: missing folder is explained", "not found" in str(e))
try: st.build_reader(broken); check("broken folder raises", False)
except st.ServiceError as e: check("build_reader: unusable weights are explained with the file names", "craft_mlt_25k.pth" in str(e) and "latin_g2.pth" in str(e))
st._reader = None
st.apply_settings({**st.DEFAULT_SETTINGS, "ocr_folder": folder})
first = st.get_reader()
check("get_reader: builds once from the saved folder and caches", st.get_reader() is first and first[1]["model_storage_directory"] == folder)
st.set_reader(("other",))
check("set_reader replaces the reader", st.get_reader() == ("other",))
st._reader = None; st.apply_settings(st.DEFAULT_SETTINGS)

st.apply_settings({**st.DEFAULT_SETTINGS, "source": "es"})
spanish_only = st.ocr_allowlist()
check("OCR characters (Spanish): Spanish marks and accents, not German or French letters",
      all(c in spanish_only for c in "¿¡ñáéíóú") and not any(c in spanish_only for c in "ßœç"))
st.apply_settings({**st.DEFAULT_SETTINGS, "source": "de"})
check("OCR characters (German): ß and umlauts, not ñ", all(c in st.ocr_allowlist() for c in "ßäöü") and "ñ" not in st.ocr_allowlist())
st.apply_settings(st.DEFAULT_SETTINGS)
check("OCR characters (detect): all configured languages", st.ocr_allowlist() == st.ALLOWED_CHARS)

class OneLine:
    def readtext(self, img, **kw):
        seen_kwargs.clear(); seen_kwargs.update(kw)
        return [([[0,0],[90,0],[90,10],[0,10]], "iDesea", 0.9), ([[100,0],[190,0],[190,10],[100,10]], "salir?", 0.9)]
st._reader = OneLine()
st.apply_settings({**st.DEFAULT_SETTINGS, "source": "fr"})
french = joined(st.run_ocr(None))
check("run_ocr: the Spanish punctuation repair is skipped for a French selection", french == ["iDesea salir?"])
check("run_ocr: passes the character list of the selected language", seen_kwargs["allowlist"] == st.allowed_characters(["fr", "en"]))
st.apply_settings({**st.DEFAULT_SETTINGS, "source": "es"})
check("run_ocr: repair is on for Spanish", joined(st.run_ocr(None)) == ["¿Desea salir?"])
st.apply_settings(st.DEFAULT_SETTINGS)
check("run_ocr: repair is on while detecting", joined(st.run_ocr(None)) == ["¿Desea salir?"])

print("\nENGINE CHECKS PASSED")
