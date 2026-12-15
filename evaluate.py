"""
Milestone 3 evaluation harness for the screen translator.

Input : testset/manifest.csv + testset/images/ (made with collect_testset.py)
        columns: id, file, condition, reference_text, reference_translation, notes
Output: results/per_image.csv        one row per test image with every measurement
        results/summary.txt          tables you can paste into the one-page summary
        results/failures.csv         failing cases with an automatic first diagnosis
        results/*.png                plots
        results/ratings_template.csv sheet for human raters (see below)

What is measured
  OCR          character error rate (CER) against your typed transcript, by condition, for 4 preprocessing
               variants (baseline, 2x upscale, contrast boost, both); does the low-confidence flag
               catch the bad OCR (precision / recall)
  Translation  chrF against your reference translation (automatic), plus human ratings if available
  LLM format   % of replies that were valid JSON on the first try / at all
  Consistency  % of images whose translation is identical across repeated runs
  Speed        OCR, LLM and total seconds per image
  Diagnosis    each image is also translated from your CORRECT transcript ("oracle"). If the oracle
               translation is good but the pipeline one is bad, OCR caused the failure; if both are bad,
               the translation step or prompt did.

Usage
    python evaluate.py                       full run (OCR variants + LLM + repeats)
    python evaluate.py --skip-llm            OCR only: fast, for preprocessing experiments
    python evaluate.py --limit 5             smoke test on the first 5 images
    python evaluate.py --repeats 1           fewer LLM calls (skips the consistency measurement)
    python evaluate.py --fix-variant upscale2    also translate with that preprocessing, to test a proposed fix
    python evaluate.py --summarize-only --fail-cer 0.2   recompute tables/plots from results/per_image.csv

Human ratings: copy results/ratings_template.csv to results/ratings_<rater name>.csv, fill in the rater
name and 1-5 scores for meaning, completeness and readability, then run --summarize-only.
"""
import argparse
import glob
import itertools
import os
import statistics
import sys
import time

import cv2
import numpy as np
import pandas as pd

import screen_translator as st

USABLE_RATING = 4.0     # mean of meaning/completeness/readability >= this counts as a usable translation


# --------------------------------------------------------------------------- #
# Preprocessing variants (the OCR-side fixes we can test)
# --------------------------------------------------------------------------- #
def v_baseline(img):
    return img


def v_upscale2(img):
    return cv2.resize(img, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)


def v_clahe(img):
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
    return cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(gray)


def v_upscale2_clahe(img):
    return v_clahe(v_upscale2(img))


VARIANTS = {"baseline": v_baseline, "upscale2": v_upscale2, "clahe": v_clahe, "upscale2_clahe": v_upscale2_clahe}

NUMERIC = ["ref_chars", "chrf_pipeline", "chrf_oracle", "retries", "llm_s", "total_s", "consistent",
           "consistency_chrf", "fix_cer", "fix_chrf"] + \
          [f"{k}_{v}" for v in VARIANTS for k in ("cer", "conf", "low", "ocr_s")]
TEXT = ["id", "file", "condition", "reference_text", "reference_translation", "ocr_text", "pipeline_translation",
        "uncertain", "error", "oracle_translation", "fix_translation", "fix_variant"]


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def read_csv_any(path):
    """Reads a CSV written by this project or saved from Excel (UTF-8 with BOM, or Windows-1252)."""
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return pd.read_csv(path, encoding=enc, dtype=str, keep_default_na=False)
        except UnicodeDecodeError:
            continue
    raise ValueError(f"Could not read {path}; save it as CSV UTF-8.")


def read_image(path):
    return cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)    # works with non-ASCII paths


_chrf = None


def chrf(hyp, ref):
    """chrF score 0-100 (sacrebleu). NaN when either side is empty."""
    global _chrf
    if not hyp or not ref:
        return float("nan")
    if _chrf is None:
        from sacrebleu.metrics import CHRF
        _chrf = CHRF()
    return _chrf.sentence_score(hyp, [ref]).score


def ocr_variant(img, name):
    t = time.perf_counter()
    lines = st.run_ocr(VARIANTS[name](img))
    dt = time.perf_counter() - t
    segs = [s for line in lines for s in line]
    text = "\n".join(" ".join(s["text"] for s in line) for line in lines)
    low = [s["text"] for s in segs if s["conf"] < st.LOW_CONF]
    conf = statistics.mean(s["conf"] for s in segs) if segs else 0.0
    return text, low, conf, dt


def try_translate(client, text, low, src_name, tgt):
    """Returns (translation, uncertain_spans, retries, error, seconds). Never raises."""
    if not text.strip():
        return "", [], 0, "no text to translate", 0.0
    t = time.perf_counter()
    try:
        tr, retries = st.translate(client, text, low, src_name, tgt)
        result = (tr.translation, tr.uncertain_spans, retries, "", time.perf_counter() - t)
    except Exception as e:
        result = ("", [], 0, f"{type(e).__name__}: {e}", time.perf_counter() - t)
    time.sleep(st.PAUSE)      # stay inside the free plan's limits (not counted in the timing above)
    return result


# --------------------------------------------------------------------------- #
# Run the pipeline on one image
# --------------------------------------------------------------------------- #
def process_image(row, img, args, client, variants):
    ref, ref_tr = row["reference_text"], row["reference_translation"]
    src_name = st.LANG_NAMES.get(args.src, args.src)
    out = {"id": row["id"], "file": row["file"], "condition": row["condition"], "ref_chars": len(ref),
           "reference_text": ref, "reference_translation": ref_tr}

    texts = {}
    for name in variants:
        text, low, conf, dt = ocr_variant(img, name)
        texts[name] = (text, low)
        out[f"cer_{name}"] = st.cer(ref, text)
        out[f"conf_{name}"] = conf
        out[f"low_{name}"] = len(low)
        out[f"ocr_s_{name}"] = dt
    base_text, base_low = texts["baseline"]
    out["ocr_text"] = base_text
    msg = f"CER {out['cer_baseline']:.2f}"

    if not args.skip_llm:
        tr, spans, retries, err, llm_s = try_translate(client, base_text, base_low, src_name, args.tgt)
        out.update(pipeline_translation=tr, uncertain=" ; ".join(spans), retries=retries, error=err,
                   llm_s=llm_s, total_s=out["ocr_s_baseline"] + llm_s, chrf_pipeline=chrf(tr, ref_tr))
        msg += f" | chrF {out['chrf_pipeline']:.1f}" if tr and ref_tr else " | no translation score"
        if err:
            msg += f" | ERROR {err[:60]}"

        if ref_tr:       # oracle: translate the CORRECT text, to separate OCR errors from translation errors
            otr = try_translate(client, ref, [], src_name, args.tgt)[0]
            out.update(oracle_translation=otr, chrf_oracle=chrf(otr, ref_tr))

        if args.repeats > 1 and tr:      # consistency: same OCR text, translated again
            runs = [tr] + [try_translate(client, base_text, base_low, src_name, args.tgt)[0]
                           for _ in range(args.repeats - 1)]
            if all(runs):
                out["consistent"] = float(len({" ".join(r.split()) for r in runs}) == 1)
                out["consistency_chrf"] = statistics.mean(chrf(a, b) for a, b in itertools.combinations(runs, 2))

        if args.fix_variant in texts and args.fix_variant != "baseline":
            ftext, flow = texts[args.fix_variant]
            ftr = try_translate(client, ftext, flow, src_name, args.tgt)[0]
            out.update(fix_variant=args.fix_variant, fix_cer=out[f"cer_{args.fix_variant}"],
                       fix_translation=ftr, fix_chrf=chrf(ftr, ref_tr))
    return out


# --------------------------------------------------------------------------- #
# Summary, diagnosis, plots
# --------------------------------------------------------------------------- #
def f(x, nd=3):
    return "n/a" if pd.isna(x) else f"{x:.{nd}f}"


def pct(x):
    return "n/a" if pd.isna(x) else f"{100 * x:.0f}%"


def load_results(path):
    df = pd.read_csv(path, encoding="utf-8-sig", dtype={"id": str})
    for c in TEXT:
        df[c] = df[c].fillna("") if c in df else ""
    for c in NUMERIC:
        df[c] = pd.to_numeric(df[c], errors="coerce") if c in df else np.nan
    return df


def variants_present(df):
    return [v for v in VARIANTS if df[f"cer_{v}"].notna().any()]


def diagnose(r, variants, fail_cer, fail_chrf):
    """First-pass cause label. A starting point for manual inspection, not a verdict."""
    if r["error"]:
        return "LLM/format failure: " + r["error"][:80]
    p, o = r["chrf_pipeline"], r["chrf_oracle"]
    bad_ocr = r["cer_baseline"] > fail_cer
    bad_tr = (not pd.isna(p)) and p < fail_chrf
    if not bad_ocr and not bad_tr:
        return "ok"
    if bad_ocr:
        best = min(variants, key=lambda v: r[f"cer_{v}"])
        if best != "baseline" and r[f"cer_{best}"] <= fail_cer:
            hint = f"; preprocessing '{best}' fixes it (CER {r[f'cer_{best}']:.2f})"
        else:
            hint = "; no tested preprocessing fixes it"
        spread = ("propagated to the translation" if not pd.isna(o) and not pd.isna(p) and o - p >= 10
                  else "translation not clearly affected")
        return f"OCR errors ({spread}){hint}"
    if not pd.isna(o) and o >= fail_chrf:
        return "small OCR errors on key words, or LLM variance (translation of the correct text is fine)"
    return "translation/prompt (poor even from the correct text; also check the reference translation)"


def agg(d):
    ran = (d["error"] != "") | (d["pipeline_translation"] != "")
    ok = ran & (d["error"] == "")
    first = ok & (d["retries"] == 0)
    n_ran = int(ran.sum())
    return {"n": len(d), "CER_mean": d["cer_baseline"].mean(), "CER_median": d["cer_baseline"].median(),
            "conf_mean": d["conf_baseline"].mean(), "chrF_pipeline": d["chrf_pipeline"].mean(),
            "chrF_oracle": d["chrf_oracle"].mean(),
            "completed": ok.sum() / n_ran if n_ran else np.nan,
            "json_first_try": first.sum() / n_ran if n_ran else np.nan,
            "identical_runs": d["consistent"].mean(), "total_s": d["total_s"].mean()}


def load_ratings(outdir):
    files = [p for p in glob.glob(os.path.join(outdir, "ratings_*.csv"))
             if os.path.basename(p) != "ratings_template.csv"]
    if not files:
        return None
    r = pd.concat([read_csv_any(p) for p in files], ignore_index=True)
    for c in ("meaning", "completeness", "readability"):
        r[c] = pd.to_numeric(r[c], errors="coerce")
    r = r.dropna(subset=["meaning", "completeness", "readability"])
    return r if len(r) else None


def summarize(df, args):
    outdir = args.out
    variants = variants_present(df)
    lines = []
    add = lines.append

    df["cause"] = df.apply(lambda r: diagnose(r, variants, args.fail_cer, args.fail_chrf), axis=1)
    df["cause_short"] = df["cause"].str.split(r" \(|;|:", n=1, regex=True).str[0]

    add(f"TEST SET: {len(df)} images | conditions: " + ", ".join(f"{k} {v}" for k, v in df["condition"].value_counts().items()))
    add(f"Failure thresholds: CER > {args.fail_cer} (OCR), chrF < {args.fail_chrf} (translation)\n")

    # --- by condition ---
    rows = {c: agg(g) for c, g in df.groupby("condition")}
    rows["ALL"] = agg(df)
    tab = pd.DataFrame(rows).T
    add("RESULTS BY CONDITION (baseline pipeline)")
    add(tab.to_string(formatters={
        "n": lambda x: f"{int(x)}", "CER_mean": f, "CER_median": f, "conf_mean": f,
        "chrF_pipeline": lambda x: f(x, 1), "chrF_oracle": lambda x: f(x, 1),
        "completed": pct, "json_first_try": pct, "identical_runs": pct, "total_s": lambda x: f(x, 1)}))
    tab.to_csv(os.path.join(outdir, "summary_by_condition.csv"), encoding="utf-8-sig")

    # --- preprocessing variants ---
    cer_cols = [f"cer_{v}" for v in variants]
    vt = df.groupby("condition")[cer_cols].mean()
    vt.loc["ALL"] = df[cer_cols].mean()
    add("\nMEAN CER BY PREPROCESSING VARIANT (lower is better)")
    add(vt.rename(columns=lambda c: c[4:]).to_string(float_format=lambda x: f"{x:.3f}"))

    # --- low-confidence flag ---
    flagged, bad = df["low_baseline"] > 0, df["cer_baseline"] > args.fail_cer
    tp = int((flagged & bad).sum())
    add(f"\nLOW-CONFIDENCE FLAG (segment confidence < {st.LOW_CONF}) as a detector of bad OCR (CER > {args.fail_cer})")
    add(f"  flagged {int(flagged.sum())}, bad OCR {int(bad.sum())}, both {tp} | "
        f"precision {pct(tp / flagged.sum() if flagged.sum() else np.nan)}, recall {pct(tp / bad.sum() if bad.sum() else np.nan)}")

    # --- latency ---
    add("\nSPEED (seconds per image)")
    for col, label in (("ocr_s_baseline", "OCR"), ("llm_s", "LLM"), ("total_s", "total")):
        s = df[col].dropna()
        add(f"  {label:5s} mean {f(s.mean(), 2)} | median {f(s.median(), 2)} | max {f(s.max(), 2)}" if len(s) else f"  {label:5s} n/a")

    # --- end-to-end fix check ---
    if df["fix_chrf"].notna().any():
        m = df[df["fix_chrf"].notna() & df["chrf_pipeline"].notna()]
        fv = next((x for x in df["fix_variant"] if x), args.fix_variant)
        add(f"\nPROPOSED FIX '{fv}' (end to end, {len(m)} images): CER {f(m['cer_baseline'].mean())} -> "
            f"{f(m['fix_cer'].mean())}, chrF {f(m['chrf_pipeline'].mean(), 1)} -> {f(m['fix_chrf'].mean(), 1)}")

    # --- human ratings ---
    ratings = load_ratings(outdir)
    if ratings is None:
        add("\nHUMAN RATINGS: none yet (fill results/ratings_<name>.csv, then run --summarize-only)")
    else:
        per = ratings.groupby("id")[["meaning", "completeness", "readability"]].mean()
        per["mean"] = per.mean(axis=1)
        df["human_mean"] = df["id"].map(per["mean"])
        add(f"\nHUMAN RATINGS (1-5): {ratings['rater'].nunique()} rater(s), {len(per)} images rated")
        add(f"  meaning {f(per['meaning'].mean(), 2)} | completeness {f(per['completeness'].mean(), 2)} | "
            f"readability {f(per['readability'].mean(), 2)} | usable (mean >= {USABLE_RATING}): {pct((per['mean'] >= USABLE_RATING).mean())}")

    # --- failures ---
    fails = df[df["cause"] != "ok"].sort_values("cer_baseline", ascending=False)
    cols = ["id", "condition", "cer_baseline", "chrf_pipeline", "chrf_oracle", "cause", "reference_text", "ocr_text",
            "reference_translation", "pipeline_translation", "oracle_translation"]
    fails[cols].to_csv(os.path.join(outdir, "failures.csv"), index=False, encoding="utf-8-sig")
    add(f"\nFAILURES: {len(fails)} of {len(df)} images (full list in results/failures.csv)")
    if len(fails):
        add("  by cause: " + "; ".join(f"{k} x{v}" for k, v in fails["cause_short"].value_counts().items()))
    for _, r in fails.head(5).iterrows():
        add(f"\n  [{r['id']}] {r['condition']} | CER {f(r['cer_baseline'], 2)} | chrF {f(r['chrf_pipeline'], 1)} "
            f"(oracle {f(r['chrf_oracle'], 1)})\n    cause : {r['cause']}\n"
            f"    typed : {r['reference_text'][:90]!r}\n    OCR   : {r['ocr_text'][:90]!r}")

    text = "\n".join(lines)
    print("\n" + text)
    with open(os.path.join(outdir, "summary.txt"), "w", encoding="utf-8") as fh:
        fh.write(text + "\n")
    make_plots(df, variants, args)


def make_plots(df, variants, args):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    conds = sorted(df["condition"].unique())
    width = 0.8 / len(variants)
    fig, ax = plt.subplots(figsize=(7, 4))
    for i, v in enumerate(variants):
        ax.bar([x + i * width for x in range(len(conds))],
               [df.loc[df["condition"] == c, f"cer_{v}"].mean() for c in conds], width, label=v)
    ax.set_xticks([x + width * (len(variants) - 1) / 2 for x in range(len(conds))])
    ax.set_xticklabels(conds)
    ax.axhline(args.fail_cer, color="gray", linestyle="--", linewidth=1)
    ax.set_ylabel("mean character error rate (lower is better)")
    ax.set_title("OCR error by condition and preprocessing")
    ax.legend()
    fig.tight_layout()
    fig.savefig(os.path.join(args.out, "cer_by_condition.png"), dpi=150)
    plt.close(fig)

    fig, ax = plt.subplots(figsize=(6, 4))
    for c in conds:
        d = df[df["condition"] == c]
        ax.scatter(d["conf_baseline"], d["cer_baseline"], label=c)
    ax.axhline(args.fail_cer, color="gray", linestyle="--", linewidth=1)
    ax.set_xlabel("mean OCR confidence")
    ax.set_ylabel("character error rate")
    ax.set_title("Does OCR confidence predict errors?")
    ax.legend()
    fig.tight_layout()
    fig.savefig(os.path.join(args.out, "confidence_vs_cer.png"), dpi=150)
    plt.close(fig)
    print(f"\nPlots and tables saved in {args.out}/")


def write_ratings_template(df, outdir):
    t = pd.DataFrame({"id": df["id"], "file": df["file"], "source_text": df["reference_text"],
                      "machine_translation": df["pipeline_translation"],
                      "reference_translation": df["reference_translation"],
                      "rater": "", "meaning": "", "completeness": "", "readability": ""})
    t.to_csv(os.path.join(outdir, "ratings_template.csv"), index=False, encoding="utf-8-sig")


# --------------------------------------------------------------------------- #
def main():
    ap = argparse.ArgumentParser(description="Evaluate the screen translator on the saved test set")
    ap.add_argument("--manifest", default="testset/manifest.csv")
    ap.add_argument("--out", default="results")
    ap.add_argument("--src", default="es")
    ap.add_argument("--tgt", default="English")
    ap.add_argument("--repeats", type=int, default=3, help="translations per image for the consistency check")
    ap.add_argument("--variants", default=",".join(VARIANTS), help="comma list of preprocessing variants to test")
    ap.add_argument("--fix-variant", default="", help="also translate with this variant (tests a proposed fix)")
    ap.add_argument("--skip-llm", action="store_true", help="OCR only, no translation calls")
    ap.add_argument("--limit", type=int, default=0, help="only the first N images")
    ap.add_argument("--fail-cer", type=float, default=0.15, help="CER above this counts as an OCR failure")
    ap.add_argument("--fail-chrf", type=float, default=40.0, help="chrF below this counts as a poor translation")
    ap.add_argument("--summarize-only", action="store_true", help="recompute tables/plots from results/per_image.csv")
    args = ap.parse_args()

    os.makedirs(args.out, exist_ok=True)
    per_image = os.path.join(args.out, "per_image.csv")

    if args.summarize_only:
        if not os.path.exists(per_image):
            sys.exit(f"{per_image} not found: run the evaluation first.")
        summarize(load_results(per_image), args)
        return

    if not os.path.exists(args.manifest):
        sys.exit(f"{args.manifest} not found: build the test set with collect_testset.py first.")
    variants = ["baseline"] + [v for v in args.variants.split(",") if v in VARIANTS and v != "baseline"]
    if args.fix_variant and args.fix_variant not in variants:
        variants.append(args.fix_variant)

    man = read_csv_any(args.manifest)
    man = man[man["reference_text"].str.strip() != ""]
    if args.limit:
        man = man.head(args.limit)
    if man.empty:
        sys.exit("No rows with a reference_text: fill the reference columns in the manifest first.")
    base = os.path.dirname(args.manifest)

    client = None
    if not args.skip_llm:
        st.apply_settings(st.load_settings())
        try:
            client = st.make_client()
        except st.ServiceError as error:
            sys.exit(str(error))
        st.pick_model(client)
    print("Loading OCR model...")
    st.get_reader()

    results = []
    for i, (_, row) in enumerate(man.iterrows(), 1):
        img = read_image(os.path.join(base, row["file"]))
        if img is None:
            print(f"[{i}/{len(man)}] {row['id']}: cannot read {row['file']}, skipped")
            continue
        r = process_image({k: row[k].replace("\\n", "\n") for k in ("id", "file", "condition", "reference_text",
                                                                    "reference_translation")},
                          img, args, client, variants)
        results.append(r)
        print(f"[{i}/{len(man)}] {r['id']} ({r['condition']}): " + (f"CER {r['cer_baseline']:.2f}" if args.skip_llm else
              f"CER {r['cer_baseline']:.2f} | chrF {r['chrf_pipeline']:.1f} | {r['total_s']:.1f}s"
              + (f" | ERROR {r['error'][:50]}" if r["error"] else "")))
        pd.DataFrame(results).to_csv(per_image, index=False, encoding="utf-8-sig")    # partial save every image

    df = pd.DataFrame(results)
    df.to_csv(per_image, index=False, encoding="utf-8-sig")
    df = load_results(per_image)
    if not args.skip_llm:
        write_ratings_template(df, args.out)
    summarize(df, args)


if __name__ == "__main__":
    main()
