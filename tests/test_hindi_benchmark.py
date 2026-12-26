from pathlib import Path

from PIL import Image

from scripts.benchmark_public_hindi_handwriting import _edit_distance, _make_pdf


def test_hindi_benchmark_edit_distance_counts_unicode_characters():
    assert _edit_distance("राम", "राम") == 0
    assert _edit_distance("राम", "रम") == 1


def test_hindi_benchmark_pdf_keeps_one_sample_per_page(tmp_path):
    images = []
    for index in range(3):
        path = tmp_path / f"sample-{index}.png"
        Image.new("RGB", (32, 16), "white").save(path)
        images.append(path)

    pdf_path = tmp_path / "samples.pdf"
    _make_pdf(images, pdf_path)

    import pymupdf as fitz

    with fitz.open(pdf_path) as document:
        assert document.page_count == 3
