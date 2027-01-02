import email
import imaplib
import json
import os
import re
from datetime import datetime, timezone
from email.header import decode_header
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from pypdf import PdfReader

load_dotenv()

ONEDRIVE_DIR = Path(os.getenv("ONEDRIVE_MAGNETISMO_DIR", r"C:\Users\lilia\OneDrive\Documentos\Magnetismo"))
YAHOO_EMAIL = os.getenv("YAHOO_EMAIL", "").strip()
YAHOO_APP_PASSWORD = os.getenv("YAHOO_APP_PASSWORD", "").strip()

EMAIL_CACHE_DIR = Path("papers/yahoo_pdfs")
DATA_DIR = Path("data")
INGESTED_OUT_PATH = DATA_DIR / "ingested_local_texts.jsonl"
AUDIT_LOG_PATH = DATA_DIR / "audit_log.jsonl"

DOI_REGEX = re.compile(r"\b(10\.\d{4,9}/[-._;()/:A-Za-z0-9]+)\b")

import logging
from pathlib import Path

def configure_pypdf_audit_log(log_file: str = "logs/pypdf_audit.log") -> None:
    Path(log_file).parent.mkdir(parents=True, exist_ok=True)

    pypdf_logger = logging.getLogger("pypdf")
    pypdf_logger.setLevel(logging.WARNING)
    pypdf_logger.propagate = False  # Stops warnings from printing to your terminal

    if not pypdf_logger.handlers:
        handler = logging.FileHandler(log_file, encoding="utf-8")
        handler.setLevel(logging.WARNING)
        handler.setFormatter(
            logging.Formatter("%(asctime)s | %(levelname)s | %(message)s")
        )
        pypdf_logger.addHandler(handler)

configure_pypdf_audit_log()

def decode_mime_words(raw_value: str | None) -> str:
    if not raw_value:
        return ""
    parts = decode_header(raw_value)
    decoded = []
    for text, charset in parts:
        if isinstance(text, bytes):
            decoded.append(text.decode(charset or "utf-8", errors="replace"))
        else:
            decoded.append(text)
    return "".join(decoded)


import re

def sanitize_filename(name: str) -> str:
    # Remove carriage returns, newlines, and tabs
    name = re.sub(r"[\r\n\t]+", "", name)
    # Replace characters forbidden on Windows
    name = re.sub(r'[<>:"/\\|?*]', "_", name)
    return name.strip()

def extract_pdf_text_and_doi(pdf_path: Path) -> tuple[str, int, str | None, list[str]]:
    """Extracts embedded text across all PDF pages and searches for a canonical DOI."""
    uncertainties: list[str] = []
    try:
        reader = PdfReader(str(pdf_path))
        page_texts: list[str] = []
        for idx, page in enumerate(reader.pages):
            text = page.extract_text() or ""
            page_texts.append(text)

        full_text = "\n".join(page_texts).strip()
        num_pages = len(reader.pages)

        if len(full_text) < 200:
            uncertainties.append(
                "Very little embedded text extracted (<200 chars); PDF may be a scanned image requiring OCR."
            )

        doi_match = DOI_REGEX.search(full_text[:6000])
        doi = doi_match.group(1).rstrip(".,;)") if doi_match else None
        if not doi:
            uncertainties.append("No DOI automatically detected on first pages; verify metadata manually.")

        return full_text, num_pages, doi, uncertainties
    except Exception as exc:
        return "", 0, None, [f"PDF read error: {exc}"]


def append_audit_event(record: dict[str, Any]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with AUDIT_LOG_PATH.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def ingest_onedrive_folder() -> list[dict[str, Any]]:
    """Scans the locally synced OneDrive Magnetismo folder recursively for PDFs."""
    records: list[dict[str, Any]] = []
    if not ONEDRIVE_DIR.exists():
        print(f"[OneDrive] Folder not found: {ONEDRIVE_DIR}")
        append_audit_event(
            {
                "timestamp_utc": datetime.now(timezone.utc).isoformat(),
                "step": "ingest_onedrive",
                "source_origin": "onedrive_magnetismo",
                "source_identifier": str(ONEDRIVE_DIR),
                "decision": "needs_human_review",
                "exclusion_or_inclusion_reason": "Configured OneDrive Magnetismo folder path does not exist.",
                "uncertainties": ["Verify ONEDRIVE_MAGNETISMO_DIR in .env"],
                "confidence": "low",
            }
        )
        return records

    pdf_files = sorted(ONEDRIVE_DIR.rglob("*.pdf"))
    print(f"[OneDrive] Found {len(pdf_files)} PDF(s) in {ONEDRIVE_DIR}")

    for pdf_path in pdf_files:
        full_text, num_pages, doi, uncertainties = extract_pdf_text_and_doi(pdf_path)
        scope = "full_text_pdf" if len(full_text) >= 200 else "partial_text_tables_missing"

        doc_record = {
            "source_origin": "onedrive_magnetismo",
            "source_identifier": str(pdf_path),
            "doi": doi,
            "title": pdf_path.stem,
            "num_pages": num_pages,
            "inspection_scope": scope,
            "full_text": full_text,
            "uncertainties": uncertainties,
        }
        records.append(doc_record)

        append_audit_event(
            {
                "timestamp_utc": datetime.now(timezone.utc).isoformat(),
                "step": "ingest_onedrive",
                "source_origin": "onedrive_magnetismo",
                "source_identifier": str(pdf_path),
                "doi": doi,
                "title": pdf_path.stem,
                "inspection_scope": scope,
                "decision": "queued_for_screening",
                "exclusion_or_inclusion_reason": f"Ingested {num_pages} pages from local OneDrive Magnetismo folder.",
                "uncertainties": uncertainties,
                "confidence": "high" if not uncertainties else "medium",
            }
        )
    return records


def ingest_yahoo_self_emails() -> list[dict[str, Any]]:
    """Connects to Yahoo IMAP, finds self-sent emails, downloads PDF attachments, and extracts text."""
    records: list[dict[str, Any]] = []
    if not YAHOO_EMAIL or not YAHOO_APP_PASSWORD:
        print("[Yahoo] YAHOO_EMAIL or YAHOO_APP_PASSWORD missing in .env; skipping IMAP fetch.")
        return records

    EMAIL_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    imap_host = "imap" + ".mail.yahoo.com"
    mail = imaplib.IMAP4_SSL(imap_host, 993)

    try:
        mail.login(YAHOO_EMAIL, YAHOO_APP_PASSWORD)
        mail.select("INBOX")

        # Search emails sent from your Yahoo address to yourself
        status, data = mail.search(None, f'(FROM "{YAHOO_EMAIL}" TO "{YAHOO_EMAIL}")')
        if status != "OK" or not data or not data[0]:
            print("[Yahoo] No self-sent emails found in INBOX.")
            return records

        msg_ids = data[0].split()
        print(f"[Yahoo] Found {len(msg_ids)} self-sent email(s); scanning for PDF attachments...")

        for msg_id in msg_ids:
            res, msg_data = mail.fetch(msg_id, "(RFC822)")
            if res != "OK" or not msg_data:
                continue

            raw_bytes = msg_data[0][1]
            msg = email.message_from_bytes(raw_bytes)
            subject = decode_mime_words(msg.get("Subject")) or "(No Subject)"
            email_date = msg.get("Date", "")

            for part in msg.walk():
                if part.get_content_maintype() == "multipart":
                    continue
                filename = decode_mime_words(part.get_filename())
                content_type = part.get_content_type()

                if not filename and content_type == "application/pdf":
                    filename = f"yahoo_msg_{msg_id.decode()}.pdf"

                if filename and filename.lower().endswith(".pdf"):
                    safe_name = f"{msg_id.decode()}_{sanitize_filename(filename)}"
                    saved_pdf = EMAIL_CACHE_DIR / safe_name
                    payload = part.get_payload(decode=True)
                    if not payload:
                        continue

                    saved_pdf.write_bytes(payload)
                    full_text, num_pages, doi, uncertainties = extract_pdf_text_and_doi(saved_pdf)
                    scope = "full_text_pdf" if len(full_text) >= 200 else "partial_text_tables_missing"
                    source_id = f"Yahoo Email | Date: {email_date} | Subject: {subject} | File: {safe_name}"

                    doc_record = {
                        "source_origin": "yahoo_email",
                        "source_identifier": source_id,
                        "local_pdf_path": str(saved_pdf),
                        "doi": doi,
                        "title": Path(filename).stem,
                        "email_subject": subject,
                        "email_date": email_date,
                        "num_pages": num_pages,
                        "inspection_scope": scope,
                        "full_text": full_text,
                        "uncertainties": uncertainties,
                    }
                    records.append(doc_record)

                    append_audit_event(
                        {
                            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
                            "step": "ingest_yahoo",
                            "source_origin": "yahoo_email",
                            "source_identifier": source_id,
                            "doi": doi,
                            "title": Path(filename).stem,
                            "inspection_scope": scope,
                            "decision": "queued_for_screening",
                            "exclusion_or_inclusion_reason": f"Downloaded & extracted {num_pages} pages from Yahoo self-sent PDF.",
                            "uncertainties": uncertainties,
                            "confidence": "high" if not uncertainties else "medium",
                        }
                    )
    finally:
        try:
            mail.close()
        except Exception:
            pass
        mail.logout()

    return records


def main() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    all_records = []
    all_records.extend(ingest_onedrive_folder())
    all_records.extend(ingest_yahoo_self_emails())

    with INGESTED_OUT_PATH.open("w", encoding="utf-8") as f:
        for rec in all_records:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    print(f"\nDone! Total local/email PDFs ingested: {len(all_records)}")
    print(f"Saved extracted texts to: {INGESTED_OUT_PATH}")
    print(f"Appended audit log to:    {AUDIT_LOG_PATH}")


if __name__ == "__main__":
    main()
