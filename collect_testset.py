"""
Build the evaluation test set from your real screen (same MSS capture as the app).

    python collect_testset.py

Each round:
  1. put the Spanish text you want on screen (browser, game, app...)
  2. press Enter here, then bring that window to the front during the countdown
  3. drag a rectangle around the text
  4. the cropped image is saved to testset/images/ and you type
        - the condition: clear, small, crowded or low-contrast
        - the EXACT text shown on screen (reference transcript)
        - the correct English translation (reference translation)
     Press Enter to skip a field and fill it in testset/manifest.csv later (Excel works).

Type the reference text yourself; do not copy the OCR output, or the character error rate will
look better than it really is. Use \\n for a line break. Only capture non-confidential content:
the images are saved to disk for this test set.
"""
import argparse
import csv
import glob
import os
import re

import cv2

import screen_translator as st

CONDITIONS = {"c": "clear", "s": "small", "d": "crowded", "l": "low_contrast"}
FIELDS = ["id", "file", "condition", "reference_text", "reference_translation", "notes"]


def next_number(images_dir):
    nums = [int(m.group(1)) for f in glob.glob(os.path.join(images_dir, "case_*.png"))
            if (m := re.search(r"case_(\d+)\.png$", f))]
    return max(nums, default=0) + 1


def ask_condition():
    while True:
        key = input("  condition  [c]lear  [s]mall  crowde[d]  [l]ow-contrast : ").strip().lower()
        if key in CONDITIONS:
            return CONDITIONS[key]
        print("  please type c, s, d or l")


def main():
    ap = argparse.ArgumentParser(description="Collect test images from the live screen")
    ap.add_argument("--dir", default="testset", help="output folder (default testset)")
    ap.add_argument("--delay", type=float, default=4, help="seconds before the selector opens (default 4)")
    args = ap.parse_args()

    images_dir = os.path.join(args.dir, "images")
    manifest = os.path.join(args.dir, "manifest.csv")
    os.makedirs(images_dir, exist_ok=True)
    n = next_number(images_dir)
    print(__doc__)

    while True:
        if input(f"\nNext is case_{n:03d}. Press Enter to capture, or q + Enter to quit: ").strip().lower() == "q":
            break
        st.countdown(args.delay)
        region = st.select_region()
        if region is None:
            print("  no region selected, try again")
            continue

        img = st.capture(region)
        case_id = f"case_{n:03d}"
        rel = f"images/{case_id}.png"
        cv2.imencode(".png", img)[1].tofile(os.path.join(args.dir, rel))   # works with non-ASCII paths
        print(f"  saved {rel} ({img.shape[1]} x {img.shape[0]} px). Open it once to check the crop looks right.")

        condition = ask_condition()
        ref_text = input("  exact text on screen (\\n = line break, Enter to fill in later): ").replace("\\n", "\n")
        ref_tr = input("  correct English translation (Enter to fill in later): ").replace("\\n", "\n")

        is_new = not os.path.exists(manifest)
        with open(manifest, "a", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            if is_new:
                w.writerow(FIELDS)
            w.writerow([case_id, rel, condition, ref_text, ref_tr, ""])
        n += 1

    print(f"\nDone. {len(glob.glob(os.path.join(images_dir, 'case_*.png')))} images in {images_dir}.")
    print(f"Fill any blank reference fields in {manifest}, then run:  python evaluate.py")


if __name__ == "__main__":
    main()
