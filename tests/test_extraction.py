from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch

from api.extraction import read_pdf_pages

SAMPLE = (
    Path(__file__).resolve().parents[1] / "data/documents/LGE-Electric-Rates-010126.pdf"
)


class PdfExtractionTests(TestCase):
    def test_pdf_limits_and_target_range_preserve_document_numbering(self):
        with self.assertRaisesRegex(ValueError, "1 pages"):
            read_pdf_pages(str(SAMPLE), max_pages=1)
        with self.assertRaisesRegex(ValueError, "outside"):
            read_pdf_pages(str(SAMPLE), page_range=(0, 1))
        with self.assertLogs("uvicorn.error.ratescan.pdf", level="DEBUG") as logs:
            pages = read_pdf_pages(str(SAMPLE), page_range=(5, 5), job_id="retry")
        self.assertIn("Basic Service Charge", pages[4])
        self.assertFalse(pages[3])
        self.assertFalse(pages[5])
        self.assertIn("job=retry parser=pypdf pages=5–5", logs.output[0])
        self.assertIn("readable_pages=1", logs.output[1])
        self.assertIn("counts={5:", logs.output[2])
        self.assertNotIn("Basic Service Charge", "\n".join(logs.output))

    def test_unreadable_page_does_not_shift_later_pages(self):
        reader = Mock(
            pages=[
                Mock(extract_text=Mock(side_effect=ValueError("damaged text stream"))),
                Mock(extract_text=Mock(return_value="Customer charge")),
            ]
        )
        with patch("api.extraction.PdfReader", return_value=reader):
            with self.assertLogs("api.extraction", level="WARNING"):
                pages = read_pdf_pages("fixture.pdf")
        self.assertEqual(pages, ["", "Customer charge"])
