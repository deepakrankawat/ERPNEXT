import hashlib
import ssl
from types import SimpleNamespace
from unittest.mock import patch

import frappe
import pyotp
from frappe.tests.utils import FrappeTestCase
from frappe.twofactor import cache_2fa_data, confirm_otp_token, get_cached_user_pass, should_run_2fa
from frappe.utils import today
from frappe.utils.file_manager import save_file
from frappe.utils.password import encrypt
from werkzeug.exceptions import Forbidden

from lex import access_security, audit_worm_chain, file_quarantine, security
from lex.ai_gateway import require_ai_approval
from lex.pdf_watermark import _resolve_downloadable_file
from lex.test_client_portal_architecture import _make_client, _make_matter, _make_portal_user, _make_user


class TestSecurity(FrappeTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		self.addCleanup(frappe.set_user, "Administrator")

	def test_admin_challenge_bound_and_consumed(self):
		user = "Administrator"
		manager = SimpleNamespace(user=user)
		key = frappe.generate_hash(length=32)
		secret = pyotp.random_base32()
		token = pyotp.TOTP(secret).now()
		password = frappe.generate_hash(length=24)
		with patch.dict(frappe.form_dict, pwd=password, tmp_id=key), patch("frappe.twofactor.get_verification_method", return_value="OTP App"):
			cache_2fa_data(user, token, secret, key)
			self.assertEqual(get_cached_user_pass(), (user, password))
			self.assertNotEqual(frappe.cache.get(key + "_pwd"), password.encode())
		with patch.dict(frappe.conf, lex_require_staff_mfa=1), patch.dict(frappe.flags, verified_second_factor_user=None):
			self.assertTrue(should_run_2fa(user))
			self.assertFalse(confirm_otp_token(manager))
			with self.assertRaises(frappe.AuthenticationError):
				access_security.validate_sign_in(manager)
			with self.assertRaises(frappe.AuthenticationError):
				confirm_otp_token(SimpleNamespace(user="Guest"), token, key)
			with patch("frappe.twofactor.get_default", side_effect=lambda key, **kw: (
				encrypt(secret) if key.endswith("_otpsecret") else 1
			)):
				self.assertTrue(confirm_otp_token(manager, token, key))
			access_security.validate_sign_in(manager)
			with self.assertRaises(frappe.AuthenticationError):
				confirm_otp_token(manager, token, key)

	def test_client_policy_and_revoked_access(self):
		user = _make_user().name
		client = _make_client()
		member = _make_portal_user(user, client, "Client Administrator")
		frappe.db.set_value("Customer", client, "custom_lex_require_mfa", 1)
		self.assertTrue(should_run_2fa(user))
		with self.assertRaises(frappe.PermissionError):
			access_security.check_email_login(user)
		with self.assertRaises(frappe.AuthenticationError):
			access_security._check_access(user, None)
		access_security._check_access(user, user)
		frappe.db.set_value(member.doctype, member.name, "account_status", "Suspended")
		with self.assertRaises(frappe.PermissionError):
			access_security._check_access(user, user)

	def test_admin_clearance_device_and_evidence(self):
		with patch.dict(frappe.conf, lex_require_clearance=1):
			with self.assertRaises(frappe.PermissionError):
				access_security._check_access("Administrator", "Administrator")
		with patch.dict(frappe.conf, lex_require_device=1), patch("frappe.get_request_header", return_value=""):
			with self.assertRaises(frappe.PermissionError):
				access_security._check_access("Administrator", "Administrator")
		doc = frappe.get_doc("Lex Security Control", "Client isolation")
		doc.status = "Verified"
		doc.evidence = None
		with self.assertRaises(frappe.ValidationError):
			doc.save()
		self.assertEqual(len(security.overview()["controls"]), len(security.CONTROLS))

	def test_device_pilot_is_scoped_to_selected_staff(self):
		with (
			patch.dict(frappe.conf, lex_require_device=0, lex_staff_device_pilot_users=["Administrator"]),
			patch("lex.access_security._check_device") as check_device,
			patch("lex.access_security._staff", return_value=True),
			patch("lex.access_security.should_run_2fa", return_value=False),
		):
			access_security._check_access("another-staff@example.invalid", None)
			check_device.assert_not_called()
			access_security._check_access("Administrator", None)
			check_device.assert_called_once_with("Administrator")

	def test_staff_clearance_and_company_device_accept_then_revoke(self):
		staff = frappe.get_doc(
			doctype="User", email=f"device-test-{frappe.generate_hash(length=10)}@example.invalid",
			first_name="Device test", user_type="System User", enabled=1, send_welcome_email=0,
			roles=[{"role": "LPO_Analyst"}],
		).insert(ignore_permissions=True).name
		expiry = frappe.utils.add_days(today(), 7)
		employee = None
		if "hrms" in frappe.get_installed_apps():
			employee = frappe.get_doc(
				doctype="Employee", first_name="Synthetic clearance staff", status="Active",
				gender=frappe.db.get_value("Gender", {}, "name"),
				company=frappe.db.get_value("Company", {}, "name"), user_id=staff, create_user_permission=0,
				date_of_birth="1990-01-01", date_of_joining=today(),
			).insert(ignore_permissions=True).name
		clearance = frappe.get_doc(
			doctype="Lex Staff Clearance", staff_user=staff, employee=employee, status="Cleared",
			screening_ref="Synthetic HR screening", undertaking_ref="Synthetic NDA",
			training_ref="Synthetic training", screened_on=today(), signed_on=today(),
			trained_on=today(), valid_until=expiry,
		).insert()
		# This fixture represents a certificate already authenticated by the trusted proxy.
		# It tests ERPNext's fingerprint and account binding, not the proxy's PKI.
		certificate = b"Synthetic verified device certificate"
		pem = ssl.DER_cert_to_PEM_cert(certificate)
		fingerprint = hashlib.sha256(certificate).hexdigest()
		device = frappe.get_doc(
			doctype="Lex Approved Device", asset_id="test-" + frappe.generate_hash(length=12),
			staff_user=staff, fingerprint=fingerprint, valid_until=expiry,
		).insert()
		key = frappe.generate_hash(length=40)
		headers = {"X-Lex-Device-Key": key, "X-Lex-Device-Cert": pem}
		with (
			patch.dict(frappe.conf, lex_require_staff_mfa=1, lex_require_clearance=1, lex_require_device=1, lex_device_proxy_key=key),
			patch("frappe.get_request_header", side_effect=lambda name: headers.get(name)),
		):
			access_security._check_access(staff, staff)
			if employee:
				frappe.db.set_value("Employee", employee, "status", "Inactive")
				with self.assertRaises(frappe.PermissionError):
					access_security._check_access(staff, staff)
				frappe.db.set_value("Employee", employee, "status", "Active")
				access_security._check_access(staff, staff)
			headers["X-Lex-Device-Key"] = "untrusted"
			with self.assertRaises(frappe.PermissionError):
				access_security._check_access(staff, staff)
			headers["X-Lex-Device-Key"] = key
			with self.assertRaises(frappe.PermissionError):
				access_security._check_device("Administrator")
			with patch("lex.access_security.today", return_value=frappe.utils.add_days(expiry, 1)):
				with self.assertRaises(frappe.PermissionError):
					access_security._check_access(staff, staff)
			device.revoked = 1
			device.save()
			with self.assertRaises(frappe.PermissionError):
				access_security._check_access(staff, staff)
			clearance.status = "Revoked"
			clearance.save()
			with self.assertRaises(frappe.PermissionError):
				access_security._check_access(staff, staff)

	def test_security_incident_alert_and_closure(self):
		now = frappe.utils.now_datetime()
		doc = frappe.get_doc(doctype="Lex Security Incident", summary="Test deadline", severity="High", response_log="Opened test incident",
			incident_lead="Administrator", notifier="Administrator", status="Reported",
			aware_at=now, notify_by=frappe.utils.add_to_date(now, hours=1)).insert()
		security.alert_incident_owners()
		security.alert_incident_owners()
		self.assertEqual(frappe.db.count("Notification Log", {"document_name": doc.name}), 1)
		doc.status = "Closed"
		with self.assertRaises(frappe.ValidationError):
			doc.save()
		doc.reload()
		doc.status = "Closed"
		doc.resolution = "Access reviewed"
		doc.notice_record = "Simulated only"
		doc.save()
		with self.assertRaises(frappe.PermissionError):
			doc.delete()

	def test_client_mfa_flag_also_covers_new_members(self):
		user = _make_user().name
		_make_portal_user(user, _make_client(), "Client Administrator")
		with patch.dict(frappe.conf, lex_require_client_mfa=1):
			self.assertTrue(should_run_2fa(user))
			with self.assertRaises(frappe.AuthenticationError):
				access_security._check_access(user, None)

	def test_scanner_failure_and_modified_bytes_are_withheld(self):
		for status in ("Scanner Unavailable", "Infected"):
			with patch("lex.file_quarantine._run_malware_scan", return_value=(status, "ClamAV", "")):
				with self.assertRaises(frappe.ValidationError):
					file_quarantine.check_pdf("example.pdf", b"%PDF-1.4 test")
		doc = frappe._dict(is_remote_file=False, custom_lex_scan_status="Clean",
			custom_lex_checksum=hashlib.sha256(b"before").hexdigest(), get_content=lambda: b"after")
		with self.assertRaises(frappe.PermissionError):
			file_quarantine.verified_content(doc)

	def test_client_isolation_by_url_id_and_api(self):
		client = _make_client()
		matter = _make_matter(client)
		user = _make_user().name
		_make_portal_user(user, _make_client(), "Client Administrator", scope="All Client Matters")
		job = self._job(client, matter)
		with patch("lex.file_quarantine._run_malware_scan", return_value=("Clean", "ClamAV", "")):
			doc = save_file("client.txt", frappe.generate_hash(length=32).encode(), "LPO Job", job.name, is_private=1)
		self.assertTrue(file_quarantine.verified_content(doc))
		frappe.set_user(user)
		for lookup in ({"file_url": doc.file_url}, {"file_id": doc.name}):
			with self.assertRaises(Forbidden):
				_resolve_downloadable_file(**lookup)
		self.assertFalse(frappe.has_permission("LPO Job", "read", doc=job.name))
		self.assertFalse(frappe.get_list("LPO Matter", filters={"name": matter.name}))
		with self.assertRaises(frappe.PermissionError):
			security.overview()

	def _job(self, client, matter):
		return frappe.get_doc(doctype="LPO Job", job_title="Test consents", job_status="Draft",
			due_date=frappe.utils.add_days(today(), 7), job_type="Contract Review", customer=client, engagement=matter.name, ai_processing_allowed=1,
			task_description="Check written authority").insert(ignore_permissions=True)

	def test_job_approval_exact_scope_and_revocation(self):
		client = _make_client()
		job = self._job(client, _make_matter(client))
		args = (client, job.name, "OpenAI", "Job Legal Copilot")
		with self.assertRaises(frappe.PermissionError):
			require_ai_approval(*args)
		doc = frappe.get_doc(doctype="Lex AI Approval", client=client, job=job.name, provider=args[2],
			use_case=args[3], no_training=1, approved_on=today(), valid_until=today(), evidence="Approval A",
			authorized_by="Signatory", location="Test", retention="None", terms_reference="Test contract").insert()
		self.assertEqual(require_ai_approval(*args), doc.name)
		for other in [(_make_client(), job.name, args[2], args[3]), (client, job.name, "Anthropic", args[3]),
			(client, job.name, args[2], "Matter Job AI Review")]:
			with self.assertRaises(frappe.PermissionError):
				require_ai_approval(*other)
		doc.revoked = 1
		doc.revocation_reason = "Withdrawn"
		doc.save()
		with self.assertRaises(frappe.PermissionError):
			require_ai_approval(*args)

	def test_automated_checks_alert_once_and_report_stale_backup(self):
		from lex import security_monitor as monitor
		with (
			patch.object(monitor, "_audit", return_value=("Failed", "Audit mismatch")),
			patch.object(monitor, "_scanner", return_value=("Passed", "Current")),
			patch.object(monitor, "_reviewers", return_value=["Administrator"]),
		):
			monitor.record_backup_result(snapshot="0123abcd")
			stale = frappe.utils.add_days(frappe.utils.now_datetime(), -2)
			frappe.db.set_value(monitor.DOCTYPE, monitor.BACKUP, "checked_at", stale)
			monitor.run_scheduled_checks()
			monitor.run_scheduled_checks()
		result = {row["name"]: row for row in monitor.overview_checks()}
		self.assertEqual(result[monitor.AUDIT]["status"], "Failed")
		self.assertEqual(result[monitor.BACKUP]["status"], "Stale")
		self.assertEqual(result[monitor.SCANNER]["status"], "Passed")
		for name in (monitor.AUDIT, monitor.BACKUP):
			self.assertEqual(frappe.db.count("Notification Log", {"document_type": monitor.DOCTYPE, "document_name": name}), 1)
		monitor.record_backup_result(snapshot="0123abcd")
		self.assertEqual(monitor._result(monitor.BACKUP).status, "Passed")
		doc = frappe.get_doc(monitor.DOCTYPE, monitor.BACKUP)
		doc.detail = "Manual override"
		with self.assertRaises(frappe.PermissionError):
			doc.save()

	def test_backup_check_rejects_portal_users_and_invalid_snapshots(self):
		from lex import security_monitor as monitor
		with self.assertRaises(frappe.ValidationError):
			monitor.record_backup_result(snapshot="non-snapshot text")
		user = _make_user().name
		_make_portal_user(user, _make_client(), "Client Administrator")
		frappe.set_user(user)
		with self.assertRaises(frappe.PermissionError):
			monitor.record_backup_result(snapshot="0123abcd")

	def test_audit_chain_survives_clock_change(self):
		from lex.portal_audit import create_portal_audit_event
		client = _make_client()
		first = create_portal_audit_event(client=client, action="First")
		yesterday = frappe.utils.add_days(frappe.utils.now_datetime(), -1)
		with patch("frappe.utils.now_datetime", return_value=yesterday):
			second = create_portal_audit_event(client=client, action="Clock changed")
		self.assertLess(second.event_timestamp, first.event_timestamp)
		self.assertTrue(audit_worm_chain.verify_audit_trail_integrity(client)["verified"])

	def test_migration_does_not_rewrite_history(self):
		from lex.portal_audit import create_portal_audit_event
		client = _make_client()
		create_portal_audit_event(client=client, action="Test event")
		self.assertTrue(audit_worm_chain.verify_audit_trail_integrity(client)["verified"])
		frappe.db.set_value("Lexocrates Portal Audit Event", {"client": client}, "action", "Changed")
		audit_worm_chain.backfill_audit_hash_chain()
		self.assertFalse(audit_worm_chain.verify_audit_trail_integrity(client)["verified"])
