#!/usr/bin/env python3
"""
Agrimart Automated Product Document Replacement System (RIPL Code Based)

Features:
- Reads configurable Excel file (worksheet: 'RIPL Codes')
- Exact RIPL code matching against PostgreSQL `products` table (no fuzzy/name-only overwrites)
- Supports all 3 Google Drive link types:
  1. Individual Google Drive files (/file/d/<id>)
  2. Google Drive folders (/drive/folders/<id>) with intelligent candidate disambiguation
  3. Google Docs (/document/d/<id>) exported as PDF
- Validates every downloaded PDF (non-empty, %PDF magic bytes, not HTML/login page, pypdf readability, text cross-check)
- Idempotent via SHA-256 content hashing
- Safe backup of old files & DB references before apply
- Dry-run mode, Apply mode (with optional --ripl / --limit test batch), and Rollback mode
- Generates comprehensive Excel report: Agrimart_Document_Replacement_Report.xlsx
"""

import argparse
import concurrent.futures
import hashlib
import html as html_lib
import json
import os
import re
import shutil
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
import psycopg2
import psycopg2.extras
from pypdf import PdfReader

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_EXCEL_PATH = r"C:\Users\LENOVO\Downloads\Agrimart - Catalouge  Website Leflets.xlsx"
DEFAULT_SHEET_NAME = "RIPL Codes"
DEFAULT_REPORT_PATH = PROJECT_ROOT / "Agrimart_Document_Replacement_Report.xlsx"
BROCHURE_PUBLIC_DIR = PROJECT_ROOT / "public" / "uploads" / "product_brochure" / "1"
BROCHURE_URL_PREFIX = "/uploads/product_brochure/1/"
STAGING_CACHE_DIR = PROJECT_ROOT / "backups" / "document_replacement" / "staging_cache"
BACKUP_ROOT_DIR = PROJECT_ROOT / "backups" / "document_replacement"
SITE_BASE_URL = "https://agrimart-store.vercel.app"

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)


def load_env_file(env_path: Path) -> Dict[str, str]:
    env: Dict[str, str] = {}
    if not env_path.exists():
        return env
    for raw_line in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        env[k] = v
    return env


def get_db_connection():
    env_local = load_env_file(PROJECT_ROOT / ".env.local")
    env_base = load_env_file(PROJECT_ROOT / ".env")
    merged = {**env_base, **env_local, **os.environ}

    db_url = merged.get("DATABASE_URL") or merged.get("POSTGRES_URL")
    if db_url:
        return psycopg2.connect(db_url, sslmode="require")

    return psycopg2.connect(
        host=merged.get("DB_HOST", "168.119.64.101"),
        port=int(merged.get("DB_PORT", "5432")),
        dbname=merged.get("DB_NAME", "agri19044_agrimart"),
        user=merged.get("DB_USER", "agri19044_agrimart"),
        password=merged.get("DB_PASSWORD", ""),
        connect_timeout=15,
    )


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> Optional[str]:
    if not path.exists() or not path.is_file():
        return None
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def sanitize_filename(name: str) -> str:
    base = re.sub(r"[^a-zA-Z0-9._-]+", "-", name.strip()).strip("-._")
    return base[:100] if base else "document"


def classify_drive_url(url: str) -> Tuple[str, Optional[str]]:
    u = (url or "").strip()
    if not u:
        return "empty", None
    m = re.search(r"docs\.google\.com/document/d/([a-zA-Z0-9_-]+)", u)
    if m:
        return "gdoc", m.group(1)
    m = re.search(r"drive\.google\.com/drive/(?:u/\d+/)?folders/([a-zA-Z0-9_-]+)", u)
    if m:
        return "folder", m.group(1)
    m = re.search(r"drive\.google\.com/file/d/([a-zA-Z0-9_-]+)", u)
    if m:
        return "file", m.group(1)
    m = re.search(r"[?&]id=([a-zA-Z0-9_-]+)", u)
    if m:
        return "file", m.group(1)
    return "unknown", None


def parse_content_disposition_filename(cd: str) -> Optional[str]:
    if not cd:
        return None
    m = re.search(r"filename\*\s*=\s*UTF-8''([^;]+)", cd, re.I)
    if m:
        return urllib.parse.unquote(m.group(1)).strip().strip('"')
    m = re.search(r'filename\s*=\s*"([^"]+)"', cd, re.I)
    if m:
        return m.group(1).strip()
    m = re.search(r"filename\s*=\s*([^;]+)", cd, re.I)
    if m:
        return m.group(1).strip().strip('"')
    return None


def http_fetch_with_retry(url: str, timeout: int = 30, retries: int = 3) -> Tuple[int, Dict[str, str], bytes, str]:
    last_err: Optional[Exception] = None
    for attempt in range(1, retries + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                status = getattr(resp, "status", 200)
                headers = {k.lower(): v for k, v in resp.headers.items()}
                data = resp.read()
                final_url = resp.geturl()
                return status, headers, data, final_url
        except urllib.error.HTTPError as e:
            if e.code in (401, 403, 404):
                return e.code, {}, b"", url
            last_err = e
        except Exception as e:
            last_err = e
        if attempt < retries:
            time.sleep(1.5 * attempt)
    raise RuntimeError(f"Network fetch failed after {retries} retries: {last_err}")


def is_html_or_login(data: bytes, content_type: str, final_url: str) -> bool:
    if "accounts.google.com" in (final_url or "").lower():
        return True
    ct = (content_type or "").lower()
    if "text/html" in ct:
        return True
    head = data[:512].lstrip().lower()
    if head.startswith(b"<!doctype html") or head.startswith(b"<html"):
        return True
    return False


def download_drive_file(file_id: str) -> Tuple[bool, Optional[bytes], Optional[str], str]:
    """Download an individual Google Drive file with large-file virus-scan confirmation fallback."""
    urls = [
        f"https://drive.usercontent.google.com/download?id={file_id}&export=download&confirm=t",
        f"https://drive.google.com/uc?export=download&id={file_id}",
    ]
    for url in urls:
        try:
            status, headers, data, final_url = http_fetch_with_retry(url, timeout=45, retries=3)
        except Exception as e:
            return False, None, None, str(e)

        if status in (401, 403):
            return False, None, None, f"Google Drive Access Denied (HTTP {status})"
        if status == 404:
            return False, None, None, "Document Not Found (HTTP 404)"

        ct = headers.get("content-type", "")
        cd = headers.get("content-disposition", "")
        fname = parse_content_disposition_filename(cd)

        if not is_html_or_login(data, ct, final_url) and len(data) > 0:
            return True, data, fname or f"{file_id}.pdf", "OK"

        # Check if Drive returned an access-denied or login HTML page
        snippet = data[:4000].decode("utf-8", errors="ignore").lower()
        if "accounts.google.com" in final_url.lower() or "sign in" in snippet or "request access" in snippet:
            return False, None, None, "Google Drive Access Denied (Sign-in / permission required)"

    return False, None, None, "Downloaded HTML page instead of document"


def download_gdoc_as_pdf(doc_id: str) -> Tuple[bool, Optional[bytes], Optional[str], str]:
    url = f"https://docs.google.com/document/d/{doc_id}/export?format=pdf"
    try:
        status, headers, data, final_url = http_fetch_with_retry(url, timeout=45, retries=3)
    except Exception as e:
        return False, None, None, str(e)

    if status in (401, 403):
        return False, None, None, f"Google Drive Access Denied (HTTP {status})"
    if status == 404:
        return False, None, None, "Document Not Found (HTTP 404)"

    ct = headers.get("content-type", "")
    cd = headers.get("content-disposition", "")
    fname = parse_content_disposition_filename(cd) or f"{doc_id}.pdf"
    if not fname.lower().endswith(".pdf"):
        fname += ".pdf"

    if is_html_or_login(data, ct, final_url):
        return False, None, None, "Google Drive Access Denied (HTML/Login returned for Google Doc)"

    return True, data, fname, "OK"


def list_drive_folder(folder_id: str, depth: int = 0) -> Tuple[bool, List[Dict[str, str]], str]:
    """List files inside a public Google Drive folder via embeddedfolderview (with optional 1-level manual subfolder check)."""
    url = f"https://drive.google.com/embeddedfolderview?id={folder_id}#list"
    try:
        status, headers, data, final_url = http_fetch_with_retry(url, timeout=30, retries=3)
    except Exception as e:
        return False, [], str(e)

    if status in (401, 403):
        return False, [], f"Google Drive Access Denied (HTTP {status})"
    if status == 404:
        return False, [], "Folder Not Found (HTTP 404)"

    body = data.decode("utf-8", errors="ignore")
    if "accounts.google.com" in final_url.lower() or "you need access" in body.lower() or "request access" in body.lower():
        return False, [], "Google Drive Access Denied (Folder requires permission)"

    entries: List[Dict[str, str]] = []
    pattern = re.compile(
        r'href="(https://(?:drive|docs)\.google\.com/[^"]+)"[^>]*>.*?flip-entry-title">([^<]+)<',
        re.S,
    )
    seen_ids = set()
    for href, raw_title in pattern.findall(body):
        title = html_lib.unescape(raw_title).strip()
        kind, item_id = classify_drive_url(href)
        if not item_id or item_id in seen_ids:
            continue
        seen_ids.add(item_id)
        entries.append({"kind": kind, "id": item_id, "title": title, "href": href})

    return True, entries, "OK"


def score_folder_candidate(entry: Dict[str, str], ripl_code: str, model_name: str) -> Tuple[int, str]:
    """
    Score a folder entry for how strongly it represents the product's User Manual / Document.
    Negative score means non-document (e.g. image/video).
    """
    title = entry["title"]
    tl = title.lower()
    ext = Path(tl).suffix

    # Exclude obvious image/video/archive files
    if ext in {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".svg", ".mp4", ".mov", ".avi", ".zip", ".rar"}:
        return -100, "Non-document media file"

    score = 0
    reasons: List[str] = []

    if ext == ".pdf" or entry["kind"] == "gdoc":
        score += 20
        reasons.append("PDF/Doc")
    elif ext == "":
        # Google Drive sometimes hides extension in embeddedfolderview title
        score += 5

    # Strong positive keywords for User Manual
    if "user manual" in tl or "usermanual" in tl or "owner manual" in tl or "operation manual" in tl:
        score += 60
        reasons.append("User Manual keyword")
    elif "manual" in tl:
        score += 45
        reasons.append("Manual keyword")

    # Engine-only manual is secondary to main machine manual
    if "engine" in tl and "engine" not in model_name.lower():
        score -= 20
        reasons.append("Engine-specific manual")

    # Parts list / leaflet / catalogue are lower priority than explicit User Manual
    if "parts list" in tl or "part list" in tl or "ipl" in tl:
        if "manual" in tl:
            score += 10
            reasons.append("Manual + Parts List")
        else:
            score += 15
            reasons.append("Parts List")
    if "leaflet" in tl or "brochure" in tl or "catalouge" in tl or "catalogue" in tl or "catalog" in tl:
        score += 10
        reasons.append("Leaflet/Catalogue")

    # Bonus for RIPL code or model token in filename
    if ripl_code and ripl_code.lower() in tl:
        score += 25
        reasons.append("RIPL in filename")

    model_tokens = [t for t in re.split(r"[^a-zA-Z0-9]+", model_name.lower()) if len(t) >= 3]
    if any(tok in tl for tok in model_tokens[:3]):
        score += 10
        reasons.append("Model token in filename")

    return score, ", ".join(reasons)


def select_folder_document(
    folder_id: str, ripl_code: str, model_name: str
) -> Tuple[str, Optional[Dict[str, str]], List[str], str]:
    """
    Returns (status, selected_entry, candidate_names, note).
    status in: 'SELECTED', 'ACCESS_DENIED', 'NO_DOCUMENT', 'MULTIPLE_AMBIGUOUS'
    """
    ok, entries, err = list_drive_folder(folder_id)
    if not ok:
        return "ACCESS_DENIED", None, [], err

    if not entries:
        return "NO_DOCUMENT", None, [], "Folder is empty"

    # Expand 1-level subfolders if any subfolder is named like manual/catalogue/document
    flat_files: List[Dict[str, str]] = []
    for e in entries:
        if e["kind"] == "folder":
            sub_ok, sub_entries, _ = list_drive_folder(e["id"], depth=1)
            if sub_ok and sub_entries:
                for se in sub_entries:
                    if se["kind"] in ("file", "gdoc"):
                        se_copy = dict(se)
                        se_copy["title"] = f"{e['title']}/{se['title']}"
                        flat_files.append(se_copy)
            else:
                flat_files.append(e)
        else:
            flat_files.append(e)

    all_names = [e["title"] for e in flat_files]
    scored: List[Tuple[int, Dict[str, str], str]] = []
    for e in flat_files:
        if e["kind"] == "folder":
            continue
        sc, reason = score_folder_candidate(e, ripl_code, model_name)
        if sc > 0:
            scored.append((sc, e, reason))

    if not scored:
        return "NO_DOCUMENT", None, all_names, f"No PDF/manual document found in folder. Candidates: {'; '.join(all_names)}"

    scored.sort(key=lambda x: x[0], reverse=True)
    top_score, top_entry, top_reason = scored[0]

    # If only 1 valid document candidate exists -> confident selection
    if len(scored) == 1:
        return "SELECTED", top_entry, all_names, f"Single document candidate ({top_reason})"

    # If top candidate clearly outscores #2 (e.g. explicit 'USER MANUAL' vs 'Catalogue' or 'Engine Manual')
    second_score = scored[1][0]
    if top_score >= 50 and (top_score - second_score) >= 15:
        return (
            "SELECTED",
            top_entry,
            all_names,
            f"Clear best match: '{top_entry['title']}' ({top_reason}) over {len(scored)-1} other file(s)",
        )

    # Otherwise ambiguous -> skip for manual review
    return (
        "MULTIPLE_AMBIGUOUS",
        None,
        all_names,
        f"Multiple ambiguous documents found ({len(scored)}): {'; '.join(e['title'] for _, e, _ in scored)}",
    )


def validate_pdf_bytes(
    data: bytes, ripl_code: str, model_name: str, source_filename: str
) -> Tuple[bool, str, str]:
    """
    Validate downloaded bytes are a genuine, readable PDF.
    Returns (is_valid, validation_status, details)
    """
    if not data or len(data) < 512:
        return False, "Invalid Document", f"File is empty or too small ({len(data)} bytes)"

    # Check PDF magic bytes
    if not data[:16].lstrip().startswith(b"%PDF-"):
        if data[:3] == b"\xff\xd8\xff":
            kind_desc = "JPEG image file"
        elif data[:8] == b"\x89PNG\r\n\x1a\n":
            kind_desc = "PNG image file"
        elif data[:4] == b"PK\x03\x04":
            kind_desc = "ZIP/Office (DOCX/XLSX) archive"
        else:
            raw_head = data[:60].decode("ascii", errors="ignore")
            kind_desc = re.sub(r"[^ -~]", "", raw_head)[:40] or "binary non-PDF file"
        return False, "Invalid Document", f"Not a valid PDF (detected: {kind_desc}; filename: {source_filename})"

    # Try opening with pypdf
    try:
        from io import BytesIO
        reader = PdfReader(BytesIO(data))
        num_pages = len(reader.pages)
        if num_pages < 1:
            return False, "Invalid Document", "PDF has 0 pages"

        # Extract text from up to first 3 pages for product cross-check
        extracted_chunks: List[str] = []
        for idx in range(min(num_pages, 3)):
            try:
                txt = reader.pages[idx].extract_text() or ""
                if txt:
                    extracted_chunks.append(txt)
            except Exception:
                pass
        full_text = " ".join(extracted_chunks)
        text_lower = full_text.lower()

        # Check RIPL or model tokens in extracted text or filename
        ripl_hit = bool(ripl_code and ripl_code.lower() in text_lower)
        model_tokens = [
            t for t in re.split(r"[^a-zA-Z0-9]+", model_name.lower())
            if len(t) >= 3 and t not in {"with", "and", "pro", "neo", "max", "new", "for", "the", "engine", "series"}
        ]
        matched_tokens = [t for t in model_tokens if t in text_lower]

        if ripl_hit:
            return True, "Verified (RIPL + PDF)", f"Valid {num_pages}-page PDF; RIPL code confirmed in text"
        if matched_tokens:
            return (
                True,
                "Verified (Model + PDF)",
                f"Valid {num_pages}-page PDF; model token(s) matched: {', '.join(matched_tokens[:4])}",
            )
        if len(full_text.strip()) < 30:
            # Scanned / image-based PDF (very common for printed manuals)
            return True, "Valid PDF (Scanned/Image)", f"Valid {num_pages}-page PDF (image/scanned pages; no extractable text)"
        return (
            True,
            "Valid PDF (Text Check Warning)",
            f"Valid {num_pages}-page PDF; model/RIPL text not found in first 3 pages (filename: {source_filename})",
        )
    except Exception as e:
        return False, "Invalid Document", f"Corrupted or unreadable PDF: {e}"


def find_target_brochure_slot(brochures: List[Dict[str, Any]]) -> Tuple[Optional[int], Optional[Dict[str, Any]]]:
    """Find the existing User Manual slot if present; otherwise return (None, None)."""
    for idx, b in enumerate(brochures or []):
        name = (b.get("name") or "").lower()
        if "user manual" in name or "manual" in name or "owner" in name:
            return idx, b
    return None, None


def compute_target_filename(
    product: Dict[str, Any],
    existing_slot: Optional[Dict[str, Any]],
) -> Tuple[str, str]:
    """
    Determine target filename under public/uploads/product_brochure/1/ and its public URL.
    Preserves existing public URL if updating an existing local User Manual PDF!
    """
    if existing_slot:
        old_url = (existing_slot.get("url") or "").strip()
        if old_url.startswith(BROCHURE_URL_PREFIX) and old_url.lower().endswith(".pdf"):
            existing_name = old_url[len(BROCHURE_URL_PREFIX):]
            if existing_name and "/" not in existing_name:
                return existing_name, old_url

    slug_part = sanitize_filename(product.get("slug") or product.get("ripl_code") or product.get("id") or "product")
    ripl_part = sanitize_filename((product.get("ripl_code") or "").lower())
    fname = f"{slug_part}-{ripl_part}-user-manual.pdf" if ripl_part and ripl_part not in slug_part.lower() else f"{slug_part}-user-manual.pdf"
    return fname, f"{BROCHURE_URL_PREFIX}{fname}"


def read_excel_rows(excel_path: Path, sheet_name: str) -> List[Dict[str, Any]]:
    wb = openpyxl.load_workbook(excel_path, data_only=True)
    if sheet_name not in wb.sheetnames:
        raise ValueError(f"Worksheet '{sheet_name}' not found. Available: {wb.sheetnames}")
    ws = wb[sheet_name]

    rows: List[Dict[str, Any]] = []
    for row_idx in range(2, ws.max_row + 1):
        category = str(ws.cell(row=row_idx, column=1).value or "").strip()
        model_name = str(ws.cell(row=row_idx, column=2).value or "").strip()
        ripl_code = str(ws.cell(row=row_idx, column=3).value or "").strip()
        link = str(ws.cell(row=row_idx, column=4).value or "").strip()
        remarks = str(ws.cell(row=row_idx, column=5).value or "").strip()

        if not any([category, model_name, ripl_code, link]):
            continue

        rows.append(
            {
                "serial": len(rows) + 1,
                "excel_row": row_idx,
                "category": category,
                "model_name": model_name,
                "ripl_code": ripl_code,
                "link": link,
                "remarks": remarks,
            }
        )
    return rows


def load_all_db_products(conn) -> Tuple[List[Dict[str, Any]], Dict[str, List[Dict[str, Any]]]]:
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute("SELECT id, name, slug, ripl_code, brand, category, subcategory, brochures FROM products")
        all_products = [dict(r) for r in cur.fetchall()]

    by_ripl: Dict[str, List[Dict[str, Any]]] = {}
    for p in all_products:
        key = (p.get("ripl_code") or "").strip().upper()
        if key:
            by_ripl.setdefault(key, []).append(p)
    return all_products, by_ripl


def process_single_row(
    row: Dict[str, Any],
    by_ripl: Dict[str, List[Dict[str, Any]]],
    use_cache: bool = True,
) -> Dict[str, Any]:
    """Match, inspect/download, and validate a single Excel record (no DB or public/ writes)."""
    ripl = row["ripl_code"]
    ripl_key = ripl.strip().upper()
    link = row["link"]
    link_type, drive_id = classify_drive_url(link)

    result: Dict[str, Any] = {
        "serial": row["serial"],
        "excel_row": row["excel_row"],
        "ripl_code": ripl,
        "model_name": row["model_name"],
        "category": row["category"],
        "link": link,
        "link_type": link_type,
        "drive_id": drive_id or "",
        "product_id": "",
        "product_slug": "",
        "product_name": "",
        "website_url": "",
        "source_doc_name": "",
        "old_doc_path": "",
        "new_doc_path": "",
        "target_filename": "",
        "slot_index": None,
        "existing_brochures": [],
        "matching_status": "",
        "download_status": "Skipped",
        "validation_status": "Skipped",
        "replacement_status": "",
        "verification_status": "Pending",
        "error_reason": "",
        "staged_file_path": "",
        "staged_sha256": "",
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
    }

    # 1. Exact RIPL code match
    matches = by_ripl.get(ripl_key, [])
    if len(matches) == 0:
        result["matching_status"] = "Product Not Found"
        result["replacement_status"] = "Product Not Found"
        result["error_reason"] = f"No product in website database with exact RIPL code '{ripl}'"
        return result

    if len(matches) > 1:
        ids = ", ".join(m["id"] for m in matches)
        result["matching_status"] = "Duplicate Product Match"
        result["replacement_status"] = "Duplicate Product Match"
        result["error_reason"] = f"Multiple website products share RIPL code '{ripl}': {ids}"
        return result

    product = matches[0]
    result["product_id"] = product["id"]
    result["product_slug"] = product["slug"]
    result["product_name"] = product["name"]
    result["website_url"] = f"{SITE_BASE_URL}/products/{product['slug']}"
    result["matching_status"] = "Matched"

    brochures = product.get("brochures") or []
    if isinstance(brochures, str):
        try:
            brochures = json.loads(brochures)
        except Exception:
            brochures = []
    result["existing_brochures"] = brochures

    slot_idx, existing_slot = find_target_brochure_slot(brochures)
    result["slot_index"] = slot_idx
    if existing_slot:
        result["old_doc_path"] = existing_slot.get("url") or ""
    elif brochures:
        result["old_doc_path"] = f"(No User Manual slot; existing: {', '.join(b.get('name', 'Doc') for b in brochures)})"
    else:
        result["old_doc_path"] = "(None)"

    target_filename, new_doc_url = compute_target_filename(product, existing_slot)
    result["target_filename"] = target_filename
    result["new_doc_path"] = new_doc_url

    # 2. Access & download from Google Drive
    if link_type in ("empty", "unknown") or not drive_id:
        result["download_status"] = "Invalid Link"
        result["replacement_status"] = "Manual Review Required"
        result["error_reason"] = f"Unsupported or empty link: {link}"
        return result

    # Determine actual downloadable target (resolve folder first if folder)
    download_kind = link_type
    download_id = drive_id
    folder_note = ""

    if link_type == "folder":
        f_status, selected, candidates, f_note = select_folder_document(drive_id, ripl, row["model_name"])
        folder_note = f_note
        if f_status == "ACCESS_DENIED":
            result["download_status"] = "Google Drive Access Denied"
            result["replacement_status"] = "Google Drive Access Denied"
            result["error_reason"] = f_note
            return result
        if f_status == "NO_DOCUMENT":
            result["download_status"] = "Document Not Found"
            result["replacement_status"] = "Document Not Found"
            result["error_reason"] = f_note
            return result
        if f_status == "MULTIPLE_AMBIGUOUS":
            result["download_status"] = "Multiple Documents Found"
            result["replacement_status"] = "Multiple Documents Found"
            result["error_reason"] = f_note
            return result
        assert selected is not None
        download_kind = selected["kind"]
        download_id = selected["id"]
        result["source_doc_name"] = selected["title"]

    # Check staging cache to avoid redundant downloads across dry-run -> apply
    STAGING_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache_pdf = STAGING_CACHE_DIR / f"{sanitize_filename(ripl)}_{download_id}.pdf"
    cache_meta = STAGING_CACHE_DIR / f"{sanitize_filename(ripl)}_{download_id}.json"

    data: Optional[bytes] = None
    source_name = result["source_doc_name"]

    if use_cache and cache_pdf.exists() and cache_meta.exists():
        try:
            meta = json.loads(cache_meta.read_text(encoding="utf-8"))
            data = cache_pdf.read_bytes()
            source_name = meta.get("source_doc_name") or source_name or cache_pdf.name
            result["download_status"] = "Downloaded (Cached)"
        except Exception:
            data = None

    if data is None:
        if download_kind == "gdoc":
            ok, data, fname, err = download_gdoc_as_pdf(download_id)
        else:
            ok, data, fname, err = download_drive_file(download_id)

        if not ok or data is None:
            if "Access Denied" in err:
                result["download_status"] = "Google Drive Access Denied"
                result["replacement_status"] = "Google Drive Access Denied"
            elif "Not Found" in err:
                result["download_status"] = "Document Not Found"
                result["replacement_status"] = "Document Not Found"
            else:
                result["download_status"] = "Download Failed"
                result["replacement_status"] = "Manual Review Required"
            result["error_reason"] = err
            return result

        source_name = source_name or fname or f"{download_id}.pdf"
        result["download_status"] = "Downloaded"

        # Save to staging cache
        cache_pdf.write_bytes(data)
        cache_meta.write_text(
            json.dumps({"source_doc_name": source_name, "drive_id": download_id, "kind": download_kind}, indent=2),
            encoding="utf-8",
        )

    result["source_doc_name"] = source_name
    result["staged_file_path"] = str(cache_pdf)
    file_hash = sha256_bytes(data)
    result["staged_sha256"] = file_hash

    # 3. Validate PDF
    is_valid, val_status, val_details = validate_pdf_bytes(data, ripl, row["model_name"], source_name)
    result["validation_status"] = val_status
    if not is_valid:
        result["replacement_status"] = "Invalid Document"
        result["error_reason"] = val_details
        return result

    # 4. Idempotency check against existing local PDF file
    target_disk_path = BROCHURE_PUBLIC_DIR / target_filename
    existing_hash = sha256_file(target_disk_path)
    if existing_slot and existing_hash and existing_hash == file_hash:
        result["replacement_status"] = "Already Up to Date"
        result["verification_status"] = "Verified (SHA-256 Match)"
        result["error_reason"] = folder_note
        return result

    result["replacement_status"] = "Ready to Replace" if existing_slot else "Ready to Add User Manual"
    if folder_note:
        result["error_reason"] = folder_note
    elif "Warning" in val_status:
        result["error_reason"] = val_details
    return result


def apply_replacements(conn, results: List[Dict[str, Any]]) -> Tuple[Path, List[Dict[str, Any]]]:
    """
    Safely apply validated replacements with full backup & atomic per-product rollback on error.
    """
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_dir = BACKUP_ROOT_DIR / timestamp
    backup_files_dir = backup_dir / "files"
    backup_files_dir.mkdir(parents=True, exist_ok=True)
    BROCHURE_PUBLIC_DIR.mkdir(parents=True, exist_ok=True)

    manifest: List[Dict[str, Any]] = []

    for r in results:
        if r["replacement_status"] not in ("Ready to Replace", "Ready to Add User Manual"):
            continue

        staged = Path(r["staged_file_path"])
        if not staged.exists():
            r["replacement_status"] = "Replacement Failed"
            r["error_reason"] = "Staged PDF file missing"
            continue

        target_path = BROCHURE_PUBLIC_DIR / r["target_filename"]
        had_existing_file = target_path.exists()
        backup_file_rel = ""

        try:
            # 1. Back up existing file on disk if it exists
            if had_existing_file:
                backup_copy = backup_files_dir / r["target_filename"]
                shutil.copy2(target_path, backup_copy)
                backup_file_rel = str(backup_copy)

            # 2. Record backup manifest entry BEFORE modifying
            manifest_entry = {
                "ripl_code": r["ripl_code"],
                "product_id": r["product_id"],
                "target_path": str(target_path),
                "had_existing_file": had_existing_file,
                "backup_file_path": backup_file_rel,
                "previous_brochures": r["existing_brochures"],
                "new_doc_path": r["new_doc_path"],
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }
            manifest.append(manifest_entry)

            # 3. Copy validated PDF atomically (write temp then os.replace)
            tmp_path = target_path.with_suffix(".pdf.tmp")
            shutil.copy2(staged, tmp_path)
            os.replace(tmp_path, target_path)

            # 4. Build updated brochures array (updating ONLY the User Manual slot)
            updated_brochures = [dict(b) for b in (r["existing_brochures"] or [])]
            slot_idx = r["slot_index"]
            if slot_idx is not None and 0 <= slot_idx < len(updated_brochures):
                updated_brochures[slot_idx]["url"] = r["new_doc_path"]
                if not updated_brochures[slot_idx].get("language"):
                    updated_brochures[slot_idx]["language"] = "English"
            else:
                updated_brochures.append(
                    {
                        "name": "User Manual",
                        "language": "English",
                        "url": r["new_doc_path"],
                    }
                )

            # 5. Update PostgreSQL products.brochures atomically
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE products SET brochures = %s::jsonb, updated_at = NOW() WHERE id = %s",
                    (json.dumps(updated_brochures), r["product_id"]),
                )
            conn.commit()

            # 6. Post-write verification
            if target_path.exists() and sha256_file(target_path) == r["staged_sha256"]:
                r["replacement_status"] = "Successfully Updated"
                r["verification_status"] = "Verified (File + DB)"
                r["updated_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
            else:
                raise RuntimeError("Post-write SHA-256 verification mismatch")

        except Exception as e:
            conn.rollback()
            # Restore previous file if needed
            try:
                if had_existing_file and backup_file_rel and Path(backup_file_rel).exists():
                    shutil.copy2(backup_file_rel, target_path)
                elif not had_existing_file and target_path.exists():
                    target_path.unlink()
            except Exception:
                pass
            r["replacement_status"] = "Replacement Failed"
            r["verification_status"] = "Failed (Rolled Back)"
            r["error_reason"] = str(e)

    manifest_path = backup_dir / "backup_manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return backup_dir, results


def run_rollback(backup_dir: Path, ripl_filter: Optional[List[str]] = None):
    manifest_path = backup_dir / "backup_manifest.json"
    if not manifest_path.exists():
        raise FileNotFoundError(f"Backup manifest not found: {manifest_path}")

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    filter_set = {c.strip().upper() for c in ripl_filter} if ripl_filter else None

    conn = get_db_connection()
    restored = 0
    try:
        for entry in manifest:
            if filter_set and entry["ripl_code"].strip().upper() not in filter_set:
                continue

            target_path = Path(entry["target_path"])
            if entry["had_existing_file"] and entry["backup_file_path"] and Path(entry["backup_file_path"]).exists():
                shutil.copy2(entry["backup_file_path"], target_path)
            elif not entry["had_existing_file"] and target_path.exists():
                target_path.unlink()

            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE products SET brochures = %s::jsonb, updated_at = NOW() WHERE id = %s",
                    (json.dumps(entry["previous_brochures"]), entry["product_id"]),
                )
            conn.commit()
            restored += 1
            print(f"Rolled back {entry['ripl_code']} ({entry['product_id']})")
    finally:
        conn.close()

    print(f"Rollback complete: {restored} product(s) restored from {backup_dir}")


def write_excel_report(results: List[Dict[str, Any]], report_path: Path, mode: str):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Replacement Report"

    headers = [
        "Serial Number",
        "RIPL Code",
        "Model Name",
        "Category",
        "Google Drive Source Link",
        "Source Document Name",
        "Old Document Path",
        "New Document Path",
        "Website Product URL",
        "Matching Status",
        "Download Status",
        "Validation Status",
        "Replacement Status",
        "Verification Status",
        "Error Reason",
        "Updated Date and Time",
    ]

    header_fill = PatternFill(start_color="0D9749", end_color="0D9749", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True, size=10)

    for col_idx, h in enumerate(headers, start=1):
        cell = ws.cell(row=1, column=col_idx, value=h)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    status_fills = {
        "Successfully Updated": PatternFill(start_color="DCFCE7", end_color="DCFCE7", fill_type="solid"),
        "Ready to Replace": PatternFill(start_color="DBEAFE", end_color="DBEAFE", fill_type="solid"),
        "Ready to Add User Manual": PatternFill(start_color="E0F2FE", end_color="E0F2FE", fill_type="solid"),
        "Already Up to Date": PatternFill(start_color="F3F4F6", end_color="F3F4F6", fill_type="solid"),
        "Product Not Found": PatternFill(start_color="FEF3C7", end_color="FEF3C7", fill_type="solid"),
        "Google Drive Access Denied": PatternFill(start_color="FEE2E2", end_color="FEE2E2", fill_type="solid"),
        "Multiple Documents Found": PatternFill(start_color="FFEDD5", end_color="FFEDD5", fill_type="solid"),
        "Document Not Found": PatternFill(start_color="FEF9C3", end_color="FEF9C3", fill_type="solid"),
        "Invalid Document": PatternFill(start_color="FEE2E2", end_color="FEE2E2", fill_type="solid"),
        "Replacement Failed": PatternFill(start_color="FECACA", end_color="FECACA", fill_type="solid"),
    }

    for row_num, r in enumerate(results, start=2):
        values = [
            r["serial"],
            r["ripl_code"],
            r["model_name"],
            r["category"],
            r["link"],
            r["source_doc_name"],
            r["old_doc_path"],
            r["new_doc_path"],
            r["website_url"],
            r["matching_status"],
            r["download_status"],
            r["validation_status"],
            r["replacement_status"],
            r["verification_status"],
            r["error_reason"],
            r["updated_at"],
        ]
        fill = status_fills.get(r["replacement_status"])
        for col_idx, val in enumerate(values, start=1):
            clean_val = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", val) if isinstance(val, str) else val
            c = ws.cell(row=row_num, column=col_idx, value=clean_val)
            c.alignment = Alignment(vertical="top", wrap_text=False)
            if fill and col_idx == 13:
                c.fill = fill

    # Summary sheet
    ws_sum = wb.create_sheet(title="Summary")
    counts: Dict[str, int] = {}
    for r in results:
        st = r["replacement_status"]
        counts[st] = counts.get(st, 0) + 1

    summary_rows = [
        ("Run Mode", mode.upper()),
        ("Generated At (UTC)", datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")),
        ("Total Excel Records", len(results)),
        ("Total Matched Products", sum(1 for r in results if r["matching_status"] == "Matched")),
        ("Total Downloaded Documents", sum(1 for r in results if "Downloaded" in r["download_status"])),
        ("Total Successfully Replaced", counts.get("Successfully Updated", 0)),
        ("Total Ready (Dry-Run)", counts.get("Ready to Replace", 0) + counts.get("Ready to Add User Manual", 0)),
        ("Total Already Up to Date", counts.get("Already Up to Date", 0)),
        ("Product Not Found", counts.get("Product Not Found", 0)),
        ("Duplicate Product Match", counts.get("Duplicate Product Match", 0)),
        ("Google Drive Access Denied", counts.get("Google Drive Access Denied", 0)),
        ("Multiple Documents Found", counts.get("Multiple Documents Found", 0)),
        ("Document Not Found", counts.get("Document Not Found", 0)),
        ("Invalid Document", counts.get("Invalid Document", 0)),
        ("Replacement Failed", counts.get("Replacement Failed", 0)),
        ("Manual Review Required", counts.get("Manual Review Required", 0)),
    ]

    ws_sum.cell(row=1, column=1, value="Metric").font = Font(bold=True)
    ws_sum.cell(row=1, column=2, value="Value").font = Font(bold=True)
    for idx, (k, v) in enumerate(summary_rows, start=2):
        ws_sum.cell(row=idx, column=1, value=k)
        ws_sum.cell(row=idx, column=2, value=v)

    ws.freeze_panes = "A2"
    widths = [10, 18, 36, 28, 45, 30, 42, 42, 40, 18, 22, 24, 24, 20, 45, 22]
    for i, w in enumerate(widths, start=1):
        ws.column_dimensions[openpyxl.utils.get_column_letter(i)].width = w
    ws_sum.column_dimensions["A"].width = 32
    ws_sum.column_dimensions["B"].width = 24

    wb.save(report_path)


def main():
    parser = argparse.ArgumentParser(description="Agrimart Bulk Product Document Replacement (RIPL-based)")
    parser.add_argument("--excel", default=DEFAULT_EXCEL_PATH, help="Path to Excel file")
    parser.add_argument("--sheet", default=DEFAULT_SHEET_NAME, help="Worksheet name (default: RIPL Codes)")
    parser.add_argument("--mode", choices=["dry-run", "apply", "rollback"], default="dry-run")
    parser.add_argument("--report", default=str(DEFAULT_REPORT_PATH), help="Output Excel report path")
    parser.add_argument("--ripl", default="", help="Optional comma-separated RIPL codes to process or roll back")
    parser.add_argument("--limit", type=int, default=0, help="Optional max number of rows to process")
    parser.add_argument("--workers", type=int, default=8, help="Parallel download/validation workers")
    parser.add_argument("--no-cache", action="store_true", help="Ignore local staging download cache")
    parser.add_argument("--backup-dir", default="", help="Backup directory path (required for rollback mode)")
    args = parser.parse_args()

    ripl_filter = [x.strip() for x in args.ripl.split(",") if x.strip()] if args.ripl else None

    if args.mode == "rollback":
        if not args.backup_dir:
            print("ERROR: --backup-dir is required for rollback mode", file=sys.stderr)
            sys.exit(1)
        run_rollback(Path(args.backup_dir), ripl_filter)
        return

    excel_path = Path(args.excel)
    if not excel_path.exists():
        print(f"ERROR: Excel file not found at {excel_path}", file=sys.stderr)
        sys.exit(1)

    print(f"[{args.mode.upper()}] Reading Excel: {excel_path} (sheet: {args.sheet})")
    rows = read_excel_rows(excel_path, args.sheet)
    if ripl_filter:
        fset = {c.upper() for c in ripl_filter}
        rows = [r for r in rows if r["ripl_code"].upper() in fset]
    if args.limit > 0:
        rows = rows[: args.limit]

    print(f"Loaded {len(rows)} Excel record(s). Connecting to PostgreSQL...")
    conn = get_db_connection()
    try:
        all_products, by_ripl = load_all_db_products(conn)
        print(f"Loaded {len(all_products)} products from PostgreSQL ({len(by_ripl)} unique RIPL codes).")

        results: List[Optional[Dict[str, Any]]] = [None] * len(rows)
        completed = 0

        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
            future_to_idx = {
                pool.submit(process_single_row, r, by_ripl, not args.no_cache): idx
                for idx, r in enumerate(rows)
            }
            for fut in concurrent.futures.as_completed(future_to_idx):
                idx = future_to_idx[fut]
                results[idx] = fut.result()
                completed += 1
                if completed % 20 == 0 or completed == len(rows):
                    print(f"  Progress: {completed}/{len(rows)} processed...")

        final_results: List[Dict[str, Any]] = [r for r in results if r is not None]

        backup_dir_used: Optional[Path] = None
        if args.mode == "apply":
            print("Applying validated document replacements with backup...")
            backup_dir_used, final_results = apply_replacements(conn, final_results)
            print(f"Backup saved to: {backup_dir_used}")

        report_path = Path(args.report)
        write_excel_report(final_results, report_path, args.mode)

        # Also dump machine-readable JSON summary next to report
        json_summary_path = report_path.with_suffix(".summary.json")
        counts: Dict[str, int] = {}
        for r in final_results:
            counts[r["replacement_status"]] = counts.get(r["replacement_status"], 0) + 1

        summary_obj = {
            "mode": args.mode,
            "total_records": len(final_results),
            "matched_products": sum(1 for r in final_results if r["matching_status"] == "Matched"),
            "downloaded_documents": sum(1 for r in final_results if "Downloaded" in r["download_status"]),
            "status_breakdown": counts,
            "backup_dir": str(backup_dir_used) if backup_dir_used else "",
            "report_path": str(report_path),
            "records": [
                {
                    "serial": r["serial"],
                    "excel_row": r["excel_row"],
                    "ripl_code": r["ripl_code"],
                    "model_name": r["model_name"],
                    "category": r["category"],
                    "link_type": r["link_type"],
                    "product_id": r["product_id"],
                    "source_doc_name": r["source_doc_name"],
                    "old_doc_path": r["old_doc_path"],
                    "new_doc_path": r["new_doc_path"],
                    "matching_status": r["matching_status"],
                    "download_status": r["download_status"],
                    "validation_status": r["validation_status"],
                    "replacement_status": r["replacement_status"],
                    "error_reason": r["error_reason"],
                }
                for r in final_results
            ],
        }
        json_summary_path.write_text(json.dumps(summary_obj, indent=2), encoding="utf-8")

        print("\n=== SUMMARY ===")
        print(f"Total Excel records: {len(final_results)}")
        print(f"Matched products:    {summary_obj['matched_products']}")
        print(f"Downloaded docs:     {summary_obj['downloaded_documents']}")
        for st, cnt in sorted(counts.items(), key=lambda x: -x[1]):
            print(f"  - {st}: {cnt}")
        print(f"Report written to:   {report_path}")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
