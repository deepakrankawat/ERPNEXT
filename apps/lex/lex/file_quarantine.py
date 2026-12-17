from __future__ import annotations

import hashlib
import io
import os
import shutil
import subprocess
import zipfile

import frappe
from frappe import _
from frappe.utils import now_datetime

from lex.client_access import get_portal_user, has_matter_access, is_client_user
from lex.portal_audit import create_portal_audit_event


# Pluggable quarantine and malware scanner module (API-008)
ALLOWED_MIME_TYPES = {
	"application/pdf",
	"application/vnd.openxmlformats-officedocument.wordprocessingml.document",
	"application/msword",
	"text/plain",
	"text/csv",
	"image/jpeg",
	"image/png",
}


@frappe.whitelist()
def scan_and_validate_inbound_file(file_doc_name: str) -> dict:
	"""Validate file identity and release only after a real malware engine returns clean."""
	if not frappe.db.exists("File", file_doc_name):
		frappe.throw(_("File document not found."), frappe.DoesNotExistError)
	doc = frappe.get_doc("File", file_doc_name)
	_verify_scan_permission(doc)
	file_name = doc.file_name or doc.name
	content = doc.get_content()
	if isinstance(content, str):
		content = content.encode("utf-8")
	checksum = hashlib.sha256(content).hexdigest()
	client = _file_client(doc)
	_set_scan_state(doc.name, "Scanning", checksum=checksum)

	try:
		_validate_file_identity(file_name, content)
	except frappe.ValidationError as exc:
		_set_scan_state(doc.name, "Rejected", checksum=checksum, reason=str(exc))
		_audit_scan(doc, client, "Inbound File Rejected", "Rejected", checksum, str(exc))
		raise

	if frappe.flags.lex_clean_digest == checksum:
		status, engine, detail = "Clean", "ClamAV", "Verified during upload"
	else:
		status, engine, detail = _run_malware_scan(content)
	_set_scan_state(doc.name, status, checksum=checksum, engine=engine, reason=detail)
	_audit_scan(doc, client, "Inbound File Malware Scan", status, checksum, detail)
	return {
		"status": status,
		"file": doc.name,
		"checksum": checksum,
		"scanner_engine": engine,
		"quarantine_passed": status == "Clean",
		"detail": detail,
	}


SCAN_FIELDS = ("custom_lex_scan_status", "custom_lex_checksum", "custom_lex_scanned_on",
	"custom_lex_scanner_engine", "custom_lex_quarantine_reason")
PROTECTED = {"LPO Job", "LPO Matter", "Lexocrates Work Intake", "Lexocrates Chat Message", "LPO Message"}


def _bytes(content):
	return content.encode() if isinstance(content, str) else content


def _preflight(content):
	"""Reuse a successful verdict only within this request and for identical bytes."""
	content = _bytes(content)
	checksum = hashlib.sha256(content).hexdigest()
	if frappe.flags.lex_clean_digest != checksum:
		status, engine, detail = _run_malware_scan(content)
		if status != "Clean":
			frappe.log_error(title="Upload blocked by security scan", message=f"{status} / {engine} / {checksum}")
			frappe.throw(_("File withheld. Security scan returned {0}.").format(status), frappe.ValidationError)
		frappe.flags.lex_clean_digest = checksum
	return checksum


def require_private(filename, doctype):
	return doctype in PROTECTED or (filename or "").lower().endswith(".pdf")


def validate_attachment_source(doc):
	if doc.flags.uploaded_content or not doc.file_url.startswith("/private/files/"):
		return
	# Reusing a URL must not move an existing document to a different client
	# or turn a restricted upload into an ordinary attachment.
	from lex.pdf_watermark import _resolve_downloadable_file

	source = _resolve_downloadable_file(file_url=doc.file_url)
	if (doc.attached_to_doctype in PROTECTED or source.attached_to_doctype in PROTECTED) and (
		(source.attached_to_doctype, source.attached_to_name) != (doc.attached_to_doctype, doc.attached_to_name)
	):
		frappe.throw(_("Upload the document directly to its assigned Job."), frappe.PermissionError)
	verified_content(source)


def check_upload(filename, content):
	# Work Intake saves into private quarantine and records its own synchronous verdict.
	if frappe.flags.lexocrates_intake_service or frappe.flags.in_install or frappe.flags.in_migrate:
		return
	if not content:
		frappe.throw(_("An empty file cannot be accepted."))
	if _bytes(content).startswith(b"%PDF-") and not (filename or "").lower().endswith(".pdf"):
		frappe.throw(_("PDF documents must use the PDF extension."))
	_preflight(content)


def check_pdf(filename, content):
	if not filename or not filename.lower().endswith(".pdf") or not content or len(content) > 25 * 1024 * 1024:
		frappe.throw(_("A non-empty PDF of up to 25 MB is required."))
	_validate_file_identity(filename, content)
	return _preflight(content)


def protect_file(doc, method=None):
	if doc.is_folder or frappe.flags.in_install or frappe.flags.in_migrate:
		return
	previous = doc.get_doc_before_save()
	if previous and any(doc.has_value_changed(field) for field in SCAN_FIELDS):
		frappe.throw(_("Only the scanner may change a file verdict."), frappe.PermissionError)
	if previous and previous.is_private and (
		doc.has_value_changed("file_url") or (previous.attached_to_doctype in PROTECTED and
			(doc.has_value_changed("attached_to_doctype") or doc.has_value_changed("attached_to_name")))
	):
		frappe.throw(_("A private client attachment cannot be reassigned."), frappe.PermissionError)
	if previous and previous.is_private and not doc.is_private:
		frappe.throw(_("Client documents must stay private."), frappe.PermissionError)
	if doc.attached_to_doctype in PROTECTED and (not doc.is_private or doc.is_remote_file):
		frappe.throw(_("Store client documents as private local files."), frappe.PermissionError)
	if doc.is_remote_file:
		return
	if previous and not any(doc.has_value_changed(f) for f in ("file_url", "content_hash", "file_name", "attached_to_doctype", "attached_to_name")):
		return
	if frappe.flags.lexocrates_intake_service:
		doc.custom_lex_scan_status = "Pending"
		doc.custom_lex_checksum = None
		return
	# Read what is actually stored, including files reused by Frappe deduplication.
	with open(doc.get_full_path(), "rb") as stream:
		content = stream.read()
	if content.startswith(b"%PDF-") and not (doc.file_name or "").lower().endswith(".pdf"):
		frappe.throw(_("PDF documents must use the PDF extension."))
	if doc.attached_to_doctype in PROTECTED or (doc.file_name or "").lower().endswith(".pdf"):
		_validate_file_identity(doc.file_name, content)
	doc.custom_lex_checksum = _preflight(content)
	doc.custom_lex_scan_status = "Clean"
	doc.custom_lex_scanner_engine = "ClamAV"
	doc.custom_lex_scanned_on = now_datetime()
	doc.custom_lex_quarantine_reason = None


def audit_file(doc, method=None):
	if doc.get("custom_lex_scan_status") == "Clean" and not doc.is_folder and not doc.is_remote_file:
		_audit_scan(doc, _file_client(doc), "Inbound File Malware Scan", "Clean", doc.custom_lex_checksum, "ClamAV")


def verified_content(doc):
	"""Only the bytes explicitly released by the scanner may be consumed."""
	if doc.is_remote_file or doc.get("custom_lex_scan_status") != "Clean" or not doc.get("custom_lex_checksum"):
		frappe.throw(_("This document is quarantined until its scan passes."), frappe.PermissionError)
	content = _bytes(doc.get_content())
	if hashlib.sha256(content).hexdigest() != doc.custom_lex_checksum:
		frappe.throw(_("Document changed after security scanning."), frappe.PermissionError)
	return content


def rescan_legacy_files(after="", limit=25):
	"""Admin-only CLI batch. Never overwrite a prior verdict or silently bless changed files."""
	if frappe.session.user != "Administrator":
		frappe.throw(_("Administrator required."), frappe.PermissionError)
	batch = frappe.get_all("File", filters={"is_folder": 0, "is_private": 1,
		"file_url": ["like", "/private/files/%"], "name": [">", after]},
		or_filters=[["custom_lex_scan_status", "is", "not set"], ["custom_lex_scan_status", "=", "Pending"]],
		pluck="name", order_by="name asc", limit_page_length=max(1, min(int(limit), 100)))
	counts = {}
	for name in batch:
		try:
			status = scan_and_validate_inbound_file(name)["status"]
		except frappe.ValidationError:
			status = "Rejected"
		counts[status] = counts.get(status, 0) + 1
	return {"after": batch[-1] if batch else None, "counts": counts}


def rescan_unavailable_files(limit: int = 25):
	"""Retry previously unavailable malware scans after the scanner recovers."""
	if not (frappe.conf.get("lexocrates_clamscan_path") or shutil.which("clamscan")):
		return []
	files = frappe.get_all(
		"File",
		filters={
			"custom_lex_scan_status": "Scanner Unavailable",
			"attached_to_doctype": ["in", ["Lexocrates Work Intake", "LPO Matter", "LPO Job"]],
			"is_folder": 0,
		},
		fields=["name", "attached_to_doctype", "attached_to_name"],
		order_by="modified asc",
		limit_page_length=max(1, min(int(limit or 25), 100)),
	)
	previous_user = frappe.session.user
	results = []
	try:
		frappe.set_user("Administrator")
		for row in files:
			try:
				result = scan_and_validate_inbound_file(row.name)
				results.append(result)
				if row.attached_to_doctype == "Lexocrates Work Intake":
					from lex.work_intake import _refresh_document_state

					_refresh_document_state(frappe.get_doc("Lexocrates Work Intake", row.attached_to_name))
			except Exception:
				frappe.log_error(
					title="Inbound File Rescan Failed",
					message=frappe.get_traceback(),
					reference_doctype="File",
					reference_name=row.name,
				)
	finally:
		frappe.set_user(previous_user)
	return results


def release_internally_generated_text_file(
	file_doc_name: str,
	*,
	expected_checksum: str,
	generator: str = "Lexocrates Internal Generator",
) -> dict:
	return release_internally_generated_file(
		file_doc_name,
		expected_checksum=expected_checksum,
		generator=generator,
		allowed_extensions={".md", ".txt"},
	)


def release_internally_generated_file(
	file_doc_name: str,
	*,
	expected_checksum: str,
	generator: str = "Lexocrates Internal Generator",
	allowed_extensions: set[str] | None = None,
) -> dict:
	"""Release a private server-generated text, PDF, or DOCX deliverable.

	Inbound uploads still require the configured malware scanner. This path is
	intentionally limited to trusted code that just created an LPO Job artifact.
	"""
	if not frappe.db.exists("File", file_doc_name):
		frappe.throw(_("Generated File document not found."), frappe.DoesNotExistError)

	doc = frappe.get_doc("File", file_doc_name)
	if doc.attached_to_doctype != "LPO Job" or not doc.attached_to_name or not doc.is_private:
		frappe.throw(
			_("Only private, internally generated LPO Job files can use this release path."),
			frappe.PermissionError,
		)
	extension = os.path.splitext((doc.file_name or "").lower())[1]
	permitted = allowed_extensions or {".md", ".txt", ".pdf", ".docx"}
	if extension not in permitted:
		frappe.throw(_("Generated file type is not permitted for internal release."), frappe.ValidationError)

	content = doc.get_content()
	if isinstance(content, str):
		content = content.encode("utf-8")
	checksum = hashlib.sha256(content).hexdigest()
	if not expected_checksum or checksum != expected_checksum:
		_set_scan_state(doc.name, "Rejected", checksum=checksum, engine=generator, reason="Generated content checksum mismatch")
		frappe.throw(_("Generated document checksum verification failed."), frappe.ValidationError)

	unsafe_reason = None
	if b"EICAR-STANDARD-ANTIVIRUS-TEST-FILE" in content:
		unsafe_reason = "EICAR malware test signature detected"
	elif content.startswith((b"MZ", b"\x7fELF")):
		unsafe_reason = "Executable content detected"
	elif extension in {".md", ".txt"}:
		try:
			content.decode("utf-8")
		except UnicodeDecodeError:
			unsafe_reason = "Generated text is not valid UTF-8"
		if b"\x00" in content:
			unsafe_reason = "Generated text contains null bytes"
	elif extension == ".pdf" and not content.startswith(b"%PDF-"):
		unsafe_reason = "Generated content is not a valid PDF signature"
	elif extension == ".docx":
		try:
			with zipfile.ZipFile(io.BytesIO(content)) as archive:
				names = set(archive.namelist())
			if "[Content_Types].xml" not in names or "word/document.xml" not in names:
				unsafe_reason = "Generated DOCX package is incomplete"
		except (OSError, zipfile.BadZipFile):
			unsafe_reason = "Generated content is not a valid DOCX package"
	if unsafe_reason:
		_set_scan_state(doc.name, "Rejected", checksum=checksum, engine=generator, reason=unsafe_reason)
		_audit_scan(doc, _file_client(doc), "Generated File Rejected", "Rejected", checksum, unsafe_reason)
		frappe.throw(_("Generated document failed the internal content safety check."), frappe.ValidationError)

	detail = f"Private server-generated {extension.lstrip('.').upper()} verified against its source checksum"
	_set_scan_state(doc.name, "Clean", checksum=checksum, engine=generator, reason=detail)
	_audit_scan(doc, _file_client(doc), "Generated File Released", "Clean", checksum, detail)
	return {"status": "Clean", "file": doc.name, "checksum": checksum, "scanner_engine": generator}


def _verify_scan_permission(doc):
	if not is_client_user():
		roles = set(frappe.get_roles(frappe.session.user))
		if frappe.session.user == "Administrator" or roles.intersection({"LPO_Admin", "LPO_Manager", "LPO_Analyst", "System Manager"}):
			return
	if doc.attached_to_doctype == "LPO Matter" and has_matter_access(doc.attached_to_name, "upload"):
		return
	if doc.attached_to_doctype == "LPO Job":
		actor = get_portal_user()
		job = frappe.db.get_value(
			"LPO Job",
			doc.attached_to_name,
			["customer", "engagement", "job_status", "work_intake"],
			as_dict=True,
		)
		intake = (
			frappe.db.get_value("Lexocrates Work Intake", job.work_intake, ["sla_accepted", "portal_user"], as_dict=True)
			if job and job.work_intake else None
		)
		if (
			actor
			and actor.can_upload_documents
			and job
			and job.customer == actor.client
			and job.job_status == "Draft"
			and intake
			and intake.sla_accepted
			and (actor.matter_access_scope == "All Client Matters" or intake.portal_user == actor.name)
			and has_matter_access(job.engagement, "upload")
		):
			return
	if doc.attached_to_doctype == "Lexocrates Work Intake":
		actor = get_portal_user()
		intake = frappe.db.get_value(
			"Lexocrates Work Intake", doc.attached_to_name, ["client", "portal_user", "sla_accepted"], as_dict=True
		)
		if actor and intake and actor.client == intake.client and intake.sla_accepted:
			if actor.matter_access_scope == "All Client Matters" or intake.portal_user == actor.name:
				return
	frappe.throw(_("You cannot scan this File."), frappe.PermissionError)


def _validate_file_identity(file_name: str, content: bytes):
	extension = os.path.splitext(file_name.lower())[1]
	allowed = {".pdf", ".docx", ".doc", ".txt", ".csv", ".md", ".json", ".jpg", ".jpeg", ".png"}
	if extension not in allowed:
		frappe.throw(_("File type not permitted by security policy."), frappe.ValidationError)
	if content.startswith((b"MZ", b"\x7fELF")) or b"<script" in content[:4096].lower():
		frappe.throw(_("Executable or active content is not permitted."), frappe.ValidationError)
	valid = {
		".pdf": content.startswith(b"%PDF-"),
		".png": content.startswith(b"\x89PNG\r\n\x1a\n"),
		".jpg": content.startswith(b"\xff\xd8\xff"),
		".jpeg": content.startswith(b"\xff\xd8\xff"),
		".doc": content.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"),
	}
	if extension == ".docx":
		try:
			with zipfile.ZipFile(io.BytesIO(content)) as archive:
				names = set(archive.namelist())
			valid[extension] = "[Content_Types].xml" in names and "word/document.xml" in names
		except (OSError, zipfile.BadZipFile):
			valid[extension] = False
	if extension in {".txt", ".csv", ".md", ".json"}:
		try:
			content.decode("utf-8")
			valid[extension] = b"\x00" not in content
		except UnicodeDecodeError:
			valid[extension] = False
	if not valid.get(extension, False):
		frappe.throw(_("File content does not match its declared extension."), frappe.ValidationError)


def _run_malware_scan(content: bytes) -> tuple[str, str, str]:
	if b"EICAR-STANDARD-ANTIVIRUS-TEST-FILE" in content:
		return "Infected", "Built-in EICAR Guard", "EICAR malware test signature detected"
	configured = (frappe.conf.get("lexocrates_clamscan_path") or "").strip()
	executable = configured or shutil.which("clamscan")
	if not executable:
		return "Scanner Unavailable", "ClamAV", "ClamAV is not configured; file remains quarantined"
	try:
		result = subprocess.run(
			[executable, "--no-summary", "--alert-exceeds-max=yes", "--max-filesize=500M", "--max-scansize=600M", "-"],
			input=content,
			capture_output=True,
			timeout=60,
			check=False,
		)
	except (OSError, subprocess.TimeoutExpired) as exc:
		return "Scanner Unavailable", "ClamAV", f"Scanner failed: {exc}"
	detail = (result.stdout or result.stderr).decode("utf-8", errors="replace").strip()[:500]
	if result.returncode == 0:
		return "Clean", "ClamAV", detail or "No malware detected"
	if result.returncode == 1:
		return "Infected", "ClamAV", detail or "Malware detected"
	return "Scanner Unavailable", "ClamAV", detail or f"Scanner exit code {result.returncode}"


def _set_scan_state(file_name, status, *, checksum=None, engine=None, reason=None):
	values = {
		"custom_lex_scan_status": status,
		"custom_lex_checksum": checksum,
		"custom_lex_scanned_on": now_datetime(),
		"custom_lex_scanner_engine": engine,
		"custom_lex_quarantine_reason": reason,
	}
	available = {field.fieldname for field in frappe.get_meta("File").fields}
	frappe.db.set_value("File", file_name, {key: value for key, value in values.items() if key in available}, update_modified=False)


def _file_client(doc):
	if doc.attached_to_doctype == "Lexocrates Work Intake":
		return frappe.db.get_value("Lexocrates Work Intake", doc.attached_to_name, "client")
	if doc.attached_to_doctype == "LPO Matter":
		return frappe.db.get_value("LPO Matter", doc.attached_to_name, "customer")
	if doc.attached_to_doctype == "LPO Job":
		return frappe.db.get_value("LPO Job", doc.attached_to_name, "customer")
	return None


def _audit_scan(doc, client, action, status, checksum, detail):
	create_portal_audit_event(
		client=client,
		user=frappe.session.user,
		action=action,
		object_type="File",
		object_id=doc.name,
		new_value={"file_name": doc.file_name, "status": status, "checksum": checksum},
		details=detail,
	)
