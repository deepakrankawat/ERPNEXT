"""Security evidence and operational checks for the restricted Desk workspace."""
import hashlib
import re
import shutil
from datetime import timedelta

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, getdate, get_datetime, now_datetime, today

from lex.portal_audit import create_portal_audit_event

ROLES = {"System Manager", "Lexocrates Compliance Officer"}
CONTROLS = (
	("P0", "Multi-factor authentication", "Record sign-in results for clients, staff and privileged users, including alternative login methods."),
	("P0", "AI and estimation", "Verify each processor, routing, written approval, location, deletion and no-training terms."),
	("P0", "Upload quarantine", "Record scanner version, signature freshness, clean, infected and unavailable results across channels."),
	("P0", "Client isolation", "Verify two clients and a restricted member across lists, APIs, direct URLs and revoked access."),
	("P0", "Transport encryption", "Verify HTTPS for login, uploads, estimation and all onward transfers."),
	("P0", "Database encryption", "Record database volume encryption and independent key custody."),
	("P0", "File encryption", "Record encryption of sites, uploaded files, logs and snapshots."),
	("P0", "Backup and restore", "Verify recent encrypted off-site copies and record isolated database, config and file recovery, RPO and RTO."),
	("P1", "Incident response", "Identify monitored channel, primary and backup responders, client notifier and last drill."),
	("P1", "Staff screening", "Reconcile clearance and undertaking dates against first access."),
	("P1", "Device restrictions", "Check company device inventory, revocations and denied unmanaged access."),
	("P1", "Audit integrity", "Verify full chains and retain independent checkpoints and alert records."),
	("P1", "Continuity", "Attach provider power and connectivity evidence, office fallback and continuity drill results."),
	("P2", "Training", "Reconcile staff roster with security, privacy and AI training results and refreshers."),
	("P2", "Independent testing", "Record independent assessment scope, remediation and retest evidence."),
)


def ensure_controls():
	for priority, name, requirement in CONTROLS:
		if not frappe.db.exists("Lex Security Control", name):
			frappe.get_doc(doctype="Lex Security Control", control=name, priority=priority,
				requirement=requirement, status="Pending").insert(ignore_permissions=True)


class SecurityRecord(Document):
	def on_update(self):
		create_portal_audit_event(
			client=None, action=self.doctype + " Updated", object_type=self.doctype, object_id=self.name,
			new_value={"status": self.get("status"), "revoked": self.get("revoked")},
		)

	def on_trash(self):
		frappe.throw(_("Retain security records for review."), frappe.PermissionError)


def _require_past(*dates):
	if any(not value or getdate(value) > getdate() for value in dates):
		frappe.throw(_("Record the actual completion date, no later than today."))


def _require_valid(value):
	if not value or getdate(value) < getdate():
		frappe.throw(_("Provide a valid review or expiry date."))


def _require_staff(user):
	if not frappe.db.exists("User", {"name": user, "user_type": "System User", "enabled": 1}):
		frappe.throw(_("An enabled staff account is required."))


class LexSecurityControl(SecurityRecord):
	def validate(self):
		if self.assigned_to:
			_require_staff(self.assigned_to)
		if self.status == "Verified":
			if not (self.evidence or "").strip() or not self.assigned_to:
				frappe.throw(_("Verification requires an owner and an evidence reference."))
			_require_valid(self.review_due)
			self.reviewer = frappe.session.user
			self.reviewed_at = now_datetime()
		else:
			self.reviewed_at = self.reviewer = None


class LexSecurityIncident(SecurityRecord):
	def validate(self):
		for responder in {self.incident_lead, self.notifier}:
			_require_staff(responder)
			if responder != "Administrator" and not ROLES.intersection(frappe.get_roles(responder)):
				frappe.throw(_("Incident owners need security review access."))
		aware = get_datetime(self.aware_at)
		if aware > now_datetime() or get_datetime(self.notify_by) < aware:
			frappe.throw(_("Check the awareness time and notification deadline."))
		if self.notified_at and not aware <= get_datetime(self.notified_at) <= now_datetime():
			frappe.throw(_("Notification must be recorded between awareness and now."))
		if self.status == "Closed" and not (self.resolution and self.notice_record):
			frappe.throw(_("Record resolution and the notification decision before closing."))


class LexAIApproval(SecurityRecord):
	def validate(self):
		if self.is_new():
			if not frappe.db.exists("LPO Job", {"name": self.job, "customer": self.client}):
				frappe.throw(_("The Job must belong to the approving client."))
			_require_past(self.approved_on)
			_require_valid(self.valid_until)
			if not cint(self.no_training) or not all((self.get(key) or "").strip() for key in (
				"evidence", "authorized_by", "terms_reference", "use_case", "location", "retention"
			)):
				frappe.throw(_("Record written approval, processing terms and a prohibition on model training."))
			self.verified_by = frappe.session.user
		else:
			old = self.get_doc_before_save()
			if old.revoked or not self.revoked or any(
				self.has_value_changed(f.fieldname) for f in self.meta.fields
				if f.fieldname not in {"revoked", "revocation_reason"}
			):
				frappe.throw(_("Approvals may only be revoked. Create a new record for changed terms."))
		if self.revoked and not (self.revocation_reason or "").strip():
			frappe.throw(_("Enter a revocation reason."))


class LexStaffClearance(SecurityRecord):
	evidence_fields = ("employee", "screening_ref", "screened_on", "undertaking_ref", "signed_on",
		"training_ref", "trained_on", "valid_until")

	def validate(self):
		_require_reviewer()
		if self.has_value_changed("staff_user") and not self.is_new():
			frappe.throw(_("Create a separate clearance for each staff account."))
		previous = self.get_doc_before_save()
		if not self.employee and self.status != "Revoked" and "hrms" in frappe.get_installed_apps():
			self.employee = _active_employee(self.staff_user)
		if previous and previous.employee and self.has_value_changed("employee"):
			frappe.throw(_("The linked Employee cannot be changed."))
		if self.status != "Cleared":
			if self.status == "Pending" and self.employee:
				self._validate_employee()
			self.verified_by = self.verified_at = None
			return

		_require_staff(self.staff_user)
		if self.employee or "hrms" in frappe.get_installed_apps():
			self._validate_employee()
		if not all((self.get(key) or "").strip() for key in ("screening_ref", "undertaking_ref", "training_ref")):
			frappe.throw(_("Screening, confidentiality and training references are required."))
		_require_past(self.screened_on, self.signed_on, self.trained_on)
		_require_valid(self.valid_until)
		if self.staff_user == frappe.session.user:
			frappe.throw(_("Another reviewer must clear your account."))
		if (not previous or previous.status != "Cleared" or not previous.verified_at
			or any(self.has_value_changed(field) for field in self.evidence_fields)):
			self.verified_by = frappe.session.user
			self.verified_at = now_datetime()
		else:
			self.verified_by = previous.verified_by
			self.verified_at = previous.verified_at

	def _validate_employee(self):
		if not self.employee or not frappe.db.exists("Employee", {
			"name": self.employee, "user_id": self.staff_user, "status": "Active",
		}):
			frappe.throw(_("Select an active Employee linked to this staff account."))

	def on_update(self):
		previous = self.get_doc_before_save()
		create_portal_audit_event(
			client=None, action="Lex Staff Clearance Updated", object_type=self.doctype, object_id=self.name,
			previous_value={"status": previous.status} if previous else None,
			new_value={"status": self.status, "employee": self.employee, "verified_by": self.verified_by,
				"verified_at": self.verified_at, "valid_until": self.valid_until},
		)


def _active_employee(staff_user):
	employees = frappe.get_all(
		"Employee", filters={"status": "Active", "user_id": staff_user},
		pluck="name", limit_page_length=2,
	)
	if len(employees) > 1:
		frappe.throw(_("Resolve duplicate active Employee records linked to this staff account."))
	return employees[0] if employees else None


@frappe.whitelist()
def get_clearance_employee(staff_user: str):
	_require_reviewer()
	_require_staff(staff_user)
	return _active_employee(staff_user)


class LexApprovedDevice(SecurityRecord):
	def validate(self):
		if not self.is_new() and (self.has_value_changed("staff_user") or self.get_doc_before_save().revoked):
			frappe.throw(_("Use a new record after revocation or reassignment."))
		if not self.revoked:
			_require_staff(self.staff_user)
			_require_valid(self.valid_until)
		self.fingerprint = (self.fingerprint or "").replace(":", "").strip().lower()
		if not re.fullmatch("[a-f0-9]{64}", self.fingerprint):
			frappe.throw(_("Enter the SHA-256 fingerprint of the approved credential."))
		if not self.is_new() and any(self.has_value_changed(field) for field in (
			"fingerprint", "hardware_public_key", "hardware_enrollment_evidence"
		)):
			frappe.throw(_("Create a new device record to replace a credential."))
		if self.hardware_public_key:
			from lex.hardware_auth import public_key

			self.hardware_public_key = self.hardware_public_key.strip().lower()
			try:
				public_key(self.hardware_public_key)
			except ValueError:
				frappe.throw(_("Enter a valid uncompressed P-256 public key."))
			if hashlib.sha256(bytes.fromhex(self.hardware_public_key)).hexdigest() != self.fingerprint:
				frappe.throw(_("The fingerprint must match the hardware public key."))
			if not (self.hardware_enrollment_evidence or "").strip():
				frappe.throw(_("Record supervised hardware enrollment evidence."))
		self.verified_by = frappe.session.user


def protect_client_mfa(doc, method=None):
	field = "custom_lex_require_mfa" if doc.doctype == "Customer" else "mfa_required"
	previous = doc.get_doc_before_save()
	if not previous or cint(previous.get(field)) == cint(doc.get(field)):
		return
	if cint(previous.get(field)):
		_require_reviewer()
	create_portal_audit_event(client=doc.name if doc.doctype == "Customer" else doc.client,
		action="MFA requirement changed", object_type=doc.doctype, object_id=doc.name,
		previous_value={field: cint(previous.get(field))}, new_value={field: cint(doc.get(field))})


def _require_reviewer():
	if frappe.session.user != "Administrator" and not ROLES.intersection(frappe.get_roles()):
		frappe.throw(_("Security review access required."), frappe.PermissionError)


@frappe.whitelist()
def overview():
	from lex.security_monitor import overview_checks

	_require_reviewer()
	controls = frappe.get_all("Lex Security Control", fields=[
		"name", "priority", "status", "assigned_to", "review_due", "requirement"
	], order_by="priority, control", limit_page_length=0)
	for row in controls:
		if row.status == "Verified" and (not row.review_due or getdate(row.review_due) < getdate()):
			row.status = "Expired"
	incidents = frappe.get_all("Lex Security Incident", filters={"status": ["!=", "Closed"]},
		fields=["name", "summary", "incident_lead", "notify_by", "notified_at", "severity"],
		order_by="notify_by", limit_page_length=0)
	for row in incidents:
		row.overdue = not row.notified_at and get_datetime(row.notify_by) < now_datetime()
	return {
		"controls": controls, "incidents": incidents, "checks": overview_checks(),
		"staff_mfa": bool(cint(frappe.get_system_settings("enable_two_factor_auth")) or cint(frappe.conf.lex_require_staff_mfa)),
		"client_mfa": bool(cint(frappe.conf.lex_require_client_mfa)),
		"clearance": bool(cint(frappe.conf.lex_require_clearance)),
		"clearance_pilot_count": len(frappe.conf.lex_staff_clearance_pilot_users or []),
		"devices": bool(cint(frappe.conf.lex_require_device)),
		"hardware_devices": bool(cint(frappe.conf.lex_require_hardware_device)),
		"hardware_pilot_count": len(frappe.conf.lex_staff_hardware_pilot_users or []),
		"scanner_installed": bool(shutil.which(frappe.conf.lexocrates_clamscan_path or "clamscan")),
		"blocked": frappe.db.count("File", {"custom_lex_scan_status": ["in", ["Infected", "Rejected", "Scanner Unavailable"]]}),
		"approvals": frappe.db.count("Lex AI Approval", {"revoked": 0, "valid_until": [">=", today()]}),
	}


def alert_incident_owners():
	for row in frappe.get_all("Lex Security Incident", filters={
		"status": ["!=", "Closed"], "notified_at": ["is", "not set"],
		"notify_by": ["<=", now_datetime() + timedelta(hours=4)],
	}, fields=["name", "incident_lead", "notifier"], limit_page_length=0):
		for user in {row.incident_lead, row.notifier}:
			if not frappe.db.exists("Notification Log", {"document_type": "Lex Security Incident",
				"document_name": row.name, "for_user": user, "read": 0}):
				frappe.get_doc(doctype="Notification Log", for_user=user, type="Alert",
					subject=_("Review incident notification deadline"), document_type="Lex Security Incident",
					document_name=row.name).insert(ignore_permissions=True)
