from __future__ import annotations

import hashlib
from pathlib import Path
from unittest.mock import patch

import frappe
from frappe.client import get as get_client_document
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, now_datetime
from frappe.utils.file_manager import save_file
from frappe.utils.password import check_password, update_password
from werkzeug.exceptions import Forbidden

from lex import chat_automation, client_portal, persona_workspaces, portal_management, work_intake
from lex.audit_worm_chain import verify_audit_trail_integrity
from lex.client_access import get_linked_client_ids, has_matter_access, require_client_administrator
from lex.lexpack import _country_currency_for_client
from lex.lex.doctype.lexocrates_wallet_transaction.lexocrates_wallet_transaction import (
	_post_transaction,
	reverse_transaction,
)
from lex.portal_audit import create_portal_audit_event
from lex.pdf_watermark import _resolve_downloadable_file
from lex.file_quarantine import release_internally_generated_file


STRONG_TEST_PASSWORD = "Correct-Harbor-Legal-Portal-2026!"


def _research_intake(**values):
	from lex.lex.doctype.master_service_level_agreement import master_service_level_agreement as sla
	from lex.client_access import get_portal_user

	master = sla.get_or_create_pending_master_sla(get_portal_user().client)
	sla.accept(master.name, "Test Client", "Partner", **dict.fromkeys(sla.ACK_FIELDS, 1))
	return work_intake.create_work_intake(
		legal_questions="What law applies?", factual_background="Contract renewal",
		deliverable_format="Short Research Note", citation_style="McGill Guide",
		instructing_contact_name="Test Client", instructing_contact_role="Partner",
		instructing_contact_email=frappe.session.user, data_handling_restrictions="No additional restrictions",
		**values,
	)


class TestClientPortalArchitecture(FrappeTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		persona_workspaces.ensure_persona_roles()
		self.previous_in_test = getattr(frappe.flags, "in_test", False)
		frappe.flags.in_test = True

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.flags.in_test = self.previous_in_test

	def test_active_client_schema_and_website_roles_are_installed(self):
		for doctype in (
			"Lexocrates Portal User",
			"Lexocrates Client Department",
			"Lexocrates Matter Authorization",
			"Lexocrates Portal Invitation",
			"Lexocrates Client Registration",
			"Lexocrates Client Wallet",
			"Lexocrates Wallet Transaction",
			"Lexocrates Payment Adjustment",
			"Lexocrates Portal Audit Event",
			"LPO Matter",
			"LPO Job",
		):
			self.assertTrue(frappe.db.exists("DocType", doctype), doctype)
		for role in (
			"Lexocrates Client",
			"Lexocrates Client Administrator",
			"Lexocrates Partner General Counsel",
			"Lexocrates Legal User",
			"Lexocrates Operations User",
			"Lexocrates Finance User",
			"Lexocrates Procurement User",
			"Lexocrates Compliance User",
			"Lexocrates Read Only User",
		):
			self.assertTrue(frappe.db.exists("Role", role), role)
			self.assertFalse(frappe.db.get_value("Role", role, "desk_access"), role)

	def test_client_portal_is_light_only_and_has_mobile_breakpoints(self):
		app_path = Path(frappe.get_app_path("lex"))
		template = (app_path / "www" / "client-portal.html").read_text(encoding="utf-8")
		script = (app_path / "public" / "js" / "client_portal.js").read_text(encoding="utf-8")
		styles = (app_path / "public" / "css" / "client_portal.css").read_text(encoding="utf-8")

		self.assertIn('setAttribute("data-theme", "light")', template)
		self.assertIn('setAttribute("data-theme", "light")', script)
		self.assertIn('localStorage.removeItem("lexocrates-portal-theme")', template)
		self.assertNotIn("data-theme-toggle", script)
		self.assertNotIn("prefers-color-scheme: dark", styles)
		self.assertNotIn('data-theme="dark"', styles)
		self.assertIn("@media (max-width: 640px)", styles)
		self.assertIn("@media (max-width: 480px)", styles)
		self.assertIn("100dvh", styles)
		self.assertIn(".lex-wizard-step.is-active", styles)
		self.assertIn("background: var(--lex-primary-soft)", styles)
		self.assertIn("client_portal.css?v=20261111-1", template)

	def test_client_portal_has_standard_intake_without_quick_estimate_button(self):
		app_path = Path(frappe.get_app_path("lex"))
		script = (app_path / "public" / "js" / "client_portal.js").read_text(encoding="utf-8")

		self.assertIn('"lex-new-intake"', script)
		self.assertNotIn('sectionHeader("Submit New Work"', script)
		self.assertNotIn('id="lex-navbar-page-title"', script)
		self.assertNotIn('<div><h2>${brandedText(title)}</h2>', script)
		self.assertNotIn('data-intake-workflow="quick"', script)
		self.assertNotIn('>Quick PDF Estimate</button>', script)
		self.assertIn('data-matter-mode', script)
		self.assertIn('data-next-intake-step', script)
		self.assertIn('lex.work_intake.create_work_intake', script)
		self.assertIn('accept=".pdf,application/pdf"', script)
		self.assertIn('{ value: "Document Review", label: "eDiscovery & Document Review" }', script)
		self.assertIn('{ value: "Other", label: "Legal Operations Support" }', script)
		self.assertNotIn('formCard("Standard Matter &amp; Work Intake"', script)
		self.assertNotIn('card("LexPack<sup', script)
		self.assertIn('formCard("Create a Job"', script)
		self.assertIn('<h4>Parties and dispute details</h4>', script)
		self.assertNotIn('<summary>Add parties or dispute details', script)
		self.assertIn('<h4>Delivery preferences</h4>', script)
		self.assertIn('name="requested_delivery_date" type="datetime-local" required', script)
		self.assertIn('<small>Delivery deadline</small>', script)
		self.assertNotIn('hours after confirmation', script)
		self.assertNotIn('<summary>Add delivery preferences', script)
		self.assertIn('Create Draft Job', script)
		self.assertIn('>Job</span>', script)
		self.assertIn('>Payment</span>', script)
		template = (app_path / "www" / "client-portal.html").read_text(encoding="utf-8")
		self.assertIn('client_portal.js?v=20261111-1', template)
		self.assertNotIn("An internal compliance record is retained.", script)

	def test_requested_delivery_date_is_the_operational_deadline(self):
		requested = add_days(now_datetime(), 3).replace(microsecond=0)
		doc = frappe._dict({
			"requested_delivery_date": requested,
			"delivery_timeline_hours": 1,
			"service_type": "Legal Research",
		})
		self.assertEqual(work_intake._delivery_deadline(doc, start=now_datetime()), requested)

	def test_account_creation_recovery_preserves_core_child_account_fields(self):
		app_path = Path(frappe.get_app_path("lex"))
		install = (app_path / "install.py").read_text(encoding="utf-8")
		script = (app_path / "public" / "js" / "account_form_recovery.js").read_text(encoding="utf-8")
		tree_script = (app_path / "public" / "js" / "account_tree_recovery.js").read_text(encoding="utf-8")
		hooks = (app_path / "hooks.py").read_text(encoding="utf-8")

		self.assertIn("def ensure_account_creation_form_fields", install)
		self.assertIn('"account_name", "parent_account"', install)
		self.assertIn('("hidden", "depends_on", "read_only")', install)
		self.assertIn("ensure_account_creation_form_fields()", install)
		self.assertIn('"lex.install.ensure_account_creation_form_fields"', hooks)
		self.assertIn('"Account": "public/js/account_form_recovery.js"', hooks)
		self.assertIn('"Account": "public/js/account_tree_recovery.js"', hooks)
		self.assertIn('frm.toggle_display("account_name", true)', script)
		self.assertIn('frm.toggle_display("parent_account", true)', script)
		self.assertIn('frm.toggle_enable("account_name", true)', script)
		self.assertIn('field.fieldname === "account_name"', tree_script)
		self.assertIn("accountName.hidden = 0", tree_script)
		self.assertIn("accountName.reqd = 1", tree_script)

	def test_quick_lextimator_saves_before_payment_and_checkout_is_live(self):
		app_path = Path(frappe.get_app_path("lex"))
		estimator = (app_path / "instant_estimator.py").read_text(encoding="utf-8")
		intake = (app_path / "work_intake.py").read_text(encoding="utf-8")

		self.assertIn("def _find_saved_quick_estimate", estimator)
		self.assertIn("hashlib.sha256(pdf_bytes).hexdigest()", estimator)
		self.assertNotIn("def _prepare_razorpay_checkout", estimator)
		self.assertIn('"is_live_order": True', intake)
		self.assertIn('doc.funding_status == "Payment Pending"', intake)
		self.assertIn("_pending_razorpay_order_is_reusable", intake)
		self.assertIn('"id provided does not exist"', intake)
		self.assertIn("class _accounting_service_writes", intake)
		self.assertGreaterEqual(intake.count("with _accounting_service_writes():"), 2)

	def test_login_page_is_light_only(self):
		app_path = Path(frappe.get_app_path("lex"))
		template = (app_path / "www" / "login.html").read_text(encoding="utf-8")
		enhancer = (app_path / "public" / "js" / "lexocrates_login_enhance.js").read_text(
			encoding="utf-8"
		)

		self.assertIn('setAttribute("data-theme", "light")', template)
		self.assertNotIn('data-theme="dark"', template)
		self.assertIn("enforceLoginLightTheme", enhancer)
		self.assertIn("attributeFilter: ['data-theme']", enhancer)

	def test_client_login_page_is_light_only_and_dedicated(self):
		app_path = Path(frappe.get_app_path("lex"))
		template = (app_path / "www" / "client-login.html").read_text(encoding="utf-8")
		controller = (app_path / "www" / "client_login.py").read_text(encoding="utf-8")

		self.assertIn('setAttribute("data-theme", "light")', template)
		self.assertNotIn('data-theme="dark"', template)
		self.assertIn("lex.portal_management.client_login", template)
		self.assertIn("lex.portal_management.send_client_email_login_link", template)
		self.assertIn("Password Sign In", template)
		self.assertIn("Email Magic Link", template)
		self.assertIn('href="/forgot-password"', template)
		self.assertIn("/client-registration", template)
		self.assertNotIn('href="/login"', template)
		self.assertNotIn("tab-system", template)
		self.assertIn("{% block navbar %}{% endblock %}", template)
		self.assertIn("{% block footer %}{% endblock %}", template)
		self.assertIn("Lexocrates Client Portal Login", controller)
		self.assertIn("lexocrates-logo-dark.svg", template)
		self.assertNotIn("lexocrates-mark-dark.png", template)
		self.assertNotIn("<span>Lexocrates</span>", template)

	def test_password_reset_page_uses_frappe_rate_limited_reset_service(self):
		app_path = Path(frappe.get_app_path("lex"))
		page = (app_path / "www" / "forgot-password.html").read_text(encoding="utf-8")

		self.assertIn('method: "frappe.core.doctype.user.user.reset_password"', page)
		self.assertIn("If an active account matches", page)
		self.assertIn('href="/client-login"', page)
		self.assertIn('href="/login"', page)

	def test_security_email_uses_immediate_high_priority_delivery(self):
		with patch("lex.portal_management.frappe.sendmail") as sendmail:
			portal_management._send_security_email_now(
				recipient="client@example.invalid",
				subject="Secure login",
				message="One-time link",
			)

		kwargs = sendmail.call_args.kwargs
		self.assertFalse(kwargs["delayed"])
		self.assertEqual(kwargs["send_priority"], 1)
		self.assertEqual(kwargs["x_priority"], 1)
		self.assertFalse(kwargs["add_unsubscribe_link"])
		self.assertTrue(kwargs["redact_message_after_send"])

	def test_auth_email_links_use_the_production_engine_origin(self):
		url = portal_management._public_portal_url("/login-link?token=test-token")
		self.assertEqual(
			url,
			"https://engine.lexocrates.com/login-link?token=test-token",
		)

	def test_client_login_endpoint_rejects_staff_user(self):
		staff_email = f"staff-{frappe.generate_hash(length=8).lower()}@example.invalid"
		staff = frappe.get_doc({
			"doctype": "User",
			"email": staff_email,
			"first_name": "Staff",
			"last_name": "Member",
			"enabled": 1,
			"user_type": "System User",
			"send_welcome_email": 0,
			"roles": [{"role": "System Manager"}],
		}).insert(ignore_permissions=True)
		update_password(staff.name, STRONG_TEST_PASSWORD)

		with self.assertRaises(frappe.PermissionError) as ctx:
			portal_management.client_login(staff_email, STRONG_TEST_PASSWORD)
		self.assertIn("Staff accounts cannot sign in here", str(ctx.exception))

	def test_client_login_endpoint_rejects_user_without_active_portal_profile(self):
		user = _make_user()
		update_password(user.name, STRONG_TEST_PASSWORD)

		# Website User without portal profile
		with self.assertRaises(frappe.PermissionError) as ctx:
			portal_management.client_login(user.name, STRONG_TEST_PASSWORD)
		self.assertIn("No active Lexocrates Client profile", str(ctx.exception))

		# Portal User with Suspended/Locked status
		client = _make_client()
		portal_user = _make_portal_user(user.name, client, "Legal User")
		portal_user.account_status = "Locked"
		portal_user.deactivation_reason = "Security review"
		portal_user.save(ignore_permissions=True)

		with self.assertRaises(frappe.PermissionError) as ctx:
			portal_management.client_login(user.name, STRONG_TEST_PASSWORD)
		self.assertIn("disabled", str(ctx.exception))

	def test_client_login_endpoint_authenticates_valid_client(self):
		client = _make_client()
		user = _make_user()
		_make_portal_user(user.name, client, "Client Administrator")
		update_password(user.name, STRONG_TEST_PASSWORD)

		res = portal_management.client_login(
			user.name,
			STRONG_TEST_PASSWORD,
			redirect_to="/app/private-route",
		)
		self.assertEqual(res["status"], "success")
		self.assertEqual(res["user"], user.name)
		self.assertEqual(res["client"], client)
		self.assertEqual(res["redirect"], "/client-portal")

	def test_staff_login_surface_rejects_website_user(self):
		client = _make_client()
		user = _make_user()
		_make_portal_user(user.name, client, "Legal User")
		frappe.local.form_dict["lex_login_surface"] = "staff"
		try:
			with self.assertRaises(frappe.PermissionError):
				portal_management.validate_login_surface(frappe._dict(user=user.name))
		finally:
			frappe.local.form_dict.pop("lex_login_surface", None)

	def test_client_email_login_link_rejects_staff(self):
		staff_email = f"staff2-{frappe.generate_hash(length=8).lower()}@example.invalid"
		frappe.get_doc({
			"doctype": "User",
			"email": staff_email,
			"first_name": "Staff2",
			"last_name": "Member",
			"enabled": 1,
			"user_type": "System User",
			"send_welcome_email": 0,
			"roles": [{"role": "System Manager"}],
		}).insert(ignore_permissions=True)

		with self.assertRaises(frappe.PermissionError):
			portal_management.send_client_email_login_link(staff_email)

	def test_client_email_login_link_is_single_use(self):
		client = _make_client()
		user = _make_user()
		_make_portal_user(user.name, client, "Legal User")
		result = portal_management.send_client_email_login_link(
			user.name,
			redirect_to="/app",
		)
		self.assertEqual(result["expires_in_minutes"], 30)

		verified = portal_management.verify_email_login_token(result["test_token"])
		self.assertEqual(verified["user"], user.name)
		self.assertEqual(verified["redirect"], "/client-portal")
		dashboard = client_portal.get_portal_dashboard()
		self.assertEqual(dashboard["profile"]["email"], user.name)
		with self.assertRaises(frappe.PermissionError):
			portal_management.verify_email_login_token(result["test_token"])

	def test_client_dashboard_stays_available_when_an_optional_section_fails(self):
		client = _make_client()
		user = _make_user()
		_make_portal_user(user.name, client, "Legal User")
		frappe.set_user(user.name)

		with patch("lex.work_intake.portal_intakes", side_effect=RuntimeError("simulated optional data failure")):
			dashboard = client_portal.get_portal_dashboard()

		self.assertEqual(dashboard["profile"]["email"], user.name)
		self.assertEqual(dashboard["intakes"], [])

	def test_client_portal_guest_redirects_to_client_login(self):
		from lex.www import client_portal as cp_www
		frappe.set_user("Guest")
		frappe.local.flags.redirect_location = None
		ctx = frappe._dict()
		with self.assertRaises(frappe.Redirect):
			cp_www.get_context(ctx)
		self.assertEqual(frappe.local.flags.redirect_location, "/client-login?redirect-to=/client-portal")

	def test_client_registration_page_is_light_only(self):
		app_path = Path(frappe.get_app_path("lex"))
		template = (app_path / "www" / "client-registration.html").read_text(encoding="utf-8")
		script = (app_path / "public" / "js" / "client_registration.js").read_text(encoding="utf-8")

		self.assertIn('setAttribute("data-theme", "light")', template)
		self.assertIn('root.style.colorScheme = "light"', template)
		self.assertIn('attributeFilter: ["data-theme"]', template)
		self.assertIn("Verify Email & Create Password", script)
		self.assertIn("password: verifyForm.password.value", script)
		self.assertIn('class="lex-registration-submit-row"', template)
		self.assertGreater(template.index("lex-registration-submit-row"), template.index('id="billing-details"'))

	def test_verified_registration_creates_login_ready_company_admin_and_wallet(self):
		country = frappe.db.get_value("Country", {}, "name")
		suffix = frappe.generate_hash(length=8).lower()
		email = f"registration-{suffix}@example.invalid"
		request = portal_management.request_client_registration(
			organization_name=f"Registration Organization {suffix}",
			organization_type="Law Firm",
			country=country,
			website="Example.COM/",
			primary_user_name="Registration Administrator",
			designation="Managing Partner",
			email=email,
			billing_currency=frappe.db.get_default("currency") or "INR",
		)
		frappe.set_user("Guest")
		result = portal_management.verify_client_registration(request["test_token"], STRONG_TEST_PASSWORD)
		client = frappe.get_doc("Customer", result["client"])
		portal_user = frappe.get_doc("Lexocrates Portal User", result["portal_user"])
		user = frappe.get_doc("User", email)
		self.assertEqual(client.customer_type, "Company")
		self.assertEqual(client.website, "https://example.com")
		self.assertEqual(portal_user.client, client.name)
		self.assertEqual(portal_user.portal_role, "Client Administrator")
		self.assertEqual(user.user_type, "Website User")
		self.assertEqual(check_password(email, STRONG_TEST_PASSWORD), email)
		self.assertTrue(result["verified"])
		self.assertTrue(result["activated"])
		self.assertEqual(result["redirect"], "/client-portal")
		registration = frappe.get_doc("Lexocrates Client Registration", result["registration"])
		self.assertEqual(registration.kyc_status, "Not Required")
		self.assertEqual(registration.conflict_check_status, "Not Required")
		self.assertEqual(registration.sanctions_check_status, "Not Required")
		self.assertEqual(registration.commercial_approval_status, "Not Required")
		self.assertTrue(frappe.db.exists("Lexocrates Client Wallet", {"client": client.name}))
		with self.assertRaises(frappe.PermissionError):
			portal_management.verify_client_registration(request["test_token"], STRONG_TEST_PASSWORD)

	def test_client_registration_website_url_requires_valid_https_domain(self):
		country = frappe.db.get_value("Country", {}, "name")
		suffix = frappe.generate_hash(length=8).lower()
		with self.assertRaises(frappe.ValidationError):
			portal_management.request_client_registration(
				organization_name=f"Bad Website Registration {suffix}",
				organization_type="Law Firm",
				country=country,
				website="javascript:alert(1)",
				primary_user_name="Registration Administrator",
				designation="Managing Partner",
				email=f"bad-website-{suffix}@example.invalid",
				billing_currency=frappe.db.get_default("currency") or "INR",
			)

	def test_client_administrator_invites_user_to_same_client(self):
		client = _make_client()
		admin_user = _make_user()
		_make_portal_user(admin_user.name, client, "Client Administrator")
		frappe.set_user(admin_user.name)
		invitee_email = f"invitee-{frappe.generate_hash(length=8).lower()}@example.invalid"
		invitation = portal_management.invite_portal_user(
			invitee_name="Finance Invitee",
			invitee_email=invitee_email,
			portal_role="Finance User",
			designation="Accounts Manager",
		)
		frappe.set_user("Guest")
		accepted = portal_management.accept_portal_invitation(
			invitation["test_token"], STRONG_TEST_PASSWORD
		)
		invitee = frappe.get_doc("Lexocrates Portal User", accepted["portal_user"])
		self.assertEqual(invitee.client, client)
		self.assertEqual(invitee.portal_role, "Finance User")
		self.assertEqual(invitee.matter_access_scope, "No Matter Access")
		self.assertTrue(invitee.billing_access)
		self.assertTrue(invitee.lexpack_view_access)
		self.assertFalse(invitee.can_upload_documents)

	def test_portal_starts_scoped_matter_and_draft_job_before_funding(self):
		client = _make_client()
		user = _make_user()
		_make_portal_user(user.name, client, "Client Administrator")
		frappe.set_user(user.name)
		result = _research_intake(
			intake_title="Workspace Matter",
			service_type="Legal Research",
			jurisdiction="India",
			priority="Medium",
			expected_outcome="Prepare a cited research note.",
			preliminary_details="Research the requested issue.",
		)
		intake = frappe.get_doc("Lexocrates Work Intake", result["name"])
		self.assertEqual(intake.client, client)
		self.assertEqual(intake.status, "SLA Pending")
		self.assertTrue(intake.matter)
		self.assertTrue(intake.job)
		self.assertEqual(frappe.db.get_value("LPO Matter", intake.matter, "billing_method"), "Job Based")
		self.assertEqual(frappe.db.get_value("LPO Matter", intake.matter, "status"), "Active")
		self.assertEqual(frappe.db.get_value("LPO Job", intake.job, "job_status"), "Draft")
		self.assertEqual(intake.detailed_instructions, intake.preliminary_details)

	def test_client_soft_deletes_unpaid_job_without_removing_records(self):
		client = _make_client()
		user = _make_user()
		portal_user = _make_portal_user(user.name, client, "Client Administrator")
		frappe.set_user(user.name)
		created = _research_intake(
			intake_title="Client cancellable Job",
			service_type="Legal Research",
			jurisdiction="Canada",
			priority="Medium",
			expected_outcome="Prepare a retained cancellation test record.",
			preliminary_details="Research this issue before any payment is initiated.",
		)

		result = work_intake.cancel_work_intake(created["name"])
		self.assertTrue(result["deleted"])
		self.assertFalse(result["duplicate"])
		self.assertTrue(frappe.db.exists("Lexocrates Work Intake", created["name"]))
		self.assertTrue(frappe.db.exists("LPO Job", created["job"]))
		self.assertEqual(frappe.db.get_value("Lexocrates Work Intake", created["name"], "status"), "Cancelled")
		self.assertEqual(frappe.db.get_value("Lexocrates Work Intake", created["name"], "funding_status"), "Cancelled")
		self.assertEqual(frappe.db.get_value("LPO Job", created["job"], "job_status"), "Cancelled")
		self.assertEqual(frappe.db.get_value("LPO Job", created["job"], "funding_status"), "Cancelled")
		self.assertTrue(frappe.db.exists("Lexocrates Portal Audit Event", {
			"portal_user": portal_user.name,
			"action": "Client Job Soft Deleted",
			"object_type": "LPO Job",
			"object_id": created["job"],
		}))
		self.assertNotIn(created["name"], {item.name for item in work_intake.portal_intakes()})
		dashboard = client_portal.get_portal_dashboard()
		self.assertNotIn(created["job"], {item.name for item in dashboard["jobs"]})
		self.assertNotIn(created["name"], {item.object_id for item in dashboard["audit_events"]})
		self.assertNotIn(created["job"], {item.object_id for item in dashboard["audit_events"]})
		frappe.db.set_value("Lexocrates Portal User", portal_user.name, "report_access", "All Client Reports")
		report = client_portal.generate_portal_report("Portal Audit Report")
		self.assertNotIn("Client Work Intake Soft Deleted", {item.action for item in report["rows"]})
		self.assertNotIn("Client Job Soft Deleted", {item.action for item in report["rows"]})

		duplicate = work_intake.cancel_work_intake(created["name"])
		self.assertTrue(duplicate["duplicate"])

		matter_title = frappe.db.get_value("LPO Matter", created["matter"], "matter_title")
		matter_result = client_portal.delete_matter(created["matter"])
		self.assertTrue(matter_result["deleted"])
		self.assertTrue(frappe.db.exists("LPO Matter", created["matter"]))
		self.assertEqual(frappe.db.get_value("LPO Matter", created["matter"], "status"), "Closed")
		self.assertEqual(frappe.db.get_value("LPO Matter", created["matter"], "client_deleted"), 1)
		dashboard = client_portal.get_portal_dashboard()
		self.assertNotIn(created["matter"], {item.name for item in dashboard["matters"]})
		self.assertNotIn(created["matter"], {item.object_id for item in dashboard["audit_events"]})
		matter_report = client_portal.generate_portal_report("Matter Status Report")
		self.assertNotIn(matter_title, {item.matter_title for item in matter_report["rows"]})

		matter_duplicate = client_portal.delete_matter(created["matter"])
		self.assertTrue(matter_duplicate["duplicate"])

	def test_client_cannot_delete_matter_with_non_cancelled_job(self):
		client = _make_client()
		user = _make_user()
		_make_portal_user(user.name, client, "Client Administrator")
		frappe.set_user(user.name)
		created = _research_intake(
			intake_title="Matter deletion guard",
			service_type="Legal Research",
			jurisdiction="India",
			priority="Medium",
			expected_outcome="Keep a Matter visible while it contains an open Job.",
			preliminary_details="This open Draft Job must prevent Matter deletion.",
		)

		with self.assertRaises(frappe.PermissionError):
			client_portal.delete_matter(created["matter"])
		self.assertFalse(frappe.db.get_value("LPO Matter", created["matter"], "client_deleted"))

	def test_client_can_soft_delete_funding_pending_job_before_payment(self):
		client = _make_client()
		user = _make_user()
		_make_portal_user(user.name, client, "Client Administrator")
		frappe.set_user(user.name)
		created = _research_intake(
			intake_title="Payment-started Job",
			service_type="Legal Research",
			jurisdiction="Canada",
			priority="Medium",
			expected_outcome="Confirm cancellation is blocked.",
			preliminary_details="This Draft Job simulates a payment already being prepared.",
		)
		frappe.db.set_value("Lexocrates Work Intake", created["name"], {
			"status": "Funding Pending",
			"funding_status": "Payment Pending",
			"razorpay_order_id": "order_unpaid_delete_test",
		})
		frappe.db.set_value("LPO Job", created["job"], "funding_status", "Payment Pending")
		with patch("lex.work_intake._pending_gateway_order_has_payment", return_value=False):
			result = work_intake.cancel_work_intake(created["name"])
		self.assertTrue(result["deleted"])
		self.assertEqual(frappe.db.get_value("LPO Job", created["job"], "job_status"), "Cancelled")

	def test_client_cannot_soft_delete_after_payment_is_received(self):
		client = _make_client()
		user = _make_user()
		_make_portal_user(user.name, client, "Client Administrator")
		frappe.set_user(user.name)
		created = _research_intake(
			intake_title="Payment-received Job",
			service_type="Legal Research",
			jurisdiction="Canada",
			priority="Medium",
			expected_outcome="Confirm cancellation is blocked after payment.",
			preliminary_details="This Draft Job simulates a received payment.",
		)
		frappe.db.set_value("Lexocrates Work Intake", created["name"], {
			"status": "Funding Pending",
			"funding_status": "Payment Pending",
			"razorpay_order_id": "order_paid_delete_test",
			"razorpay_payment_id": "pay_delete_test",
		})
		with self.assertRaises(frappe.PermissionError):
			work_intake.cancel_work_intake(created["name"])

	def test_matter_access_and_cross_client_isolation(self):
		client_a = _make_client()
		client_b = _make_client()
		user_a = _make_user()
		user_b = _make_user()
		portal_a = _make_portal_user(user_a.name, client_a, "Legal User")
		_make_portal_user(user_b.name, client_b, "Legal User")
		matter_a = _make_matter(client_a)
		matter_b = _make_matter(client_b)
		matter_a.append("authorized_portal_users", _authorization(portal_a))
		matter_a.save(ignore_permissions=True)

		self.assertTrue(has_matter_access(matter_a.name, "view", user_a.name))
		self.assertFalse(has_matter_access(matter_b.name, "view", user_a.name))
		frappe.set_user(user_a.name)
		self.assertEqual(get_linked_client_ids(), (client_a,))
		visible = set(frappe.get_list("LPO Matter", pluck="name"))
		self.assertIn(matter_a.name, visible)
		self.assertNotIn(matter_b.name, visible)

	def test_wallet_ledger_is_idempotent_and_immutable(self):
		client = _make_client()
		currency = _country_currency_for_client(client)
		key = f"purchase-{frappe.generate_hash(length=10)}"
		purchase = _post_transaction(
			client=client, transaction_type="Purchase", legal_capacity_amount=100, currency=currency, idempotency_key=key
		)
		duplicate = _post_transaction(
			client=client, transaction_type="Purchase", legal_capacity_amount=100, currency=currency, idempotency_key=key
		)
		_post_transaction(client=client, transaction_type="Reservation", legal_capacity_amount=40, currency=currency)
		_post_transaction(client=client, transaction_type="Reserved Consumption", legal_capacity_amount=15, currency=currency)
		_post_transaction(client=client, transaction_type="Release", legal_capacity_amount=25, currency=currency)
		wallet = frappe.get_doc(
			"Lexocrates Client Wallet",
			frappe.db.get_value("Lexocrates Client Wallet", {"client": client}, "name"),
		)
		self.assertEqual(purchase.name, duplicate.name)
		self.assertEqual(wallet.current_balance, 85)
		self.assertEqual(wallet.reserved_balance, 0)
		self.assertEqual(wallet.total_purchased, 100)
		self.assertEqual(wallet.total_consumed, 15)
		credit = _post_transaction(client=client, transaction_type="Adjustment Credit", legal_capacity_amount=10, currency=currency)
		reversal = reverse_transaction(credit.name, "Correction reversed", f"reverse-{key}")
		wallet.reload()
		self.assertEqual(reversal["reversal_of"], credit.name)
		self.assertEqual(wallet.total_purchased, 100)
		self.assertEqual(wallet.current_balance, 85)
		with self.assertRaises(frappe.ValidationError):
			reverse_transaction(credit.name, "Second reversal", f"reverse-duplicate-{key}")
		purchase.points = 99
		with self.assertRaises(frappe.PermissionError):
			purchase.save(ignore_permissions=True)
		with self.assertRaises(frappe.PermissionError):
			purchase.delete(ignore_permissions=True)

	def test_deactivation_disables_login_and_preserves_audit(self):
		client = _make_client()
		first_user = _make_user()
		second_user = _make_user()
		_make_portal_user(first_user.name, client, "Client Administrator")
		second = _make_portal_user(second_user.name, client, "Legal User")
		frappe.set_user(first_user.name)
		portal_management.deactivate_portal_user(second.name, "No longer employed")
		self.assertFalse(frappe.db.get_value("User", second_user.name, "enabled"))
		self.assertEqual(
			frappe.db.get_value("Lexocrates Portal User", second.name, "account_status"),
			"Disabled",
		)
		self.assertTrue(
			frappe.db.exists("Lexocrates Portal Audit Event", {"portal_user": second.name})
		)

	def test_timed_lock_and_delegated_administration(self):
		client = _make_client()
		admin_user = _make_user()
		delegate_user = _make_user()
		_make_portal_user(admin_user.name, client, "Client Administrator")
		delegate = _make_portal_user(delegate_user.name, client, "Legal User")
		frappe.set_user(admin_user.name)
		portal_management.grant_temporary_client_administrator(
			delegate.name, add_days(now_datetime(), 1), "Vacation coverage"
		)
		frappe.set_user(delegate_user.name)
		self.assertEqual(require_client_administrator().name, delegate.name)
		frappe.set_user(admin_user.name)
		portal_management.deactivate_portal_user(
			delegate.name, "Repeated failed authentication", "Locked", add_days(now_datetime(), 1)
		)
		self.assertFalse(frappe.db.get_value("User", delegate_user.name, "enabled"))
		self.assertEqual(frappe.db.get_value("Lexocrates Portal User", delegate.name, "account_status"), "Locked")

	def test_audit_hash_chain_detects_tampering(self):
		client = _make_client()
		event = create_portal_audit_event(
			client=client,
			action="Compliance Hash Test",
			object_type="Customer",
			object_id=client,
			new_value={"control": "passed"},
		)
		self.assertTrue(verify_audit_trail_integrity(client)["verified"])
		frappe.db.set_value(
			"Lexocrates Portal Audit Event", event.name, "details", "tampered", update_modified=False
		)
		result = verify_audit_trail_integrity(client)
		self.assertFalse(result["verified"])
		self.assertIn(event.name, result["tampered_events"])

	def test_portal_navigation_is_capability_scoped(self):
		client = _make_client()
		finance_user = _make_user()
		legal_user = _make_user()
		_make_portal_user(finance_user.name, client, "Finance User")
		_make_portal_user(legal_user.name, client, "Legal User")
		frappe.set_user(finance_user.name)
		finance_navigation = {
			item["label"] for item in client_portal.get_portal_dashboard()["navigation"]
		}
		self.assertIn("Billing", finance_navigation)
		self.assertIn("LexPack", finance_navigation)
		self.assertNotIn("My Matters", finance_navigation)
		frappe.set_user(legal_user.name)
		legal_navigation = {
			item["label"] for item in client_portal.get_portal_dashboard()["navigation"]
		}
		self.assertIn("My Matters", legal_navigation)
		self.assertIn("Documents", legal_navigation)
		self.assertNotIn("Billing", legal_navigation)

	def test_final_job_document_unlocks_only_after_completion(self):
		client = _make_client()
		user = _make_user()
		portal_user = _make_portal_user(user.name, client, "Legal User")
		matter = _make_matter(client)
		matter.append("authorized_portal_users", _authorization(portal_user))
		matter.save(ignore_permissions=True)
		job = frappe.get_doc({
			"doctype": "LPO Job",
			"job_title": "Completion-gated delivery",
			"engagement": matter.name,
			"job_type": "Contract Review",
			# This fixture changes status with db.set_value below; insert as Draft so
			# it does not bypass the production funding gate for activation.
			"job_status": "Draft",
			"priority": "Medium",
			"task_description": "Prepare the final reviewed agreement.",
			"received_at": now_datetime(),
			"due_date": add_days(now_datetime(), 2),
		}).insert(ignore_permissions=True)
		file_doc = save_file(
			fname="completed-deliverable.txt",
			content=b"Final completion-gated legal deliverable.",
			dt="LPO Job",
			dn=job.name,
			is_private=1,
		)
		frappe.db.set_value(
			"LPO Job", job.name,
			{
				"delivery_document": file_doc.file_url,
				"job_status": "Activated",
				"ai_processing_allowed": 1,
				"ai_token_budget": 777,
				"ai_tokens_used": 123,
				"ai_instructions": "INTERNAL AI INSTRUCTION",
				"ai_review_status": "Passed",
				"ai_review_summary": "INTERNAL AI REVIEW SUMMARY",
			},
			update_modified=False,
		)

		frappe.set_user(user.name)
		with self.assertRaises(Forbidden):
			_resolve_downloadable_file(file_id=file_doc.name)
		portal_job = get_client_document("LPO Job", job.name)
		self.assertNotEqual(portal_job.get("ai_token_budget"), 777)
		self.assertNotEqual(portal_job.get("ai_tokens_used"), 123)
		self.assertNotEqual(portal_job.get("ai_instructions"), "INTERNAL AI INSTRUCTION")
		self.assertNotEqual(portal_job.get("ai_review_status"), "Passed")
		self.assertNotEqual(portal_job.get("ai_review_summary"), "INTERNAL AI REVIEW SUMMARY")
		before = next(row for row in client_portal.get_portal_dashboard()["jobs"] if row.name == job.name)
		self.assertFalse(before.delivery_download_url)

		frappe.set_user("Administrator")
		frappe.db.set_value("LPO Job", job.name, "job_status", "Completed", update_modified=False)
		frappe.set_user(user.name)
		self.assertEqual(_resolve_downloadable_file(file_id=file_doc.name).name, file_doc.name)
		after = next(row for row in client_portal.get_portal_dashboard()["jobs"] if row.name == job.name)
		self.assertTrue(after.delivery_download_url)
		deliverable = next(
			row for row in client_portal.get_portal_dashboard()["documents"] if row.name == file_doc.name
		)
		self.assertEqual(deliverable.portal_document_type, "Completed Deliverable")

	def test_client_owned_job_upload_is_listed_and_downloadable(self):
		client = _make_client()
		user = _make_user()
		portal_user = _make_portal_user(user.name, client, "Legal User")
		matter = _make_matter(client)
		matter.append("authorized_portal_users", _authorization(portal_user))
		matter.save(ignore_permissions=True)
		job = frappe.get_doc({
			"doctype": "LPO Job",
			"job_title": "Client source upload",
			"engagement": matter.name,
			"job_type": "Contract Review",
			"job_status": "Draft",
			"priority": "Medium",
			"task_description": "Review the client's uploaded source agreement.",
			"received_at": now_datetime(),
			"due_date": add_days(now_datetime(), 2),
		}).insert(ignore_permissions=True)
		file_doc = save_file(
			fname="client-source-upload.txt",
			content=b"Client-owned source agreement.",
			dt="LPO Job",
			dn=job.name,
			is_private=1,
		)
		frappe.db.set_value("File", file_doc.name, "owner", user.name, update_modified=False)

		frappe.set_user(user.name)
		document = next(
			row
			for row in client_portal.get_portal_dashboard()["documents"]
			if row.name == file_doc.name
		)
		self.assertEqual(document.portal_document_type, "Client Upload")
		self.assertEqual(document.linked_record_title, job.job_title)
		self.assertEqual(document.linked_matter_title, matter.matter_title)
		self.assertNotIn("attached_to_name", document)
		self.assertNotIn("attached_to_doctype", document)
		self.assertTrue(document.download_url)
		self.assertEqual(_resolve_downloadable_file(file_id=file_doc.name).name, file_doc.name)

	@patch("lex.chat_automation.frappe.sendmail")
	def test_deliverable_ready_email_is_authorized_versioned_and_idempotent(self, mock_sendmail):
		client = _make_client()
		user = _make_user()
		portal_user = _make_portal_user(user.name, client, "Partner / General Counsel")
		matter = _make_matter(client)
		matter.append("authorized_portal_users", _authorization(portal_user))
		matter.save(ignore_permissions=True)
		job = frappe.get_doc({
			"doctype": "LPO Job",
			"job_title": "Versioned email delivery",
			"engagement": matter.name,
			"job_type": "Contract Review",
			"job_status": "Draft",
			"priority": "Medium",
			"task_description": "Notify the authorized approver once per delivery version.",
			"received_at": now_datetime(),
			"due_date": add_days(now_datetime(), 2),
		}).insert(ignore_permissions=True)
		content = b"Versioned email deliverable."
		file_doc = save_file("versioned-email-deliverable.txt", content, "LPO Job", job.name, is_private=1)
		checksum = hashlib.sha256(content).hexdigest()
		release_internally_generated_file(file_doc.name, expected_checksum=checksum)
		frappe.db.set_value("LPO Job", job.name, {
			"delivery_document": file_doc.file_url,
			"delivery_document_checksum": checksum,
			"delivery_document_version": 1,
		}, update_modified=False)
		notifications_before = frappe.db.count(
			"Notification Log", {"for_user": user.name, "document_name": job.name}
		)
		# The Job delivery hook may notify while the fixture stores the document.
		# Isolate this explicit two-call idempotency check from that setup event.
		frappe.db.set_value("LPO Job", job.name, "delivery_notification_version", 0, update_modified=False)
		mock_sendmail.reset_mock()
		job.reload()

		chat_automation._notify_client_deliverable_ready(job)
		job.reload()
		chat_automation._notify_client_deliverable_ready(job)

		self.assertEqual(mock_sendmail.call_count, 1)
		self.assertEqual(job.delivery_notification_version, 1)
		self.assertIn(user.email, mock_sendmail.call_args.kwargs["recipients"])
		self.assertIn(
			"https://engine.lexocrates.com/client-portal#approvals",
			mock_sendmail.call_args.kwargs["message"],
		)
		self.assertEqual(
			frappe.db.count("Notification Log", {"for_user": user.name, "document_name": job.name}),
			notifications_before + 1,
		)

	def test_commercial_approver_cannot_approve_deliverable(self):
		client = _make_client()
		user = _make_user()
		portal_user = _make_portal_user(user.name, client, "Partner / General Counsel")
		frappe.db.set_value(
			"Lexocrates Portal User",
			portal_user.name,
			"approval_authority",
			"Commercial Approval",
			update_modified=False,
		)
		portal_user.reload()
		self.assertEqual(portal_user.approval_authority, "Commercial Approval")
		matter = _make_matter(client)
		matter.append("authorized_portal_users", _authorization(portal_user))
		matter.save(ignore_permissions=True)
		job = frappe.get_doc({
			"doctype": "LPO Job",
			"job_title": "Restricted deliverable approval",
			"engagement": matter.name,
			"job_type": "Contract Review",
			"job_status": "Draft",
			"assigned_analyst": "Administrator",
			"qa_required": 0,
			"priority": "Medium",
			"task_description": "Only a deliverable approver may accept this output.",
			"received_at": now_datetime(),
			"due_date": add_days(now_datetime(), 2),
		}).insert(ignore_permissions=True)
		content = b"Deliverable requiring the correct approval authority."
		file_doc = save_file(
			fname="authority-gated-deliverable.txt",
			content=content,
			dt="LPO Job",
			dn=job.name,
			is_private=1,
		)
		release_internally_generated_file(
			file_doc.name,
			expected_checksum=hashlib.sha256(content).hexdigest(),
		)
		frappe.db.set_value(
			"LPO Job",
			job.name,
			{
				"source_document": file_doc.file_url,
				"source_document_checksum": hashlib.sha256(content).hexdigest(),
				"source_document_version": 1,
				"delivery_document": file_doc.file_url,
				"delivery_document_checksum": hashlib.sha256(content).hexdigest(),
				"delivery_document_version": 1,
				"job_status": "Ready for Delivery",
				"client_approval_status": "Pending",
			},
			update_modified=False,
		)
		frappe.set_user(user.name)
		dashboard = client_portal.get_portal_dashboard()
		row = next(item for item in dashboard["jobs"] if item.name == job.name)
		self.assertFalse(row.delivery_preview_url)
		self.assertNotIn(job.name, {item.name for item in dashboard["approvals"]})
		self.assertNotIn("Approvals", {item["label"] for item in dashboard["navigation"]})
		with self.assertRaises(Forbidden):
			_resolve_downloadable_file(file_id=file_doc.name)
		with self.assertRaises(frappe.PermissionError):
			client_portal.submit_client_approval(job.name, "Approved")

	def test_authorized_client_previews_then_approves_delivery(self):
		client = _make_client()
		user = _make_user()
		portal_user = _make_portal_user(user.name, client, "Partner / General Counsel")
		matter = _make_matter(client)
		matter.append("authorized_portal_users", _authorization(portal_user))
		matter.save(ignore_permissions=True)
		job = frappe.get_doc({
			"doctype": "LPO Job",
			"job_title": "Client preview approval",
			"engagement": matter.name,
			"job_type": "Summarization",
			"job_status": "Draft",
			"assigned_analyst": "Administrator",
			"qa_required": 0,
			"priority": "Medium",
			"task_description": "Client reviews the protected final output.",
			"received_at": now_datetime(),
			"due_date": add_days(now_datetime(), 2),
		}).insert(ignore_permissions=True)
		content = b"Protected client-preview legal deliverable."
		file_doc = save_file(
			fname="client-preview-deliverable.txt",
			content=content,
			dt="LPO Job",
			dn=job.name,
			is_private=1,
		)
		release_internally_generated_file(
			file_doc.name,
			expected_checksum=hashlib.sha256(content).hexdigest(),
		)
		frappe.db.set_value(
			"LPO Job",
			job.name,
			{
				"source_document": file_doc.file_url,
				"source_document_checksum": hashlib.sha256(content).hexdigest(),
				"source_document_version": 1,
				"delivery_document": file_doc.file_url,
				"delivery_document_checksum": hashlib.sha256(content).hexdigest(),
				"delivery_document_version": 1,
				"job_status": "Ready for Delivery",
				"client_approval_status": "Pending",
			},
			update_modified=False,
		)
		# This test covers delivery approval, not payment. Keep its fixture out
		# of the Job Based funding path which is exercised separately.
		frappe.db.set_value("LPO Matter", matter.name, "billing_method", "Quoted Price", update_modified=False)

		frappe.set_user(user.name)
		row = next(item for item in client_portal.get_portal_dashboard()["jobs"] if item.name == job.name)
		self.assertTrue(row.delivery_preview_url)
		self.assertFalse(row.delivery_download_url)
		self.assertEqual(_resolve_downloadable_file(file_id=file_doc.name).name, file_doc.name)

		result = client_portal.submit_client_approval(job.name, "Approved", "Approved for delivery.")
		self.assertEqual(result["job_status"], "Completed")
		row = next(item for item in client_portal.get_portal_dashboard()["jobs"] if item.name == job.name)
		self.assertTrue(row.delivery_download_url)

	def test_client_portal_interactive_legal_ui_contracts(self):
		app_path = Path(frappe.get_app_path("lex"))
		script = (app_path / "public" / "js" / "client_portal.js").read_text(encoding="utf-8")
		styles = (app_path / "public" / "css" / "client_portal.css").read_text(encoding="utf-8")

		for marker in (
			"actionCenterCard",
			"openMatterDrawer",
			"openJobDrawer",
			"openDocumentPreviewModal",
			"lex-approval-studio",
			"data-pdf-dropzone",
			"data-sop-info-form",
			"lex.work_intake.submit_sop_information_response",
			"lpo_assignment_confirmation.approve",
			"lpo_assignment_scope_change.request_scope_change",
			"lpo_correction_request.create_correction_request",
			"download_wallet_statement_csv",
			"lex-command-popover",
			"organizationSection(data)",
			"mountChat()",
		):
			self.assertIn(marker, script)

		for css_marker in (
			".lex-action-center",
			".lex-drawer",
			".lex-modal",
			".lex-approval-studio",
			".lex-dropzone",
			".lex-info-hold-box",
			".lex-capacity-bar",
			".lex-chat-thread-pane",
		):
			self.assertIn(css_marker, styles)

	def test_client_submits_sop_information_response_without_bypassing_ops_gate(self):
		from lex.lex.doctype.master_service_level_agreement.master_service_level_agreement import (
			ACK_FIELDS,
			accept,
			get_or_create_pending_master_sla,
		)

		client = _make_client()
		user = _make_user()
		_make_portal_user(user.name, client, "Legal User")
		sla = get_or_create_pending_master_sla(client)
		accept(
			name=sla.name,
			accepted_by_name="Portal Signatory",
			accepted_by_designation="General Counsel",
			**{field: 1 for field in ACK_FIELDS},
		)
		frappe.set_user(user.name)
		created = work_intake.create_work_intake(
			intake_title="SOP Info Hold Portal Response",
			service_type="Contract Review",
			jurisdiction="Canada",
			priority="Medium",
			expected_outcome="Review SaaS MSA.",
			preliminary_details="Review counterparty SaaS agreement with redlines.",
			service_sop_details='{"contract_type":"SaaS MSA","counterparty_names":"Acme","governing_law":"Ontario","business_terms":"Standard","key_dates":"2027-01-01","supporting_documents":"Draft v1","deliverable_type":"Redline","data_handling_restrictions":"No additional restrictions"}',
		)
		frappe.set_user("Administrator")
		with patch("lex.work_intake.frappe.sendmail"):
			work_intake.request_service_sop_information(
				created["name"], "Provide the signed order form schedule.", critical=1
			)
		frappe.set_user(user.name)
		intakes = work_intake.portal_intakes()
		hold_row = next(row for row in intakes if row.name == created["name"])
		self.assertEqual(hold_row.status, "Pending Client Information")
		self.assertEqual(hold_row.missing_information, "Provide the signed order form schedule.")
		self.assertEqual(hold_row.information_is_critical, 1)

		res = work_intake.submit_sop_information_response(
			created["name"], "Attached order form Schedule A in draft upload."
		)
		self.assertEqual(res["status"], "Pending Client Information")
		self.assertTrue(res["information_received_on"])
		self.assertIn("Schedule A", res["information_resolution_note"])
		self.assertTrue(
			frappe.db.exists(
				"Lexocrates Portal Audit Event",
				{"action": "SOP Information Response Submitted", "object_id": created["name"]},
			)
		)

	def test_dashboard_exposes_confirmations_scope_changes_deadlines_and_org_nav(self):
		client = _make_client()
		admin_user = _make_user()
		portal_user = _make_portal_user(admin_user.name, client, "Client Administrator")
		matter = _make_matter(client)
		matter.append("authorized_portal_users", _authorization(portal_user))
		matter.save(ignore_permissions=True)
		job = frappe.get_doc({
			"doctype": "LPO Job",
			"job_title": "Confirmation & Scope Visibility Test",
			"engagement": matter.name,
			"job_type": "Contract Review",
			"job_status": "Awaiting Internal Scope Review",
			"priority": "High",
			"task_description": "Test dashboard visibility for legal governance objects.",
			"received_at": now_datetime(),
			"due_date": add_days(now_datetime(), 4),
		}).insert(ignore_permissions=True)
		from lex.lex.doctype.lpo_assignment_confirmation.lpo_assignment_confirmation import issue as issue_conf

		conf = issue_conf(
			job=job.name,
			scope_summary="Full SaaS agreement redline.",
			confirmed_delivery_date=add_days(now_datetime(), 3),
			service_level="Standard",
		)
		frappe.set_user(admin_user.name)
		dashboard = client_portal.get_portal_dashboard()
		nav_labels = {item["label"] for item in dashboard["navigation"]}
		self.assertIn("Organization", nav_labels)
		self.assertEqual(dashboard["metrics"]["pending_confirmations"], 1)
		conf_row = next(row for row in dashboard["assignment_confirmations"] if row.name == conf["name"])
		self.assertEqual(conf_row.job_title, job.job_title)
		self.assertTrue(any(item.get("job") == job.name for item in dashboard["deadlines"]))


def _make_client() -> str:
	suffix = frappe.generate_hash(length=10).lower()
	return frappe.get_doc(
		{
			"doctype": "Customer",
			"customer_name": f"Portal Architecture {suffix}",
			"customer_type": "Company",
			"customer_group": frappe.db.get_value("Customer Group", {"is_group": 0}, "name"),
			"territory": frappe.db.get_value("Territory", {"is_group": 0}, "name"),
		}
	).insert(ignore_permissions=True).name


def _make_user():
	email = f"portal-{frappe.generate_hash(length=12).lower()}@example.invalid"
	return frappe.get_doc(
		{
			"doctype": "User",
			"email": email,
			"first_name": "Portal",
			"last_name": "User",
			"enabled": 1,
			"user_type": "Website User",
			"send_welcome_email": 0,
		}
	).insert(ignore_permissions=True)


def _make_portal_user(user: str, client: str, portal_role: str, scope="Assigned Matters"):
	return frappe.get_doc(
		{
			"doctype": "Lexocrates Portal User",
			"user": user,
			"client": client,
			"portal_role": portal_role,
			"account_status": "Active",
			"matter_access_scope": scope,
		}
	).insert(ignore_permissions=True)


def _make_matter(client: str):
	return frappe.get_doc(
		{
			"doctype": "LPO Matter",
			"matter_title": f"Matter {frappe.generate_hash(length=8)}",
			"customer": client,
			"status": "Active",
			"matter_model": "Project",
			"matter_manager": "Administrator",
			"billing_method": "Quoted Price",
			"quoted_amount": 1000,
			"quote_status": "Approved",
			"practice_area": "Legal Research",
			"jurisdictions": "India",
			"start_date": frappe.utils.nowdate(),
			"end_date": add_days(frappe.utils.nowdate(), 30),
			"standard_turnaround_hours": 24,
			"sla_warning_hours": 4,
			"confidentiality_level": "Confidential",
		}
	).insert(ignore_permissions=True)


def _authorization(portal_user):
	return {
		"portal_user": portal_user.name,
		"can_view": 1,
		"can_upload": int(bool(portal_user.can_upload_documents)),
		"can_comment": int(bool(portal_user.can_comment)),
		"can_approve": int(portal_user.approval_authority not in {None, "", "None"}),
		"can_view_billing": int(bool(portal_user.billing_access)),
	}
