import frappe
from frappe.tests import IntegrationTestCase

from klik_pos.cashier_messages import as_text, explain

RAW_VALUATION = (
	"Valuation Rate for the Item DRAWER LOCK XIAO BOSHI, is required to do accounting entries "
	"for Sales Invoice M/SI/00106.<br><br>Here are the options to proceed:<li>If the item is "
	"transacting as a Zero Valuation Rate item in this entry, please enable 'Allow Zero Valuation "
	"Rate' in the Sales Invoice Item table.</li><li>If not, you can Cancel / Submit this entry "
	"<strong>after</strong> performing either one below:</li><ul><li>Create an incoming stock "
	"transaction for the Item.</li><li>Mention Valuation Rate in the Item master.</li></ul></li>"
)


def _doc(qty=3):
	return frappe._dict(
		set_warehouse=None,
		items=[frappe._dict(item_code="DL-1", item_name="DRAWER LOCK XIAO BOSHI", warehouse="MBITA - GESA", qty=qty)],
	)


class TestCashierMessages(IntegrationTestCase):
	def test_valuation_rate_names_item_and_warehouse_from_the_invoice(self):
		out = explain(RAW_VALUATION, _doc())
		self.assertEqual(
			out["why"],
			"DRAWER LOCK XIAO BOSHI has no cost price at MBITA - GESA: no stock of it has been received here, so the sale cannot be recorded.",
		)
		self.assertEqual(
			out["action"],
			"A manager receives or transfers DRAWER LOCK XIAO BOSHI into MBITA - GESA, or sets its Valuation Rate on the item. Then Retry.",
		)

	def test_valuation_rate_matches_the_item_code_and_falls_back_to_set_warehouse(self):
		raw = RAW_VALUATION.replace("DRAWER LOCK XIAO BOSHI", "DL-1")
		self.assertIn("at MBITA - GESA", explain(raw, _doc())["why"])
		doc = frappe._dict(set_warehouse="Main - X", items=[])
		self.assertIn("at Main - X", explain(RAW_VALUATION, doc)["why"])

	def test_valuation_rate_without_doc_says_this_shop(self):
		self.assertIn("at this shop", explain(RAW_VALUATION)["why"])

	def test_valuation_rate_with_unknown_invoice_name_says_this_shop(self):
		self.assertIn("at this shop", explain(RAW_VALUATION, "NO-SUCH-INVOICE")["why"])

	def test_negative_stock_says_what_is_available(self):
		raw = (
			'<strong>2</strong> units of <a href="/app/item/DL-1">DL-1: DRAWER LOCK XIAO BOSHI</a> needed in '
			'<a href="/app/warehouse/MBITA - GESA">MBITA - GESA</a> to complete this transaction.'
		)
		raw = raw.replace("DL-1: DRAWER LOCK XIAO BOSHI", "DL-1")
		out = explain(frappe.exceptions.ValidationError(raw), _doc(qty=3))
		self.assertEqual(out["why"], "Only 1 of DL-1 in MBITA - GESA; this sale needs 3.")
		self.assertEqual(out["action"], "Sell fewer, or ask a manager to receive or transfer stock.")

	def test_negative_stock_without_doc_says_short_by(self):
		raw = (
			"2 units of DL-1 needed in MBITA - GESA on 2026-12-13 10:00:00 for "
			"Sales Invoice M/SI/00106 to complete this transaction."
		)
		self.assertEqual(explain(raw)["why"], "DL-1 in MBITA - GESA is short by 2.")

	def test_negative_stock_is_short_by_when_the_item_is_on_two_rows_or_another_uom(self):
		raw = "2 units of DL-1 needed in MBITA - GESA to complete this transaction."
		two = _doc(qty=3)
		two["items"].append(frappe._dict(item_code="DL-1", item_name="X", warehouse="MBITA - GESA", qty=1))
		self.assertEqual(explain(raw, two)["why"], "DL-1 in MBITA - GESA is short by 2.")
		box = _doc(qty=3)
		box["items"][0]["conversion_factor"] = 12
		self.assertEqual(explain(raw, box)["why"], "DL-1 in MBITA - GESA is short by 2.")

	def test_batch_negative_stock(self):
		raw = (
			"Batch No <strong>B-1</strong> of an Item <strong>DL-1</strong>\n\t\t\t\thas negative stock\n"
			"\t\t\t\tof quantity <strong>-2.0</strong> in the\n\t\t\t\twarehouse MBITA - GESA"
		)
		out = explain(raw)
		self.assertEqual(out["why"], "Batch B-1 of DL-1 has run out in MBITA - GESA.")
		self.assertEqual(out["action"], "Pick another batch, or ask a manager to check the item's batches.")

	def test_permission_message_is_cleaned_of_html(self):
		frappe.flags.error_message = "Not permitted to read <b>Customer</b> X"
		try:
			self.assertEqual(explain(frappe.PermissionError())["why"], "Not permitted to read Customer X")
		finally:
			frappe.flags.error_message = None

	def test_reserved_stock(self):
		raw = "5 units of DL-1 needed in MBITA - GESA on 2026-12-13 10:00:00 to complete this transaction."
		out = explain(raw)
		self.assertEqual(out["why"], "DL-1 in MBITA - GESA is held for other orders that are not finished.")
		self.assertEqual(out["action"], "Finish or cancel the held sales of DL-1, or ask a manager to receive stock.")

	def test_batch_missing(self):
		out = explain("At row 1: Batch No is mandatory for Item DL-1")
		self.assertEqual(out["why"], "DL-1 needs a batch (or serial) number with enough stock.")
		self.assertEqual(out["action"], "Pick another batch, or ask a manager to check the item's batches.")

	def test_credit_limit(self):
		raw = (
			"Credit limit has been crossed for customer ACME Ltd (1500.0/1000.0)<br><br>"
			"Hold the order instead, or take payment."
		)
		out = explain(raw)
		self.assertEqual(out["why"], "ACME Ltd has reached their credit limit (1500.0 of 1000.0).")
		self.assertEqual(out["action"], "Take payment now, or ask a manager to raise the limit.")

	def test_price_floor_keeps_the_phrase_the_hold_button_matches(self):
		out = explain("Row(s) 1, 3 are below the minimum selling price. Use Request Price Approval before submitting.")
		self.assertIn("below the minimum selling price", out["why"])
		self.assertIn("1, 3", out["why"])
		self.assertEqual(out["action"], "Hold for approval, or use the normal price.")

	def test_price_floor_variants(self):
		for raw, rows in (
			("Price approval needed for row(s) 2. Save as draft (or hold the order) and use <b>Request Price Approval</b>.", "2"),
			("Row #4 (Drawer lock): Net selling rate should be at least <b>50.00</b>.", "4"),
			("Row 5 (Drawer lock): price should be at least KES 50.00", "5"),
		):
			out = explain(raw)
			self.assertIn("below the minimum selling price", out["why"], raw)
			self.assertIn(rows, out["why"], raw)
		self.assertEqual(
			explain("Net total of this sale should be at least <b>900</b>.")["why"],
			"This sale is priced below the minimum selling price.",
		)

	def test_selling_rate_lower_than_cost(self):
		raw = (
			"Row #1: Selling rate for item <b>DRAWER LOCK</b> is lower than its <b>Valuation Rate</b>. "
			"Selling <b>net rate</b> should be atleast <b>100</b>."
		)
		out = explain(raw)
		self.assertEqual(out["why"], "DRAWER LOCK is priced below what it cost.")
		self.assertEqual(out["action"], "Use a higher price, or ask a manager.")

	def test_no_open_shift(self):
		for raw in (
			"No shift is open on Till 1. Open one instead.",
			"No open shift. Open a shift before recording an expense.",
			"Till T1 has 2 open shifts. A manager must close the extra shifts first.",
			"Shift POS-OE-1 on T1 was opened on an earlier day. Join it and close it first.",
		):
			out = explain(raw)
			self.assertEqual(out["why"], "No shift is open on this till for today.", raw)
			self.assertEqual(out["action"], "Open a shift, or ask a manager to close yesterday's.")

	def test_mode_of_payment_without_account(self):
		raw = 'Please set default Cash or Bank account in Mode of Payment <a href="/app/mode-of-payment/Mpesa">Mpesa</a>'
		out = explain(raw)
		self.assertEqual(out["why"], "Mpesa is not linked to an account.")
		self.assertEqual(out["action"], "A manager sets the account on the payment method Mpesa.")

	def test_warehouse_without_account(self):
		out = explain("Please set Account in Warehouse MBITA - GESA or Default Inventory Account in Company GESA")
		self.assertEqual(out["why"], "MBITA - GESA is not linked to a stock account.")
		self.assertEqual(out["action"], "A manager sets the warehouse account.")

	def test_closed_books(self):
		for raw in (
			"You cannot create a Sales Invoice within the closed Accounting Period <b>AP-1</b> on 2026-01-31",
			"You are not authorized to add or update entries before 2026-01-31",
			"Stock transactions before 2026-01-31 are frozen",
			"Date 2026-01-31 is not in any active Fiscal Year",
		):
			out = explain(raw)
			self.assertEqual(out["action"], "A manager reopens the period or checks the date.", raw)
			self.assertTrue(out["why"].startswith("The books are closed for "), raw)
		self.assertEqual(explain("Stock transactions before 2026-01-31 are frozen")["why"], "The books are closed for 2026-01-31.")

	def test_item_disabled(self):
		for raw in ("Item DL-1 is disabled", "Item DL-1 has reached its end of life on 2026-01-01"):
			out = explain(raw)
			self.assertEqual(out["why"], "DL-1 is no longer sold.")
			self.assertEqual(out["action"], "Remove it from the cart, or ask a manager.")

	def test_timestamp_mismatch(self):
		for error in (
			frappe.TimestampMismatchError(),
			frappe.ValidationError("Document has been modified after you have opened it (a, b)"),
		):
			out = explain(error)
			self.assertEqual(out["why"], "Someone else changed this record a moment ago.")
			self.assertEqual(out["action"], "Reload and try again.")

	def test_permission_error_uses_the_flagged_message(self):
		frappe.flags.error_message = "Not permitted to read Customer X"
		try:
			out = explain(frappe.PermissionError())
		finally:
			frappe.flags.error_message = None
		self.assertEqual(out["why"], "Not permitted to read Customer X")
		self.assertEqual(out["action"], "Ask a manager to check your role.")

	def test_bare_permission_error(self):
		self.assertEqual(explain(frappe.PermissionError())["why"], "You do not have permission for this.")

	def test_deadlock_reads_as_busy(self):
		out = explain(frappe.QueryDeadlockError(1213, "Deadlock found"))
		self.assertEqual((out["why"], out["action"]), ("The system is busy with another update.", "Try again in a moment."))

	def test_timeout_reads_as_busy(self):
		out = explain(frappe.QueryTimeoutError(1205, "Lock wait timeout exceeded"))
		self.assertEqual(out["why"], "The system is busy with another update.")

	def test_unknown_text_passes_through_cleaned(self):
		self.assertEqual(explain("Qty <b>cannot</b> be a fraction"), {"why": "Qty cannot be a fraction", "action": None})

	def test_unknown_blank_error_names_its_class(self):
		self.assertEqual(explain(frappe.ValidationError())["why"], "ValidationError")

	def test_explained_text_is_idempotent(self):
		text = as_text({"why": "A.", "action": "B."})
		self.assertEqual(text, "A.\n\nTo fix: B.")
		self.assertEqual(explain(text), {"why": "A.", "action": "B."})
		self.assertEqual(explain(frappe.ValidationError(text)), {"why": "A.", "action": "B."})

	def test_as_text_without_action_is_just_why(self):
		self.assertEqual(as_text({"why": "A.", "action": None}), "A.")
