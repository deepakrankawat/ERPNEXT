"""One-time P-256 device proof, bound to an MFA-authenticated staff session."""

import hashlib
import hmac
import json
import re
import secrets

import frappe
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from frappe import _
from frappe.rate_limiter import rate_limit
from frappe.utils import cint, today

ORIGIN = "https://engine.lexocrates.com"
COOKIE = "__Host-lex_hardware"
CHALLENGE_TTL = 120
PROOF_TTL = 600
SESSION_TTL = 8 * 60 * 60


def public_key(value):
	"""Canonical uncompressed SEC1 P-256 public key, encoded as lowercase hex."""
	if not isinstance(value, str) or not re.fullmatch(r"04[0-9a-f]{128}", value):
		raise ValueError("Invalid P-256 public key")
	return ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), bytes.fromhex(value))


def required(user):
	from lex.access_security import _staff

	pilots = frappe.conf.lex_staff_hardware_pilot_users or []
	return _staff(user) and bool(cint(frappe.conf.lex_require_hardware_device) or (
		isinstance(pilots, list) and user in pilots
	))


def _deny():
	frappe.throw(_("An approved Lex Safe hardware device is required. Reload the login page and try again."),
		frappe.PermissionError)


def _valid_id(value):
	return isinstance(value, str) and bool(re.fullmatch(r"[0-9a-f]{64}", value))


def _device(fingerprint, user=None):
	if not _valid_id(fingerprint):
		return
	filters = {"fingerprint": fingerprint, "revoked": 0, "valid_until": [">=", today()]}
	if user:
		filters["staff_user"] = user
	record = frappe.db.get_value("Lex Approved Device", filters,
		["name", "staff_user", "hardware_public_key"], as_dict=True)
	if record and record.hardware_public_key and frappe.db.exists("User", {
		"name": record.staff_user, "enabled": 1, "user_type": "System User"
	}):
		return record


def _redis_key(kind, identifier):
	return frappe.cache.make_key(f"lex:hardware:{kind}:{identifier}")


def _put(kind, identifier, value, ttl):
	frappe.cache.setex(_redis_key(kind, identifier), ttl, json.dumps(value))


def _read(kind, identifier, consume=False):
	key = _redis_key(kind, identifier)
	# GETDEL provides atomic one-time consumption across all web workers.
	raw = frappe.cache.getdel(key) if consume else frappe.cache.get(key)
	return json.loads(raw) if raw else None


def _message(fingerprint, challenge, nonce):
	return f"LexSafe device authentication v1\n{ORIGIN}\n{fingerprint}\n{challenge}\n{nonce}".encode()


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=40, seconds=60)
def begin(fingerprint):
	if not _device(fingerprint):
		_deny()
	challenge, nonce = secrets.token_hex(32), secrets.token_hex(32)
	_put("challenge", challenge, {"fingerprint": fingerprint, "nonce": nonce}, CHALLENGE_TTL)
	return {"challenge": challenge, "nonce": nonce}


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=40, seconds=60)
def prove(fingerprint, challenge, signature):
	if not _valid_id(challenge) or not _valid_id(fingerprint):
		_deny()
	if not isinstance(signature, str) or not re.fullmatch(r"[0-9a-f]{16,160}", signature):
		_deny()
	record = _read("challenge", challenge, consume=True)
	device = _device(fingerprint)
	if not record or not device or record["fingerprint"] != fingerprint:
		_deny()
	try:
		public_key(device.hardware_public_key).verify(bytes.fromhex(signature),
			_message(fingerprint, challenge, record["nonce"]), ec.ECDSA(hashes.SHA256()))
	except (ValueError, InvalidSignature):
		_deny()
	token = secrets.token_hex(32)
	_put("proof", hashlib.sha256(token.encode()).hexdigest(),
		{"fingerprint": fingerprint, "user": device.staff_user}, PROOF_TTL)
	frappe.local.cookie_manager.set_cookie(COOKIE, token, secure=True, httponly=True,
		samesite="Strict", max_age=SESSION_TTL)
	return {"verified": True}


def _cookie_digest():
	token = frappe.request.cookies.get(COOKIE) if frappe.request else None
	return hashlib.sha256(token.encode()).hexdigest() if _valid_id(token) else None


def consume_login(user):
	digest = _cookie_digest()
	proof = _read("proof", digest) if digest else None
	if not proof or proof["user"] != user or not _device(proof["fingerprint"], user):
		_deny()
	if _read("proof", digest, consume=True) != proof:
		_deny()
	frappe.flags.lex_hardware_binding = {"digest": digest, "fingerprint": proof["fingerprint"], "user": user}


def bind_session(user):
	binding = frappe.flags.lex_hardware_binding
	if binding and binding["user"] == user:
		# Server-side lease plus a separate HttpOnly proof cookie. A copied
		# session ID alone cannot authorize a hardware-required request.
		frappe.session.data.lex_hardware_binding = binding
		_put("session", binding["digest"], {"sid": frappe.session.sid, "user": user}, SESSION_TTL)
		return True
	return False


def validate_session(user):
	binding = frappe.session.data.get("lex_hardware_binding")
	digest = _cookie_digest()
	if (not binding or not digest or binding["user"] != user
			or not hmac.compare_digest(binding["digest"], digest)):
		_deny()
	lease = _read("session", digest)
	if (not lease or lease != {"sid": frappe.session.sid, "user": user}
			or not _device(binding["fingerprint"], user)):
		_deny()
