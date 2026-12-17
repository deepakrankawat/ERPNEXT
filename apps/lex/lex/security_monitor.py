"""Scheduled checks and outside-in backup results for Security & Compliance."""

import re
import subprocess
from datetime import datetime, timedelta

import frappe
from frappe import _
from frappe.utils import get_datetime, now_datetime, today

from lex.audit_worm_chain import verify_audit_trail_integrity

DOCTYPE = "Lex Security Check"
AUDIT = "Audit integrity"
SCANNER = "Malware signatures"
REVIEWS = "Control review dates"
BACKUP = "Off-site backup recovery"
CHECKS = (AUDIT, SCANNER, REVIEWS, BACKUP)
STALE_AFTER = {AUDIT: 3, SCANNER: 3, REVIEWS: 3, BACKUP: 30}


def _result(name):
	return frappe.db.get_value(DOCTYPE, name, ("status", "checked_at", "detail", "last_alert_at"), as_dict=True)


def _effective(name, row, now):
	if not row:
		return "Pending", _("Awaiting first result.")
	if row.status == "Passed" and now - get_datetime(row.checked_at) > timedelta(hours=STALE_AFTER[name]):
		return "Stale", _("The most recent successful run is overdue.")
	return row.status, row.detail


def overview_checks():
	now = now_datetime()
	rows = []
	for name in CHECKS:
		row = _result(name)
		status, detail = _effective(name, row, now)
		rows.append({"name": name, "status": status, "detail": detail, "checked_at": row.checked_at if row else None})
	return rows


def _record(name, status, detail):
	values = {"status": status, "detail": detail, "checked_at": now_datetime()}
	if frappe.db.exists(DOCTYPE, name):
		frappe.db.set_value(DOCTYPE, name, values)
		return
	doc = frappe.get_doc(doctype=DOCTYPE, check_name=name, **values)
	doc.flags.security_check_job = True
	doc.insert(ignore_permissions=True)


def record_backup_result(snapshot=None, failed=False):
	"""Record a backup run from bench execute on the trusted backup host."""
	if frappe.session.user != "Administrator":
		frappe.throw(_("Administrator required."), frappe.PermissionError)
	if failed:
		_record(BACKUP, "Failed", _("Backup job reported a failure. Review the protected service log."))
		return
	if not isinstance(snapshot, str) or not re.fullmatch("[a-f0-9]{8,64}", snapshot):
		frappe.throw(_("Expected a Restic snapshot ID."))
	_record(BACKUP, "Passed", _("Snapshot {0} was restored and archive hashes matched.").format(snapshot))


def _audit():
	result = verify_audit_trail_integrity()
	if not result["verified"]:
		return "Failed", _("{0} discrepancies found across {1} events.").format(
			result["tampered_events_count"], result["total_events_checked"]
		)
	return "Passed", _("{0} audit events verified.").format(result["total_events_checked"])


def _scanner():
	executable = frappe.conf.lexocrates_clamscan_path or "clamscan"
	try:
		version = subprocess.run([executable, "--version"], capture_output=True, text=True, timeout=10, check=True)
		# clamscan reports a signature build date such as "Mon Dec 14 09:00:00 2026".
		built = datetime.strptime(version.stdout.strip().rsplit("/", 1)[1], "%a %b %d %H:%M:%S %Y")
	except (OSError, subprocess.SubprocessError, ValueError, IndexError):
		return "Failed", _("ClamAV did not report a signature date.")
	age = datetime.now() - built
	if age > timedelta(days=3) or age < -timedelta(days=1):
		return "Failed", _("ClamAV signatures are stale or the signature date is invalid.")
	return "Passed", _("ClamAV signatures are current. Run a sample upload to verify scanning.")


def _reviews():
	expired = frappe.db.count("Lex Security Control", {"status": "Verified", "review_due": ["<", today()]})
	if expired:
		return "Warning", _("{0} verified controls have overdue evidence reviews.").format(expired)
	return "Passed", _("Verified control reviews are current. Pending reviews are listed separately.")


def _reviewers():
	from lex.security import ROLES

	roles = frappe.get_all("Has Role", filters={
		"role": ["in", sorted(ROLES)], "parenttype": "User", "parentfield": "roles",
	}, pluck="parent")
	return frappe.get_all("User", filters={
		"name": ["in", sorted({"Administrator", *roles})], "user_type": "System User", "enabled": 1,
	}, pluck="name")


def run_scheduled_checks():
	now = now_datetime()
	for name, check in ((AUDIT, _audit), (SCANNER, _scanner), (REVIEWS, _reviews)):
		try:
			status, detail = check()
		except Exception:
			frappe.log_error(title=f"Security monitor failed for {name}")
			status, detail = "Failed", _("Check could not complete. Review the restricted error log.")
		_record(name, status, detail)

	for name in CHECKS:
		row = _result(name)
		status, detail = _effective(name, row, now)
		if status == "Pending":
			continue
		if status == "Passed":
			if row.last_alert_at:
				frappe.db.set_value(DOCTYPE, name, "last_alert_at", None, update_modified=False)
			continue
		if row.last_alert_at and now - get_datetime(row.last_alert_at) < timedelta(days=1):
			continue
		for recipient in _reviewers():
			frappe.get_doc(doctype="Notification Log", for_user=recipient, type="Alert",
				subject=_("Security check needs review · {0}").format(_(name)),
				document_type=DOCTYPE, document_name=name).insert(ignore_permissions=True)
		frappe.db.set_value(DOCTYPE, name, "last_alert_at", now, update_modified=False)
