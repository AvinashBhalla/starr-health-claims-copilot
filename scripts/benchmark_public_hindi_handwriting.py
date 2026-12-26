from __future__ import annotations

import getpass
import os
import sys
import tempfile
import unicodedata
from io import BytesIO
from pathlib import Path
from typing import Any

import httpx
import pymupdf as fitz
from PIL import Image

# Direct execution sets sys.path[0] to scripts/, so add the project root before
# importing the application modules.
PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.ingestion import _sarvam_document_pages, _tesseract_image


BASE_URL = "https://ilocr.iiit.ac.in/dataset/media/unzippedImages/IIIT-INDIC-HW-WORDS-Hindi/sample/images/"
SAMPLES = [
    ("10_194_22.jpg", "एक-डेढ़"),
    ("10_210_19.jpg", "मंत्रीमंडल"),
    ("10_224_20.jpg", "मिसिर"),
    ("10_233_32.jpg", "तिरुपति"),
    ("10_253_3.jpg", "दिखाता"),
    ("10_262_15.jpg", "फेंका"),
    ("10_265_33.jpg", "परित्याग"),
    ("10_34_8.jpg", "बाल्यकाल"),
    ("10_39_11.jpg", "देखें"),
    ("10_3_19.jpg", "प्रभावपूण्र"),
    ("10_43_34.jpg", "प्रेरक"),
]


def _clean(value: str) -> str:
    return unicodedata.normalize("NFC", " ".join(value.split())).strip()


def _edit_distance(left: str, right: str) -> int:
    previous = list(range(len(right) + 1))
    for row, char_left in enumerate(left, 1):
        current = [row]
        for col, char_right in enumerate(right, 1):
            current.append(min(
                current[-1] + 1,
                previous[col] + 1,
                previous[col - 1] + (char_left != char_right),
            ))
        previous = current
    return previous[-1]


def _download_samples(directory: Path) -> list[Path]:
    files: list[Path] = []
    with httpx.Client(timeout=30, follow_redirects=True) as client:
        for filename, _truth in SAMPLES:
            response = client.get(BASE_URL + filename)
            response.raise_for_status()
            path = directory / filename
            path.write_bytes(response.content)
            files.append(path)
    return files


def _make_pdf(images: list[Path], path: Path) -> None:
    document = fitz.open()
    try:
        for image_path in images:
            with Image.open(image_path) as image:
                source = image.convert("RGB")
                # Upscaling isolated word crops gives the document parser a readable page-sized image.
                scale = min(6, max(2, 1200 // max(source.width, source.height, 1)))
                enlarged = source.resize((source.width * scale, source.height * scale), Image.Resampling.LANCZOS)
                buffer = BytesIO()
                enlarged.save(buffer, format="PNG")
                page = document.new_page(width=enlarged.width, height=enlarged.height)
                page.insert_image(page.rect, stream=buffer.getvalue())
        document.save(path)
    finally:
        document.close()


def main() -> None:
    api_key = os.getenv("SARVAM_API_KEY", "").strip()
    if not api_key:
        api_key = getpass.getpass("Sarvam API key (hidden; used for this run only): ").strip()
    if not api_key:
        raise SystemExit("No API key entered; nothing was sent.")
    old_key = os.getenv("SARVAM_API_KEY")
    os.environ["SARVAM_API_KEY"] = api_key

    try:
        estimated_cost = len(SAMPLES) * 0.50
        print(f"This benchmark sends {len(SAMPLES)} public sample pages; estimated usage is ₹{estimated_cost:.2f}.")
        print("Check that your Sarvam dashboard shows at least this much free credit; the script cannot inspect your balance.")
        if input("Type RUN to send these public samples, or anything else to cancel: ").strip() != "RUN":
            print("Cancelled. No documents were sent to Sarvam.")
            return

        with tempfile.TemporaryDirectory(prefix="starr-hindi-htr-") as temp:
            directory = Path(temp)
            image_files = _download_samples(directory)
            pdf_path = directory / "public-hindi-word-samples.pdf"
            _make_pdf(image_files, pdf_path)
            pages = _sarvam_document_pages(pdf_path, content_type="handwritten")

            prediction_by_page = {int(page["page"]): str(page.get("text", "")) for page in pages}
            rows: list[tuple[str, str, str]] = []
            for index, (_filename, truth) in enumerate(SAMPLES, 1):
                prediction = _clean(prediction_by_page.get(index, ""))
                rows.append((truth, prediction, _tesseract_baseline(image_files[index - 1])))

            total_edits = sum(_edit_distance(_clean(truth), prediction) for truth, prediction, _ in rows)
            total_chars = sum(len(_clean(truth)) for truth, _, _ in rows)
            sarvam_exact = sum(_clean(truth) == prediction for truth, prediction, _ in rows)
            local_exact = sum(_clean(truth) == _clean(local) for truth, _, local in rows)

            print("Public IIIT Hindi handwritten word crops (training-sample gallery, not a held-out test set)")
            print("Word error rate is exact-word misses; CER is edit distance / reference characters.")
            print(f"Sarvam exact words: {sarvam_exact}/{len(rows)}")
            print(f"Sarvam CER: {total_edits}/{total_chars} = {total_edits / max(1, total_chars):.3f}")
            print(f"Local OCR exact words: {local_exact}/{len(rows)}")
            print("\nTruth | Sarvam | Local OCR")
            for truth, prediction, local in rows:
                print(f"{truth} | {prediction or '[blank]'} | {_clean(local) or '[blank]'}")
            print("\nThis is a small word-crop benchmark, not an accuracy claim for full claim forms.")
    finally:
        if old_key is None:
            os.environ.pop("SARVAM_API_KEY", None)
        else:
            os.environ["SARVAM_API_KEY"] = old_key


def _tesseract_baseline(path: Path) -> str:
    with Image.open(path) as image:
        return _tesseract_image(image.convert("RGB"))


if __name__ == "__main__":
    main()
