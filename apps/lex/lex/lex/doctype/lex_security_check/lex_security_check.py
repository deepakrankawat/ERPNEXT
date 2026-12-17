import frappe
from frappe import _
from frappe.model.document import Document


class LexSecurityCheck(Document):
	def validate(self):
		if not self.flags.security_check_job:
			frappe.throw(_("Check results are recorded by the security monitor."), frappe.PermissionError)

	def on_trash(self):
		frappe.throw(_("Retain check results for security review."), frappe.PermissionError)
