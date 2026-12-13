"""Till-facing errors leave klik through cashier_messages (spec: cashier-error-messages)."""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from klik_pos.api.sales_invoice import (
	_CheckoutState,
	_abort_checkout,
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
