"""Till-facing errors leave klik through cashier_messages (spec: cashier-error-messages)."""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from klik_pos.api.sales_invoice import (
	_CheckoutState,
	_abort_checkout,
	_submit_draft_invoice,
	get_unresolved_queue_failures,
)

RAW_VALUATION = (
	"Valuation Rate for the Item DRAWER LOCK XIAO BOSHI, is required to do accounting entries "
	"for Sales Invoice ACC-SINV-2026-00001."
)


class TestCashierMessagesWiring(FrappeTestCase):
	def test_unresolved_failures_explain_a_stored_raw_valuation_error(self):
		row = frappe._dict(
			name="SINV-X", customer="Walk In", customer_name="Walk In", grand_total=10,
			currency="KES", queue_error=RAW_VALUATION, queue_attempts=1, modified=None,
		)
		with patch("klik_pos.api.sales_invoice.frappe.get_all", return_value=[row]), patch(
			"klik_pos.api.sales_invoice.frappe.db.count", return_value=1
		):
			out = get_unresolved_queue_failures()["invoices"][0]
		self.assertIn("has no cost price", out["why"])
		self.assertIn("Valuation Rate", out["action"])
		self.assertTrue(out["error"])  # kept for older clients

	def test_unresolved_failure_with_no_recorded_error_stays_empty(self):
		row = frappe._dict(
			name="SINV-X", customer="Walk In", customer_name="Walk In", grand_total=10,
			currency="KES", queue_error="", queue_attempts=1, modified=None,
		)
		with patch("klik_pos.api.sales_invoice.frappe.get_all", return_value=[row]), patch(
			"klik_pos.api.sales_invoice.frappe.db.count", return_value=1
		):
			out = get_unresolved_queue_failures()["invoices"][0]
		# Empty, so the till falls back to its own "no reason was recorded" line.
		self.assertEqual((out["why"], out["action"], out["error"]), ("", None, ""))

	def test_abort_checkout_rewrites_the_errors_own_log_entry(self):
		frappe.clear_messages()
		frappe.msgprint("Earlier note")
		try:
			frappe.throw(RAW_VALUATION)
		except frappe.ValidationError as e:
			frappe.msgprint("Later note")
			_abort_checkout(_CheckoutState(), e)
		messages = [m["message"] for m in frappe.local.message_log]
		self.assertEqual(messages[0], "Earlier note")
		self.assertIn("To fix:", messages[1])
		self.assertEqual(messages[2], "Later note")

	def test_powerpacks_earlier_desk_notice_is_reworded_too(self):
		# PowerPack msgprints its desk wording while the breaching sale is saved, before klik
		# refuses it. The till shows the first message, so that notice must not keep pointing
		# at a Request Price Approval button the till does not have (demo walkthrough, step 3).
		frappe.clear_messages()
		frappe.msgprint(
			"Row(s) 1 are below the minimum selling price. Use <b>Request Price Approval</b> before submitting."
		)
		try:
			frappe.throw("Some prices are below the minimum selling price.\n\nTo fix: Hold for approval, so a manager can approve the prices.")
		except frappe.ValidationError as e:
			_abort_checkout(_CheckoutState(), e)
		first = frappe.local.message_log[0]["message"]
		self.assertNotIn("Request Price Approval", first)
		self.assertIn("below the minimum selling price", first)
		self.assertIn("To fix:", first)

	def test_draft_submit_refusal_is_explained(self):
		calls, real_get_doc = [], frappe.get_doc

		def get_doc(*args, **kwargs):
			if args[:2] != ("Sales Invoice", "SINV-X") and args[:2] != ("Sales Order", "SINV-X"):
				return real_get_doc(*args, **kwargs)  # the Error Log the refusal is logged to
			if not calls:
				calls.append(args)
				frappe.throw(RAW_VALUATION)
			raise frappe.DoesNotExistError

		frappe.clear_messages()
		with patch("frappe.get_doc", side_effect=get_doc):
			result = _submit_draft_invoice("SINV-X")
		self.assertFalse(result["success"])
		self.assertIn("has no cost price", result["error"])
		self.assertIn("To fix:", result["error"])
		self.assertIn("To fix:", frappe.local.message_log[-1]["message"])

	def _abort(self, message):
		frappe.clear_messages()
		try:
			frappe.throw(message)
		except frappe.ValidationError as e:
			return _abort_checkout(_CheckoutState(), e)

	def test_abort_checkout_rewrites_the_server_message(self):
		response = self._abort(RAW_VALUATION)
		self.assertIn("To fix:", response["message"])
		self.assertIn("To fix:", frappe.local.message_log[-1]["message"])
		self.assertIn("has no cost price", response["why"])

	def test_abort_checkout_leaves_an_unknown_server_message_alone(self):
		response = self._abort("<ul><li>Credit limit crossed</li></ul>")
		self.assertIsNone(response["action"])
		self.assertEqual(frappe.local.message_log[-1]["message"], "<ul><li>Credit limit crossed</li></ul>")
