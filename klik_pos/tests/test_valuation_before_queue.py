"""A till sale of an item with no cost price is refused before it is queued.

ERPNext refuses it on submit, in the worker, after the invoice has taken its number. The
checkout now looks the rate up first, so it aborts and rolls back, and the cashier is told
to remove the item or Hold the sale.
"""

import inspect
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from klik_pos.api import sales_invoice
from klik_pos.api.sales_invoice import _refuse_missing_valuation, retry_failed_sales_invoice

MODULE = "klik_pos.api.sales_invoice"


def _row(item_code="LOCK", item_name="DRAWER LOCK", **values):
	return {"item_code": item_code, "item_name": item_name, "qty": 1, "warehouse": "MBITA", **values}


def _sale(*rows, **values):
	return frappe.get_doc(
		{
			"doctype": "Sales Invoice",
			"customer": "X",
			"company": "Acme Ltd",
			"update_stock": 1,
			"items": list(rows) or [_row()],
			**values,
		}
	)


def _cached(non_stock=()):
	def get(doctype, name, field):
		if doctype == "Company":
			return "KES"
		return 0 if name in non_stock else 1

	return get


class TestRefuseMissingValuation(FrappeTestCase):
	def _check(self, doc, rate=None, perpetual=True, non_stock=()):
		with (
			patch(f"{MODULE}.get_valuation_rate", return_value=rate) as lookup,
			patch("erpnext.is_perpetual_inventory_enabled", return_value=perpetual),
			patch.object(frappe, "get_cached_value", side_effect=_cached(non_stock)),
		):
			_refuse_missing_valuation(doc)
		return lookup

	def test_refuses_an_item_with_no_cost_anywhere(self):
		with self.assertRaises(frappe.ValidationError) as caught:
			self._check(_sale(), rate=None)
		msg = str(caught.exception)
		self.assertIn("DRAWER LOCK has no cost price at MBITA", msg)
		self.assertIn(
			"To fix: Remove the item, or Hold the sale. A manager then transfers stock in or sets the item's Valuation Rate, and the held sale can be checked out.",
			msg,
		)

	def test_names_every_item_without_cost(self):
		doc = _sale(_row(), _row("PIN", "DOOR PIN"))
		with self.assertRaises(frappe.ValidationError) as caught:
			self._check(doc)
		msg = str(caught.exception)
		self.assertIn("DRAWER LOCK has no cost price", msg)
		self.assertIn("DOOR PIN has no cost price", msg)

	def test_passes_when_a_rate_is_found(self):
		self._check(_sale(), rate=100)

	def test_skips_allow_zero_valuation_rate_rows(self):
		lookup = self._check(_sale(_row(allow_zero_valuation_rate=1)))
		lookup.assert_not_called()

	def test_skips_non_stock_items(self):
		lookup = self._check(_sale(), non_stock=("LOCK",))
		lookup.assert_not_called()

	def test_skips_when_update_stock_is_off(self):
		self._check(_sale(update_stock=0))

	def test_skips_returns(self):
		self._check(_sale(is_return=1))

	def test_skips_without_perpetual_inventory(self):
		self._check(_sale(), perpetual=False)

	def test_calls_get_valuation_rate_without_raising(self):
		lookup = self._check(_sale(), rate=5)
		kwargs = lookup.call_args.kwargs
		self.assertIs(kwargs["raise_error_if_no_rate"], False)
		self.assertEqual(kwargs["company"], "Acme Ltd")
		self.assertEqual(kwargs["currency"], "KES")

	def test_runs_before_queuing(self):
		source = inspect.getsource(sales_invoice._queue_sales_invoice)
		self.assertLess(
			source.index("_refuse_missing_valuation(doc)"), source.index("_mark_invoice_queued(doc")
		)

	def test_draft_submit_checks_before_queuing(self):
		source = inspect.getsource(sales_invoice._submit_draft_invoice)
		self.assertLess(
			source.index("_refuse_missing_valuation(invoice_doc)"),
			source.index("_mark_invoice_queued(invoice_doc"),
		)

	def test_retry_refused_for_missing_cost_leaves_invoice_failed(self):
		inv = _sale(docstatus=0, queue_status="Failed", queue_error="old")
		with (
			patch("frappe.get_doc", return_value=inv),
			patch(f"{MODULE}._needs_shift_check", return_value=False),
			patch(f"{MODULE}.get_valuation_rate", return_value=None),
			patch("erpnext.is_perpetual_inventory_enabled", return_value=True),
			patch.object(frappe, "get_cached_value", side_effect=_cached()),
			patch(f"{MODULE}._update_queue_fields") as update,
		):
			result = retry_failed_sales_invoice("INV-1")
		self.assertFalse(result["success"])
		self.assertIn("To fix:", result["message"])
		update.assert_not_called()
		self.assertEqual((inv.queue_status, inv.queue_error), ("Failed", "old"))
