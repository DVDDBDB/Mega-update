"""Supplier bill reading with a vision model (Gemini via the Emergent LLM key)."""
import json
import os
import re
import tempfile

from emergentintegrations.llm.chat import FileContentWithMimeType, LlmChat, UserMessage

MODEL = ("gemini", "gemini-3-flash-preview")

EXT = {
    "application/pdf": ".pdf", "image/jpeg": ".jpg", "image/jpg": ".jpg",
    "image/png": ".png", "image/webp": ".webp", "image/heic": ".heic",
}

PROMPT = """You are reading a supplier purchase bill / tax invoice for an Indian trading company.
Extract the data and reply with ONLY a JSON object, no prose and no markdown fences.

{
  "supplier_name": "",
  "supplier_gstin": "",
  "invoice_number": "",
  "invoice_date": "YYYY-MM-DD",
  "items": [
    {"name": "", "hsn": "", "qty": 0, "uom": "Nos", "rate": 0, "tax_rate": 0, "amount": 0}
  ],
  "freight": 0,
  "other_charges": 0,
  "discount": 0,
  "taxable_value": 0,
  "tax_amount": 0,
  "bill_total": 0,
  "currency": "INR"
}

Rules:
- "rate" is the per-unit price before tax. "amount" is qty x rate.
- "tax_rate" is the GST percentage for that line (CGST + SGST added together, or IGST).
- Put freight / transport / packing / courier / insurance lines into "freight" or
  "other_charges", never into "items".
- "bill_total" is the final payable grand total printed on the bill (after round off).
- Use 0 when a number is missing and "" when text is missing. Never invent products.
"""


def _parse(text: str) -> dict:
    t = (text or "").strip()
    t = re.sub(r"^```(?:json)?|```$", "", t, flags=re.MULTILINE).strip()
    start, end = t.find("{"), t.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("The model did not return readable invoice data.")
    return json.loads(t[start:end + 1])


async def _ask(raw: bytes, filename: str, content_type: str, prompt: str, persona: str) -> dict:
    key = os.environ.get("EMERGENT_LLM_KEY")
    if not key:
        raise RuntimeError("Document reading is not configured on this server.")
    suffix = EXT.get((content_type or "").lower()) or os.path.splitext(filename or "")[1] or ".png"
    path = None
    try:
        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as fh:
            fh.write(raw)
            path = fh.name
        chat = LlmChat(
            api_key=key, session_id=f"bill-{os.path.basename(path)}", system_message=persona,
        ).with_model(*MODEL)
        mime = content_type or ("application/pdf" if suffix == ".pdf" else "image/png")
        reply = await chat.send_message(UserMessage(
            text=prompt, file_contents=[FileContentWithMimeType(file_path=path, mime_type=mime)]))
        return _parse(reply if isinstance(reply, str) else str(reply))
    finally:
        if path and os.path.exists(path):
            os.unlink(path)


async def read_supplier_bill(raw: bytes, filename: str, content_type: str) -> dict:
    return await _ask(raw, filename, content_type, PROMPT,
                      "You are a precise accounts-payable data entry assistant.")


EXPENSE_PROMPT = """You are reading a travel or stay bill submitted by a sales engineer after a
customer demo or training visit (Indian company). Reply with ONLY a JSON object, no prose, no fences.

{
  "category": "Train tickets | Flight tickets | Bus / taxi | Accommodation | Food | Local travel | Material | Other",
  "vendor": "",
  "date": "YYYY-MM-DD",
  "reference": "ticket / PNR / bill number",
  "description": "short line such as Ahmedabad to Pune, 2 nights, 3 guests",
  "total": 0,
  "tax": 0,
  "currency": "INR"
}

Rules:
- "total" is the final amount actually paid, including taxes.
- "tax" is the GST amount if it is printed, otherwise 0.
- For a train or flight ticket put the journey in "description" and the PNR in "reference".
- For a hotel put the number of nights and guests in "description".
- Use 0 for missing numbers and "" for missing text. Never invent an amount.
"""


async def read_expense_bill(raw: bytes, filename: str, content_type: str) -> dict:
    """Reads a travel / stay bill for a demo expense claim."""
    return await _ask(raw, filename, content_type, EXPENSE_PROMPT,
                      "You are a precise expense-claim data entry assistant.")


def similar(a: str, b: str) -> float:
    from difflib import SequenceMatcher
    norm = lambda s: re.sub(r"[^a-z0-9 ]", " ", (s or "").lower()).split()
    ta, tb = norm(a), norm(b)
    if not ta or not tb:
        return 0.0
    overlap = len(set(ta) & set(tb)) / max(len(set(ta)), len(set(tb)))
    return max(SequenceMatcher(None, " ".join(ta), " ".join(tb)).ratio(), overlap)
