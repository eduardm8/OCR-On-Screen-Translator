# Screen Translator

Live desktop translator. You place a box over text on your screen and it translates whatever is under the box, automatically, directly over the original text. The original (recognized) text can be shown beside the box.

## How to run

1. Python 3.11 or 3.12. Install the packages: `pip install -r requirements.txt` (EasyOCR installs PyTorch, so this takes a few minutes).
2. Start the app: `python app.py`. The first start downloads the OCR model.
3. API setup: click the **gear icon** just above the box's top-right corner, paste your API key (for the course server, your NRP LLM token), and click **Apply**. The key is kept in memory only and never written to disk. If the key is already in the environment variable named in settings (for example `NRP_KEY`), the app connects by itself at start-up.
4. Drag the blue box over some text. Resize it from any edge or corner like a normal window. It translates by itself; the box turns solid and shows the translation.
5. Right-click the box for quick options: pause or resume live translation, show or hide the original text, translate again now, settings, quit.

Border colours: amber = reading/translating, red = problem (message in the side panel or the right-click menu), grey = paused.

## Settings (gear icon)

| Setting | What it does |
|---|---|
| Service | NRP (course server), Groq, Gemini, or a local model server |
| API key | Pasted here, kept in memory only. Empty = keep the current key |
| Local server address / Model name | For a local model: start Ollama (`http://localhost:11434/v1`) or LM Studio (`http://localhost:1234/v1`), load a model there, choose "Local model server". Model name empty = the first model the server offers |
| Translate from | Detect language (default), Spanish, French, German, Portuguese, Italian or English |
| OCR model folder | Optional folder with EasyOCR weight files (`craft_mlt_25k.pth`, `latin_g2.pth`). Empty = default download |
| Show original text beside the box | Turns the side panel on or off |

Settings are saved in `settings.json` (never the API key). If Apply fails (wrong key, server not reachable, bad OCR folder), everything stays as it was and the reason is shown in the settings window.

## How it works

```
box position -> screen capture (box excluded) -> changed and then still? -> EasyOCR (local) -> LLM (JSON, validated) -> solid overlay
```

- The box scans the area under it about twice a second. It reads the text only when the picture has changed and then stayed still, so videos, scrolling and window moves do not trigger a read on every frame. Repeated text reuses the earlier translation instead of calling the model again.
- Because the box covers the text it reads, it is hidden from screen capture (Windows 10 version 2004 or newer). At start-up a small test window checks that this really works. If it does not, the app falls back to hiding the box for a moment at each scan (every 2.5 s) and flickers slightly.
- The solid box takes its colours from the area it covers and uses a font no larger than the original text.
- OCR and translation run in a background thread. Failures (bad key, service down, no text, capture error, invalid model output) are reported and the app retries after a short pause.

## Languages

OCR reads all Latin-script languages configured in `screen_translator.py` (`OCR_LANGUAGES`: Spanish, French, German, Portuguese, Italian, English). They share one OCR model, so this costs no extra speed. With "Detect language" the translation model identifies the language; choosing one language also narrows the characters the OCR may output. Everything is translated to English. Only Spanish was evaluated. Non-Latin scripts (Cyrillic, Chinese, Japanese, Korean, Arabic) need separate OCR models and are not supported.

Spanish punctuation: the OCR is given an explicit list of allowed characters so that ¿ and ¡ are never excluded, and (for Spanish or Detect) a small repair step fixes opening marks that are still read as `i`, `j`, `l`, `1`, `|`, `!` or `?` (`iDesea ahora?` becomes `¿Desea ahora?`), with exceptions for names like iPhone.

## Files

| File | Purpose |
|---|---|
| `app.py` | The application: overlay box, gear button, settings window, live scanning, side panel, menu |
| `screen_translator.py` | Engine: settings, screen capture, OCR, translation |
| `collect_testset.py` | Builds the evaluation test set from live screen captures |
| `evaluate.py` | Runs the test set: OCR error rate, translation score, format compliance, consistency, speed, failure diagnosis (uses the saved settings) |
| `tests/` | Automated checks (`python tests/test_engine.py`, `test_app.py`, `test_evaluation.py`) |
| `settings.json` | Created automatically when you apply settings (not committed) |

## Evaluation

```
python collect_testset.py       # capture and label about 30 regions
python evaluate.py              # results in results/ (summary.txt, failures.csv, plots)
```

Human ratings: copy `results/ratings_template.csv` to `ratings_<name>.csv`, fill in, then `python evaluate.py --summarize-only`.

## Data and privacy

The app needs no data files; EasyOCR downloads its model weights automatically (unless you point it at a folder). Screenshots are never saved by the app. Only the extracted text is sent to the chosen translation service, and only when the text under the box changes; with a local model server nothing leaves your computer. API keys are never stored. The test set (`testset/`) contains self-made screenshots with no personal or confidential content.

## Known limitations

- Not instant: a change on screen appears translated after about a second of stillness plus OCR and model time, typically a few seconds (OCR runs on the CPU unless a GPU is available).
- One box at a time; the text is translated as one block, so line-by-line layout is not preserved.
- The box covers the original text; the original is shown in the side panel (if enabled).
- Small, low-contrast or stylized text lowers OCR accuracy and the translation can inherit those errors (see the evaluation results).
- Small local models are slower on a CPU and may follow the required JSON format less reliably; the app retries once and then reports the problem.
- Needs internet unless a local model server is used. Translation is always into English.
- Machine translation: names, slang and mixed-language text may be wrong, so review before relying on it.

## Tests

The tests run the app logic against a stand-in for tkinter and stand-ins for the AI service, the OCR and the screen capture. They do not open real windows, so the visual behaviour (transparency, dragging, fonts, the gear button, hiding the box from capture) needs a manual check on a real screen.
