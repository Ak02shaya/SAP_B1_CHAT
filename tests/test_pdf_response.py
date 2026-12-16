import unittest
from types import SimpleNamespace
from unittest.mock import patch

import middleware


class PDFResponseTests(unittest.TestCase):
    def test_pdf_request_detection_is_case_insensitive_and_specific(self):
        self.assertTrue(middleware.is_pdf_request("Create a PDF report"))
        self.assertTrue(middleware.is_pdf_request("portable document format"))
        self.assertFalse(middleware.is_pdf_request("Create an Excel report"))

    def test_pdf_format_is_inherited_by_referential_followups_only(self):
        history = [
            {"role": "user", "content": "Create a PDF report for Brand A"},
            {"role": "assistant", "content": "The Brand A report is ready."},
            {"role": "user", "content": "CURRENT QUESTION: like above, report for another brand"},
        ]

        self.assertTrue(middleware.is_pdf_followup(history[-1]["content"], history))
        self.assertFalse(middleware.is_pdf_followup(
            "Create an Excel report for another brand",
            history,
        ))
        self.assertFalse(middleware.is_pdf_followup(
            "Create a report for another brand",
            [{"role": "user", "content": "Show Brand A sales"}],
        ))
        continued_history = history[:2] + [
            {"role": "user", "content": "like above, report for another brand"},
            {"role": "assistant", "content": "The next report is ready."},
            {"role": "user", "content": "and what about a different brand?"},
        ]
        self.assertTrue(middleware.is_pdf_followup(
            continued_history[-1]["content"],
            continued_history,
        ))

    @patch("middleware.llm_options", return_value={})
    @patch("middleware.client.messages.create")
    def test_pdf_formatter_returns_separate_chat_and_report_content(
        self, create_mock, _llm_options_mock
    ):
        create_mock.return_value = SimpleNamespace(
            content=[SimpleNamespace(
                type="tool_use",
                name="return_pdf_outputs",
                input={
                    "chat_reply": "Sure, I prepared a short sales summary.",
                    "pdf_content": "# Sales report\n\n| Category | Sales |\n| --- | ---: |\n| Mobile | 100 |",
                },
            )],
            usage=SimpleNamespace(input_tokens=25, output_tokens=80),
        )

        messages = [
            {"role": "user", "content": "Create a PDF sales report"},
            {
                "role": "assistant",
                "content": [
                    SimpleNamespace(
                        type="tool_use",
                        id="sql-1",
                        name="execute_hana_sql",
                        input={"sql_query": "SELECT 100 AS TOTAL"},
                    ),
                    SimpleNamespace(
                        type="tool_use",
                        id="orphaned-sql",
                        name="execute_hana_sql",
                        input={"sql_query": "SELECT 200 AS TOTAL"},
                    ),
                ],
            },
            {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "sql-1",
                        "content": '{"TOTAL": 100}',
                    }
                ],
            },
        ]
        chat_reply, pdf_content, input_tokens, output_tokens = middleware.generate_pdf_outputs(
            messages,
            [{"type": "text", "text": "system rules"}],
        )

        self.assertEqual(chat_reply, "Sure, I prepared a short sales summary.")
        self.assertIn("| Category | Sales |", pdf_content)
        self.assertEqual((input_tokens, output_tokens), (25, 80))
        self.assertEqual(
            create_mock.call_args.kwargs["tool_choice"],
            {"type": "auto"},
        )
        self.assertIn(
            "must return both fields by calling the return_pdf_outputs tool",
            create_mock.call_args.kwargs["system"][-1]["text"],
        )
        formatter_message = create_mock.call_args.kwargs["messages"][0]
        self.assertIn('{"TOTAL": 100}', formatter_message["content"])
        self.assertNotIn("orphaned-sql", formatter_message["content"])

    def test_pdf_formatter_rejects_missing_report_content(self):
        response = SimpleNamespace(
            content=[SimpleNamespace(
                type="tool_use",
                name="return_pdf_outputs",
                input={"chat_reply": "Sure, the report is ready.", "pdf_content": ""},
            )],
            usage=SimpleNamespace(input_tokens=5, output_tokens=5),
        )

        with self.assertRaises(RuntimeError):
            middleware.extract_pdf_outputs(response)

    def test_pdf_formatter_transcript_keeps_sql_results_without_tool_calls(self):
        messages = [
            {"role": "user", "content": "CURRENT QUESTION: Create a sales PDF"},
            {
                "role": "assistant",
                "content": [
                    SimpleNamespace(
                        type="tool_use",
                        id="sql-1",
                        name="execute_hana_sql",
                        input={"sql_query": "SELECT 100 AS TOTAL"},
                    ),
                    SimpleNamespace(
                        type="tool_use",
                        id="missing-result",
                        name="execute_hana_sql",
                        input={"sql_query": "SELECT 200 AS TOTAL"},
                    ),
                ],
            },
            {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "sql-1",
                        "content": '{"TOTAL": 100}',
                    }
                ],
            },
        ]

        formatter_messages = middleware.build_pdf_formatter_messages(messages)

        self.assertEqual(len(formatter_messages), 1)
        self.assertEqual(formatter_messages[0]["role"], "user")
        self.assertIn("CURRENT QUESTION: Create a sales PDF", formatter_messages[0]["content"])
        self.assertIn('{"TOTAL": 100}', formatter_messages[0]["content"])
        self.assertNotIn("tool_use", formatter_messages[0]["content"])
        self.assertNotIn("missing-result", formatter_messages[0]["content"])


if __name__ == "__main__":
    unittest.main()
