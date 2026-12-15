import sys, types, difflib, os, csv, builtins, shutil, io, contextlib, tempfile
import numpy as np, cv2

ROOT = os.path.abspath(".")
sys.path.insert(0, ROOT)
WORK = tempfile.mkdtemp()
os.chdir(WORK)

# ---- stubs for packages that are not installed in this sandbox ----
pyd = types.ModuleType("pydantic")
class BaseModel: pass
pyd.BaseModel = BaseModel; pyd.Field = lambda **k: None
sys.modules["pydantic"] = pyd
sb = types.ModuleType("sacrebleu"); sbm = types.ModuleType("sacrebleu.metrics")
class CHRF:
    def sentence_score(self, hyp, refs):
        return types.SimpleNamespace(score=100 * difflib.SequenceMatcher(None, hyp, refs[0]).ratio())
sbm.CHRF = CHRF; sb.metrics = sbm
sys.modules["sacrebleu"] = sb; sys.modules["sacrebleu.metrics"] = sbm

import screen_translator as st
import evaluate as ev
import collect_testset as ct

# ---- synthetic test set ----
CASES = [
    ("clear", "Guardar los cambios y salir", "Save the changes and exit"),
    ("clear", "Configuración de la cuenta", "Account settings"),
    ("clear", "¿Desea cerrar la sesión ahora?", "Do you want to log out now?"),
    ("small", "Los términos y condiciones se aplican", "Terms and conditions apply"),
    ("small", "Más información en la página de ayuda", "More information on the help page"),
    ("crowded", "Inicio Productos Ofertas Contacto", "Home Products Deals Contact"),
    ("clear", "ERRORCASE texto de prueba", "ERRORCASE test text"),
    ("low_contrast", "Atención: la sesión caducará pronto", "Warning: your session will expire soon"),
    ("low_contrast", "Guardar para continuar", "Save to continue"),
]
widths = {100 + 10 * i: i for i in range(len(CASES))}
TRANS = {c[1]: c[2] for c in CASES}

root = "tmp_ts"; shutil.rmtree(root, ignore_errors=True); os.makedirs(f"{root}/images")
with open(f"{root}/manifest.csv", "w", newline="", encoding="utf-8-sig") as f:
    w = csv.writer(f); w.writerow(ct.FIELDS)
    for i, (cond, ref, tr) in enumerate(CASES):
        img = np.full((40, 100 + 10 * i, 3), 255, np.uint8)
        cv2.imencode(".png", img)[1].tofile(f"{root}/images/case_{i+1:03d}.png")
        w.writerow([f"case_{i+1:03d}", f"images/case_{i+1:03d}.png", cond, ref, tr, ""])
    w.writerow(["case_010", "images/case_010.png", "clear", "", "", ""])      # blank reference: must be skipped

class FakeReader:
    def readtext(self, img, **kw):
        h, w = img.shape[:2]
        scale = 1 if w in widths else 2
        i = widths[w // scale]
        cond, ref, _ = CASES[i]
        corrupt = cond in ("small", "low_contrast") and scale == 1
        out = []
        for k, line in enumerate(ref.split("\n")):
            text = line.replace("a", "o", 3) if corrupt else line
            out.append(([[0, 20*k], [100, 20*k], [100, 20*k+15], [0, 20*k+15]], text, 0.3 if corrupt else 0.92))
        return out
st.get_reader = lambda *a: FakeReader()
st.make_client = lambda: object()
st.pick_model = lambda c: print("(stub) model picked")
seen = {}
def fake_translate(client, text, low, src, tgt):
    seen[text] = seen.get(text, 0) + 1
    if "ERRORCASE" in text:
        raise RuntimeError("LLM did not return valid structured output after a retry")
    tr = TRANS.get(text, "garbled: " + text)
    if text == CASES[2][1] and seen[text] == 2:
        tr += " (variation)"                       # nondeterministic case
    retries = 1 if text == CASES[1][1] and seen[text] == 1 else 0
    return types.SimpleNamespace(translation=tr, uncertain_spans=[]), retries
st.translate = fake_translate

# ---- 1) full evaluation ----
sys.argv = ["evaluate.py", "--manifest", f"{root}/manifest.csv", "--out", "res_full", "--repeats", "2", "--fix-variant", "upscale2"]
ev.main()
for fn in ["per_image.csv", "summary.txt", "failures.csv", "cer_by_condition.png", "confidence_vs_cer.png",
           "ratings_template.csv", "summary_by_condition.csv"]:
    assert os.path.exists(f"res_full/{fn}"), fn
print("\nOK: all outputs written")

# ---- 2) human ratings + summarize-only with a different threshold ----
import pandas as pd
tmpl = ev.read_csv_any("res_full/ratings_template.csv")
for name, score in (("anna", 5), ("ben", 3)):
    t = tmpl.copy(); t["rater"] = name
    t[["meaning", "completeness", "readability"]] = score
    t.to_csv(f"res_full/ratings_{name}.csv", index=False, encoding="utf-8-sig")
sys.argv = ["evaluate.py", "--out", "res_full", "--summarize-only", "--fail-cer", "0.25"]
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    ev.main()
out = buf.getvalue()
assert "HUMAN RATINGS (1-5): 2 rater(s), 9 images rated" in out, out
print("OK: summarize-only with ratings")

# ---- 3) OCR only ----
sys.argv = ["evaluate.py", "--manifest", f"{root}/manifest.csv", "--out", "res_ocr", "--skip-llm"]
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    ev.main()
assert "n/a" in buf.getvalue() and os.path.exists("res_ocr/summary.txt")
assert not os.path.exists("res_ocr/ratings_template.csv")
print("OK: --skip-llm run")

# ---- 4) collector with scripted input ----
st.countdown = lambda s: None
st.select_region = lambda: {"left": 0, "top": 0, "width": 50, "height": 20}
st.capture = lambda region: np.full((20, 50, 3), 200, np.uint8)
answers = iter(["", "c", "Hola\\nmundo", "Hello\\nworld", "", "s", "", "", "q"])
builtins.input = lambda prompt="": next(answers)
sys.argv = ["collect_testset.py", "--dir", "tmp_collect", "--delay", "0"]
shutil.rmtree("tmp_collect", ignore_errors=True)
with contextlib.redirect_stdout(io.StringIO()):
    ct.main()
rows = list(csv.reader(open("tmp_collect/manifest.csv", encoding="utf-8-sig", newline="")))
print("collector manifest:", rows)
assert rows[1][3] == "Hola\nmundo" and rows[2][2] == "small" and os.path.exists("tmp_collect/images/case_002.png")
print("OK: collector")

os.chdir(ROOT)
shutil.rmtree(WORK, ignore_errors=True)
print("\nEVALUATION CHECKS PASSED")
