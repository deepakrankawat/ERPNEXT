from __future__ import annotations

import csv
import hashlib
import hmac
import io
import frappe
from frappe import _
from frappe.utils import flt, get_datetime, now_datetime
from lex.client_access import get_portal_user
from lex.portal_audit import create_portal_audit_event


@frappe.whitelist()
def generate_wallet_statement_data(client_id: str | None = None, from_date: str | None = None, to_date: str | None = None):
	"""Generate reconciled ledger statement for Client Portal (WAL-007)."""
	portal_user = get_portal_user()
	if portal_user:
		client_id = portal_user.client
		if not portal_user.get("lexpack_view_access"):
			frappe.throw(_("Access denied to wallet statements."), frappe.PermissionError)
	elif not client_id:
		frappe.throw(_("Client ID is required."), frappe.MandatoryError)

	try:
		wallet = frappe.get_doc("Lexocrates Client Wallet", {"client": client_id})
	except frappe.DoesNotExistError:
		frappe.throw(_("Wallet not found for this Client."), frappe.DoesNotExistError)

	# `get_portal_user()` above only forces the caller's own client when they are
	# an *active* Portal User. Any other authenticated caller (e.g. a deactivated
	# portal login, or an internal user without lexpack access) must still clear
	# the doctype's own ownership/role check before an arbitrary client_id is honored.
	frappe.has_permission("Lexocrates Client Wallet", "read", doc=wallet, throw=True)

	filters = [["wallet", "=", wallet.name]]
	if from_date:
		filters.append(["posted_on", ">=", from_date])
	if to_date:
		filters.append(["posted_on", "<=", to_date])

	transactions = frappe.get_all(
		"Lexocrates Wallet Transaction",
		filters=filters,
		fields=[
			"name",
			"transaction_type",
			"currency",
			"legal_capacity_amount",
			"posted_on",
			"matter",
			"reference_doctype",
			"reference_name",
			"idempotency_key",
			"reversal_of",
			"available_balance_after",
			"posted_by",
		],
		order_by="posted_on asc",
		limit_page_length=5000,
	)
	for transaction in transactions:
		transaction["job"] = (
			transaction.reference_name
			if transaction.reference_doctype == "LPO Job"
			else None
		)

	return {
		"client": client_id,
		"wallet": wallet.name,
		"currency": wallet.capacity_currency,
		# The current balance is the total unconsumed Legal Capacity. Reservations
		# move currency value between available and reserved buckets; they do not
		# consume it.
		"current_balance": flt(wallet.current_balance) + flt(wallet.reserved_balance),
		"reserved_balance": flt(wallet.reserved_balance),
		"available_balance": flt(wallet.current_balance),
		"total_purchased": flt(wallet.total_purchased),
		"total_consumed": flt(wallet.total_consumed),
		"current_pricing_tier": wallet.current_pricing_tier,
		"rolling_12_month_spend": flt(wallet.rolling_12_month_spend),
		"transactions": transactions,
	}


@frappe.whitelist()
def download_wallet_statement_csv(client_id: str | None = None, from_date: str | None = None, to_date: str | None = None):
	"""Export downloadable CSV statement (WAL-007)."""
	data = generate_wallet_statement_data(client_id, from_date, to_date)
	output = io.StringIO()
	writer = csv.writer(output)

	writer.writerow(["Statement Date", str(now_datetime())])
	writer.writerow(["Client", data["client"]])
	writer.writerow(["Currency", data["currency"] or ""])
	writer.writerow(["Current Legal Capacity", data["current_balance"]])
	writer.writerow(["Reserved Legal Capacity", data["reserved_balance"]])
	writer.writerow(["Available Legal Capacity", data["available_balance"]])
	writer.writerow([])
	writer.writerow(["Transaction ID", "Posted On", "Type", "Currency", "Legal Capacity", "Matter", "Job", "Balance After"])

	for txn in data["transactions"]:
		writer.writerow([
			txn.name,
			str(txn.posted_on),
			txn.transaction_type,
			txn.currency,
			txn.legal_capacity_amount,
			txn.matter or "",
			txn.job or "",
			txn.available_balance_after,
		])

	frappe.response["filename"] = f"Legal_Capacity_Statement_{data['client']}.csv"
	frappe.response["filecontent"] = output.getvalue().encode("utf-8")
	frappe.response["type"] = "binary"


@frappe.whitelist(allow_guest=True)
def handle_payment_topup_webhook():
	"""Signed, replay-bounded, idempotent payment webhook receiver (WAL-008)."""
	secret = (frappe.conf.get("lexocrates_wallet_webhook_secret") or "").strip()
	if not secret:
		frappe.throw(_("Payment webhook is disabled until a signing secret is configured."), frappe.PermissionError)
	raw_body = frappe.request.get_data(cache=True) or b""
	provided = (frappe.get_request_header("X-Lexocrates-Signature") or "").strip()
	expected = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
	provided_digest = provided.removeprefix("sha256=")
	if not provided_digest or not hmac.compare_digest(provided_digest, expected):
		frappe.throw(_("Invalid payment webhook signature."), frappe.PermissionError)
	data = frappe.request.get_json() or {}
	idempotency_key = data.get("idempotency_key") or data.get("payment_id")
	client_id = data.get("client_id")
	legal_capacity_amount = flt(data.get("legal_capacity_amount") or data.get("amount") or 0)
	currency = str(data.get("currency") or "").upper()
	event_timestamp = data.get("timestamp")

	if not idempotency_key or not client_id or legal_capacity_amount <= 0 or currency not in {"CAD", "USD", "GBP", "INR"} or not event_timestamp:
		frappe.throw(_("Invalid webhook payload."), frappe.ValidationError)
	try:
		age_seconds = abs((now_datetime() - get_datetime(event_timestamp)).total_seconds())
	except (TypeError, ValueError):
		frappe.throw(_("Invalid webhook timestamp."), frappe.ValidationError)
	if age_seconds > 300:
		frappe.throw(_("Payment webhook timestamp is outside the five-minute replay window."), frappe.PermissionError)

	# Check for idempotency
	existing = frappe.db.exists("Lexocrates Wallet Transaction", {"idempotency_key": idempotency_key})
	if existing:
		return {"status": "success", "duplicate": True, "transaction": existing}

	from lex.lex.doctype.lexocrates_wallet_transaction.lexocrates_wallet_transaction import _post_transaction

	txn = _post_transaction(
		client=client_id,
		transaction_type="Purchase",
		legal_capacity_amount=legal_capacity_amount,
		currency=currency,
		idempotency_key=idempotency_key,
	)

	create_portal_audit_event(
		client=client_id,
		action="LexPack Webhook Top-Up Posted",
		object_type="Lexocrates Wallet Transaction",
		object_id=txn.name,
		new_value={"legal_capacity_amount": legal_capacity_amount, "currency": currency, "idempotency_key": idempotency_key},
	)

	return {
		"status": "success",
		"transaction": txn.name,
		"legal_capacity_amount": legal_capacity_amount,
		"currency": currency,
	}
