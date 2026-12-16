import unittest

from fastapi import HTTPException

import pdf_exporter


class PDFExporterTests(unittest.TestCase):
    def test_build_pdf_bytes_renders_report_markdown(self):
        content = (
            "# Quarterly Sales Report\n\n"
            "**Summary:** Revenue increased.\n\n"
            "| Region | Sales |\n"
            "| --- | ---: |\n"
            "| North | 1250 |\n"
        )

        pdf = pdf_exporter.build_pdf_bytes(content)
        result = pdf.getvalue()

        self.assertTrue(result.startswith(b"%PDF-"))
        self.assertTrue(result.rstrip().endswith(b"%%EOF"))

    def test_empty_content_is_rejected(self):
        with self.assertRaises(HTTPException) as raised:
            pdf_exporter.build_pdf_bytes("  ")

        self.assertEqual(raised.exception.status_code, 400)

    def test_pdf_endpoint_streams_a_sanitized_attachment(self):
        response = pdf_exporter.export_pdf(pdf_exporter.ExportPDFRequest(
            content="## Sales Summary\n\nRevenue increased.",
            filename='report\r\nX-Injected: yes.pdf',
        ))

        self.assertEqual(response.media_type, "application/pdf")
        self.assertIn(
            'attachment; filename="report_X-Injected_yes.pdf"',
            response.headers["content-disposition"],
        )


if __name__ == "__main__":
    unittest.main()
