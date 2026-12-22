"""In-person authenticator provisioning and rotation by a verified manager."""

import base64
import hashlib
import io
import json
import re
import secrets

import frappe
import pyotp
import pyqrcode
from frappe import _
from frappe.rate_limiter import rate_limit
from frappe.twofactor import get_default, set_default
from frappe.utils import cint
from frappe.utils.password import decrypt, encrypt

from lex.client_access import get_portal_user
from lex.portal_audit import create_portal_audit_event

ENROLLMENT_SECONDS = 300
MAX_ATTEMPTS = 5


def _operator_binding():
	actor = frappe.session.user
	if (actor == "Guest" or
		(actor != "Administrator" and "System Manager" not in frappe.get_roles(actor))):
		frappe.throw(_("System Manager access is required."), frappe.PermissionError)
	if (
		(frappe.session.data or {}).get("lex_mfa_user") != actor
		or not frappe.db.exists("User", {"name": actor, "enabled": 1, "user_type": "System User"})
	):
		frappe.throw(_("Sign in with your own authenticator before enrolling another user."), frappe.PermissionError)
	return hashlib.sha256(f"{actor}:{frappe.session.sid}".encode()).hexdigest()


def _eligible_user(user):
	if not isinstance(user, str) or user in {"", "Guest", "Administrator", frappe.session.user}:
		frappe.throw(_("Select another enabled user account."), frappe.PermissionError)
	row = frappe.db.get_value("User", user, ["name", "enabled", "user_type"], as_dict=True, for_update=True)
	if not row or row.name != user or not row.enabled:
		frappe.throw(_("Select an enabled user account."), frappe.PermissionError)
	if row.user_type == "Website User":
		member = get_portal_user(user)
		if not member:
			frappe.throw(_("Select an active client portal account."), frappe.PermissionError)
	elif row.user_type == "System User":
		member = None
		if frappe.session.user != "Administrator" and "System Manager" in frappe.get_roles(user):
			frappe.throw(_("Only Administrator may enroll other System Managers."), frappe.PermissionError)
	else:
		frappe.throw(_("This account type is not supported."), frappe.PermissionError)
	return row, member


def _require_unenrolled(user):
	if cint(get_default(user + "_otplogin", for_update=True)):
		frappe.throw(_("This user already has an authenticator. Use Change MFA to replace it."))


def _rotation_state(user):
	"""Snapshot the existing enrollment under the caller's User row lock."""
	secret = get_default(user + "_otpsecret", for_update=True)
	return {
		"enrolled": bool(cint(get_default(user + "_otplogin", for_update=True))),
		"secret_digest": hashlib.sha256(frappe.safe_encode(secret or "")).hexdigest(),
		"app_only": bool(cint(get_default(user + "_otp_app_only", for_update=True))),
	}


def _cache_key(user):
	identifier = hashlib.sha256(user.encode()).hexdigest()
	return frappe.cache.make_key(f"lex-mfa-enrollment:{identifier}")


def _pending(key, binding, enrollment_token):
	raw = frappe.cache.get(key)
	remaining = frappe.cache.ttl(key)
	if raw and remaining > 0:
		record = json.loads(decrypt(frappe.safe_decode(raw)))
		if (record.get("binding") == binding and isinstance(enrollment_token, str)
			and re.fullmatch(r"[A-Za-z0-9_-]{43}", enrollment_token)
			and secrets.compare_digest(record["token"], enrollment_token)):
			return record
	frappe.throw(_("The enrollment is invalid, expired, or belongs to another session."), frappe.PermissionError)


def _render_qr(user, secret):
	issuer = frappe.get_system_settings("otp_issuer_name") or "Lexocrates"
	uri = pyotp.TOTP(secret).provisioning_uri(name=user, issuer_name=issuer)
	with io.BytesIO() as output:
		pyqrcode.create(uri).png(output, scale=5, quiet_zone=4)
		return base64.b64encode(output.getvalue()).decode("ascii")


def _audit(user, member, action, **details):
	create_portal_audit_event(
		client=member.client if member else None,
		portal_user=member.name if member else None,
		action=action, object_type="User", object_id=user,
		new_value={"method": "Authenticator app", **details},
	)


@frappe.whitelist(methods=["POST"])
@rate_limit(limit=20, seconds=300, methods=["POST"])
def begin(user: str):
	"""Show a single-use QR to the authenticated manager during in-person setup."""
	return _begin(user, rotate=False)


@frappe.whitelist(methods=["POST"])
@rate_limit(limit=20, seconds=300, methods=["POST"])
def begin_rotation(user: str):
	"""Prepare a new authenticator without invalidating the current one."""
	return _begin(user, rotate=True)


def _begin(user, *, rotate):
	binding = _operator_binding()
	row, member = _eligible_user(user)
	previous = _rotation_state(user) if rotate else None
	if rotate:
		if not previous["enrolled"]:
			frappe.throw(_("This user does not have an active authenticator. Use Setup MFA."))
	else:
		_require_unenrolled(user)
	secret = pyotp.random_base32()
	token = secrets.token_urlsafe(32)
	record = {"binding": binding, "token": token, "secret": secret, "attempts": 0, "rotation": previous}
	qr = _render_qr(user, secret)
	key = _cache_key(user)
	current = frappe.cache.get(key)
	if current and json.loads(decrypt(frappe.safe_decode(current))).get("binding") != binding:
		frappe.throw(_("Another administrator session is already enrolling this user. Wait for that QR code to expire."))
	frappe.cache.setex(key, ENROLLMENT_SECONDS, encrypt(json.dumps(record)))
	_audit(user, member, "Authenticator rotation started" if rotate else "Authenticator enrollment started", user_type=row.user_type)
	return {"enrollment_token": token, "qr_png": qr, "expires_in": ENROLLMENT_SECONDS}


@frappe.whitelist(methods=["POST"])
@rate_limit(limit=60, seconds=300, methods=["POST"])
def verify(user: str, enrollment_token: str, otp_token: str):
	"""Activate only after the new authenticator proves possession of its secret."""
	binding = _operator_binding()
	row, member = _eligible_user(user)
	key = _cache_key(user)
	record = _pending(key, binding, enrollment_token)
	rotation = record.get("rotation")
	if rotation:
		if not rotation["enrolled"] or rotation != _rotation_state(user):
			frappe.cache.delete(key)
			frappe.throw(_("The current authenticator changed. Start a new MFA change."), frappe.AuthenticationError)
	else:
		_require_unenrolled(user)
	valid = (
		isinstance(otp_token, str)
		and re.fullmatch(r"[0-9]{6}", otp_token)
		and pyotp.TOTP(record["secret"]).verify(otp_token)
	)
	if not valid:
		record["attempts"] += 1
		if record["attempts"] >= MAX_ATTEMPTS:
			frappe.cache.delete(key)
			frappe.throw(_("Too many incorrect codes. Generate a new QR code."), frappe.AuthenticationError)
		# Keep the original expiry. Failed attempts must survive request rollback.
		if not frappe.cache.set(key, encrypt(json.dumps(record)), xx=True, keepttl=True):
			frappe.throw(_("The QR code has expired. Generate a new one."), frappe.AuthenticationError)
		frappe.throw(_("Incorrect authenticator code."), frappe.AuthenticationError)

	if not frappe.cache.delete(key):
		frappe.throw(_("The QR code has expired. Generate a new one."), frappe.AuthenticationError)
	set_default(user + "_otpsecret", encrypt(record["secret"]))
	set_default(user + "_otplogin", 1)
	# Require TOTP for this account even if the global/site policy changes.
	set_default(user + "_otp_app_only", 1)
	if member:
		frappe.db.set_value("Lexocrates Portal User", member.name, {"mfa_required": 1, "mfa_enabled": 1})
	_audit(user, member, "Authenticator rotation verified" if rotation else "Authenticator enrollment verified", user_type=row.user_type)
	frappe.db.after_commit.add(lambda: _revoke_previous_sessions(user))
	return {"verified": True}


def _revoke_previous_sessions(user):
	from frappe.cache_manager import clear_defaults_cache
	from frappe.sessions import clear_sessions

	clear_defaults_cache("__2fa")
	clear_sessions(user=user, force=True)


@frappe.whitelist(methods=["POST"])
def cancel(user: str, enrollment_token: str):
	binding = _operator_binding()
	_eligible_user(user)
	key = _cache_key(user)
	if not frappe.cache.get(key):
		return
	_pending(key, binding, enrollment_token)
	frappe.cache.delete(key)


def prevent_enrollment_response_caching(response, request=None):
	# Authenticator provisioning and hardware challenges contain short-lived credentials.
	methods = ("lex.mfa_enrollment.", "lex.hardware_auth.")
	paths = tuple(prefix + method for prefix in ("/api/method/", "/api/v1/method/", "/api/v2/method/")
		for method in methods)
	if request and (
		request.path.startswith(paths)
		or str((getattr(frappe.local, "form_dict", None) or {}).get("cmd") or "").startswith(methods)
	):
		response.headers["Cache-Control"] = "no-store, private"
		response.headers["Pragma"] = "no-cache"
