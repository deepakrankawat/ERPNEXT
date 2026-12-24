"""Enforce the same user policy at session creation and after API authentication."""
import hashlib
import hmac
import ssl
from urllib.parse import unquote

import frappe
from frappe import _
from frappe.twofactor import should_run_2fa
from frappe.utils import cint, today

from lex import hardware_auth
from lex.client_access import get_portal_user
from lex.portal_audit import create_portal_audit_event


def _staff(user):
	return user == "Administrator" or frappe.get_cached_value("User", user, "user_type") == "System User"


def mandatory_two_factor(user):
	user = user if isinstance(user, str) else user.name
	if not user or user == "Guest":
		return False
	if _staff(user):
		pilot_users = frappe.conf.lex_staff_mfa_pilot_users or []
		return bool(
			cint(frappe.get_system_settings("enable_two_factor_auth"))
			or cint(frappe.conf.lex_require_staff_mfa)
			or hardware_auth.required(user)
			or (isinstance(pilot_users, list) and user in pilot_users)
		)
	member = get_portal_user(user, require_active=False)
	return bool(member and (
		cint(frappe.conf.lex_require_client_mfa) or cint(member.mfa_required)
		or cint(frappe.db.get_value("Customer", member.client, "custom_lex_require_mfa"))
	))


def check_email_login(user):
	if _staff(user) or should_run_2fa(user):
		frappe.throw(_("Use password sign-in and complete the verification step."), frappe.PermissionError)


def _check_device(user):
	# Nginx must overwrite both headers and validate the certificate against the company CA.
	key = frappe.conf.lex_device_proxy_key
	supplied = frappe.get_request_header("X-Lex-Device-Key") or ""
	pem = frappe.get_request_header("X-Lex-Device-Cert") or ""
	if key and len(key) >= 32 and hmac.compare_digest(key.encode(), supplied.encode()) and pem:
		try:
			der = ssl.PEM_cert_to_DER_cert(unquote(pem))
		except (ValueError, UnicodeError):
			der = None
		if der and frappe.db.exists("Lex Approved Device", {
			"staff_user": user, "fingerprint": hashlib.sha256(der).hexdigest(),
			"revoked": 0, "valid_until": [">=", today()],
			"hardware_public_key": ["is", "not set"],
		}):
			return
	frappe.throw(_("An approved company device is required."), frappe.PermissionError)


def _check_clearance(user):
	clearance = frappe.db.get_value("Lex Staff Clearance", {
		"staff_user": user, "status": "Cleared", "valid_until": [">=", today()],
	}, ["name", "employee"], as_dict=True)
	if clearance:
		if clearance.employee and frappe.db.exists("Employee", {
			"name": clearance.employee, "user_id": user, "status": "Active",
		}):
			return
		if not clearance.employee and "hrms" not in frappe.get_installed_apps():
			return
	frappe.throw(_("Staff clearance has not been verified or has expired."), frappe.PermissionError)


def _check_access(user, verified_user):
	if not user or user == "Guest":
		return
	if verified_user != user and should_run_2fa(user):
		frappe.throw(_("Sign in with your password and verification code."), frappe.AuthenticationError)
	if _staff(user):
		clearance_pilot_users = frappe.conf.lex_staff_clearance_pilot_users or []
		if cint(frappe.conf.lex_require_clearance) or (
			isinstance(clearance_pilot_users, list) and user in clearance_pilot_users
		):
			_check_clearance(user)
		device_pilot_users = frappe.conf.lex_staff_device_pilot_users or []
		if cint(frappe.conf.lex_require_device) or (
			isinstance(device_pilot_users, list) and user in device_pilot_users
		):
			_check_device(user)
	else:
		member = get_portal_user(user, require_active=False)
		if member and member.account_status != "Active":
			frappe.throw(_("This portal account is inactive."), frappe.PermissionError)


def validate_sign_in(login_manager):
	_check_access(login_manager.user, frappe.flags.verified_second_factor_user)
	if hardware_auth.required(login_manager.user):
		hardware_auth.consume_login(login_manager.user)


def record_factor(login_manager):
	user = login_manager.user
	if not user or user == "Guest":
		return
	verified = user == frappe.flags.verified_second_factor_user
	if verified:
		frappe.session.data.lex_mfa_user = user
	hardware_verified = hardware_auth.bind_session(user)
	if verified or hardware_verified:
		frappe.local.session_obj.update(force=True)
	member = get_portal_user(user)
	if member:
		frappe.db.set_value("Lexocrates Portal User", member.name, "mfa_enabled", int(verified), update_modified=False)
	elif _staff(user):
		create_portal_audit_event(client=None, user=user, action="Staff login", new_value={"mfa_verified": verified, "hardware_verified": hardware_verified,
			"hardware_device": frappe.session.data.get("lex_hardware_binding", {}).get("fingerprint")})


def validate_request():
	if not getattr(frappe.local, "session", None):
		return
	user = frappe.session.user
	if not user or user == "Guest":
		return
	try:
		_check_access(user, (frappe.session.data or {}).get("lex_mfa_user"))
		if hardware_auth.required(user):
			hardware_auth.validate_session(user)
	except (frappe.AuthenticationError, frappe.PermissionError):
		if getattr(frappe.local, "login_manager", None) and frappe.local.login_manager.user == user:
			frappe.local.login_manager.logout()
		raise
