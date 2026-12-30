import webbrowser
from mail_compose import format_email_payload

# Sample summary mimicking a real SAP B1 assistant reply
SAMPLE_SUMMARY = """
Sure, here are the branch-wise sales with invoices for today:

| Branch | Invoices | Total Sales |
| :--- | :---: | :---: |
| Chennai 1 - Anna Nagar | 18 | ₹4,85,200 |
| OMR Branch | 11 | ₹3,12,000 |
| Coimbatore | 9 | ₹2,40,500 |

Total across 3 branches: ₹10,37,700 (38 invoices).
Your Excel report is ready using the download button below.
"""

USER_INSTRUCTION = "Send this in a mail to akshayar@skuconsultancy.com"

if __name__ == "__main__":
    print("Calling Claude to format email...")
    result = format_email_payload(USER_INSTRUCTION, SAMPLE_SUMMARY)

    print("\n" + "=" * 60)
    print(f"TO:      {result['to']}")
    print(f"SUBJECT: {result['subject']}")
    print("-" * 60)
    print("BODY:")
    print(result["body"])
    print("-" * 60)
    print(f"TOKENS:  input={result['input_tokens']}, output={result['output_tokens']}")
    print("=" * 60)

    print("\nGMAIL COMPOSE URL:")
    print(result["urls"]["gmail"])

    print("\nOUTLOOK (WORK / M365) COMPOSE URL:")
    print(result["urls"]["outlook_work"])

    print("\nOUTLOOK (PERSONAL) COMPOSE URL:")
    print(result["urls"]["outlook_personal"])

    choice = input("\nOpen in browser? [g = Gmail / o = Outlook / n = Skip]: ").strip().lower()
    if choice == "g":
        webbrowser.open(result["urls"]["gmail"])
    elif choice == "o":
        webbrowser.open(result["urls"]["outlook_work"])