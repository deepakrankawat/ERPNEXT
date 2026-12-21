import base64
import json
from types import SimpleNamespace
from unittest.mock import patch

import frappe
import pyotp
from frappe.tests.utils import FrappeTestCase
from frappe.twofactor import (
	cache_2fa_data,
	confirm_otp_token,
	get_default,
	get_verification_method,
	get_verification_obj,
	set_default,
	should_run_2fa,
)
from frappe.utils.password import decrypt, encrypt

from lex import mfa_enrollment as enrollment
from lex.test_client_portal_architecture import _make_client, _make_portal_user, _make_user


class TestMFAEnrollment(FrappeTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		frappe.session.data.lex_mfa_user = "Administrator"
		self.addCleanup(frappe.set_user, "Administrator")

	def _portal(self):
		user = _make_user().name
		_make_portal_user(user, _make_client(), "Client Administrator")
		return user

	def _staff(self):
		return frappe.get_doc(
			doctype="User", email=f"mfa-test-{frappe.generate_hash(length=12)}@example.invalid",
			first_name="Staff MFA Test", user_type="System User", enabled=1, send_welcome_email=0,
			roles=[{"role": "System Manager"}],
		).insert(ignore_permissions=True).name

	def _begin(self, user, *, rotate=False):
		key = enrollment._cache_key(user)
		self.addCleanup(frappe.cache.delete, key)
		setup = enrollment.begin_rotation(user) if rotate else enrollment.begin(user)
		state = json.loads(decrypt(frappe.safe_decode(frappe.cache.get(key))))
		self.assertTrue(base64.b64decode(setup["qr_png"]).startswith(b"\x89PNG\r\n\x1a\n"))
		self.assertEqual(setup["qr_png"], enrollment._render_qr(user, state["secret"]))
		self.assertEqual(setup["expires_in"], enrollment.ENROLLMENT_SECONDS)
		self.assertNotIn("secret", setup)
		return setup["enrollment_token"], state["secret"]

	def test_direct_qr_enrolls_portal_and_system_users_without_email(self):
		with patch("frappe.sendmail", side_effect=AssertionError("Email must not be sent")):
			for user in (self._portal(), self._staff()):
				token, secret = self._begin(user)
				self.assertFalse(get_default(user + "_otplogin"))
				self.assertTrue(enrollment.verify(user, token, pyotp.TOTP(secret).now())["verified"])
				self.assertEqual(decrypt(get_default(user + "_otpsecret")), secret)
				self.assertTrue(should_run_2fa(user))
				self.assertEqual(get_verification_method(user), "OTP App")
				member = frappe.db.get_value("Lexocrates Portal User", {"user": user}, ["mfa_required", "mfa_enabled"])
				if member:
					self.assertEqual(tuple(member), (1, 1))
				self.assertEqual(get_verification_obj(user, 0, secret), {"method": "OTP App", "setup": True})
				with self.assertRaises(frappe.ValidationError):
					enrollment.begin(user)

	def test_change_mfa_for_enrolled_portal_and_staff_without_email(self):
		with patch("frappe.sendmail", side_effect=AssertionError("Email must not be sent")):
			for user in (self._portal(), self._staff()):
				old_token, old_secret = self._begin(user)
				enrollment.verify(user, old_token, pyotp.TOTP(old_secret).now())
				token, new_secret = self._begin(user, rotate=True)
				self.assertNotEqual(old_secret, new_secret)
				self.assertEqual(decrypt(get_default(user + "_otpsecret")), old_secret)
				wrong = "000000" if pyotp.TOTP(new_secret).now() != "000000" else "111111"
				with self.assertRaises(frappe.AuthenticationError):
					enrollment.verify(user, token, wrong)
				self.assertEqual(decrypt(get_default(user + "_otpsecret")), old_secret)
				enrollment.cancel(user, token)
				self.assertEqual(decrypt(get_default(user + "_otpsecret")), old_secret)
				token, new_secret = self._begin(user, rotate=True)
				self.assertTrue(enrollment.verify(user, token, pyotp.TOTP(new_secret).now())["verified"])
				self.assertEqual(decrypt(get_default(user + "_otpsecret")), new_secret)
				self.assertTrue(should_run_2fa(user))
				self.assertEqual(get_verification_method(user), "OTP App")
				with self.assertRaises(frappe.PermissionError):
					enrollment.verify(user, token, pyotp.TOTP(new_secret).now())

	def test_rotation_rejects_stale_enrollment_and_other_manager_session(self):
		user = self._portal()
		with self.assertRaises(frappe.ValidationError):
			enrollment.begin_rotation(user)
		initial_token, initial_secret = self._begin(user)
		enrollment.verify(user, initial_token, pyotp.TOTP(initial_secret).now())
		token, new_secret = self._begin(user, rotate=True)
		original_sid = frappe.session.sid
		frappe.session.sid = "different-manager-session"
		try:
			with self.assertRaises(frappe.PermissionError):
				enrollment.verify(user, token, pyotp.TOTP(new_secret).now())
		finally:
			frappe.session.sid = original_sid
		other_secret = pyotp.random_base32()
		set_default(user + "_otpsecret", encrypt(other_secret))
		with self.assertRaises(frappe.AuthenticationError):
			enrollment.verify(user, token, pyotp.TOTP(new_secret).now())
		self.assertEqual(decrypt(get_default(user + "_otpsecret")), other_secret)

	def test_enrollment_requires_verified_manager_and_same_session(self):
		user = self._portal()
		token, secret = self._begin(user)
		previous_sid = frappe.session.sid
		frappe.session.sid = "different-session"
		with self.assertRaises(frappe.PermissionError):
			enrollment.verify(user, token, pyotp.TOTP(secret).now())
		frappe.session.sid = previous_sid
		frappe.session.data.lex_mfa_user = None
		with self.assertRaises(frappe.PermissionError):
			enrollment.begin(user)
		frappe.set_user(user)
		frappe.session.data.lex_mfa_user = user
		with self.assertRaises(frappe.PermissionError):
			enrollment.begin(user)

	def test_wrong_codes_and_cancellation_do_not_enroll(self):
		user = self._portal()
		token, secret = self._begin(user)
		wrong_code = "000000" if pyotp.TOTP(secret).now() != "000000" else "111111"
		for _ in range(enrollment.MAX_ATTEMPTS):
			with self.assertRaises(frappe.AuthenticationError):
				enrollment.verify(user, token, wrong_code)
		with self.assertRaises(frappe.PermissionError):
			enrollment.verify(user, token, pyotp.TOTP(secret).now())
		self.assertFalse(get_default(user + "_otplogin"))

		token, secret = self._begin(user)
		enrollment.cancel(user, token)
		with self.assertRaises(frappe.PermissionError):
			enrollment.verify(user, token, pyotp.TOTP(secret).now())

	def test_previous_native_login_challenge_is_invalid_after_enrollment(self):
		user = self._portal()
		old_secret = pyotp.random_base32()
		set_default(user + "_otpsecret", encrypt(old_secret))
		challenge = frappe.generate_hash(length=32)
		with patch.dict(frappe.form_dict, pwd="synthetic-password"):
			cache_2fa_data(user, 123, old_secret, challenge)
		self.addCleanup(frappe.cache.delete, *[challenge + suffix for suffix in ("_otp_secret", "_usr", "_pwd", "_token")])
		token, secret = self._begin(user)
		enrollment.verify(user, token, pyotp.TOTP(secret).now())
		with self.assertRaises(frappe.AuthenticationError):
			confirm_otp_token(SimpleNamespace(user=user), pyotp.TOTP(old_secret).now(), challenge)

	def test_disabled_and_reserved_accounts_cannot_be_enrolled(self):
		for user in ("Administrator", "Guest", "administrator"):
			with self.assertRaises(frappe.PermissionError):
				enrollment.begin(user)
		user = self._portal()
		frappe.db.set_value("User", user, "enabled", 0)
		with self.assertRaises(frappe.PermissionError):
			enrollment.begin(user)
