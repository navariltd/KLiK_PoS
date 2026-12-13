"""Loss of Sale: when a line asks for more than the warehouse holds, sell what is there and
record the rest on the line as LoS Qty."""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from klik_pos.setup.pos_profile_fields import install_los_qty_field, install_pos_profile_feature_fields
from klik_pos.testing import purge_voucher
from klik_pos.tests.pos_fixtures import open_own_shift, pos_profile_settings

ITEM_GROUP = "TEST-LOS-GROUP"
STOCKED = "TEST-LOS-STOCKED"  # 10 in the till's warehouse
EMPTY = "TEST-LOS-EMPTY"  # none anywhere
BATCHED = "TEST-LOS-BATCHED"  # batch-tracked, none anywhere
CUSTOMER = "TEST-LOS-CUSTOMER"
TILL = "TEST-LOS-TILL"


def _make_item(code, has_batch_no=0):
	if frappe.db.exists("Item", code):
		return
	item = frappe.new_doc("Item")
	item.has_batch_no = has_batch_no
	item.item_code = code
	item.item_name = code
	item.item_group = ITEM_GROUP
	item.stock_uom = "Nos"
	item.is_stock_item = 1
	item.is_sales_item = 1
	item.insert(ignore_permissions=True)


class TestLossOfSale(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		install_pos_profile_feature_fields()
		install_los_qty_field()
		frappe.db.commit()
		cls.ready = False
		# Its own shift, opened today, on a copy of a till with a warehouse: the sales below
		# need an open shift, and borrowing one skipped them all when none was open.
		cls.profile = open_own_shift(cls, TILL, prefer=lambda p: frappe.db.get_value("POS Profile", p, "warehouse"))
		if not cls.profile:
			return
		# The desk invoices below go unpaid and _sell(credit=True) sells on credit: say so on
		# this till rather than depend on the copied one allowing it. The copy is dropped
		# at class cleanup, so nothing needs restoring.
		frappe.db.set_value(
			"POS Profile", TILL, {"allow_partial_payment": 1, "custom_allow_credit_sales_as_pos": 1}
		)
		cls.profile.reload()
		cls.warehouse = cls.profile.warehouse
		cls.company = cls.profile.company

		if not frappe.db.exists("Item Group", ITEM_GROUP):
			frappe.get_doc(
				{"doctype": "Item Group", "item_group_name": ITEM_GROUP, "parent_item_group": "All Item Groups", "is_group": 0}
			).insert(ignore_permissions=True)
		_make_item(STOCKED)
		_make_item(EMPTY)
		_make_item(BATCHED, has_batch_no=1)
		if not frappe.db.exists("Customer", CUSTOMER):
			customer = frappe.new_doc("Customer")
			customer.customer_name = CUSTOMER
			customer.customer_type = "Individual"
			customer.customer_group = frappe.db.get_value("Customer Group", {"is_group": 0}, "name")
			customer.territory = frappe.db.get_value("Territory", {"is_group": 0}, "name")
			customer.insert(ignore_permissions=True)
		cls.customer = CUSTOMER

		from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry

		cls.stock_entry = make_stock_entry(
			item_code=STOCKED, target=cls.warehouse, qty=10, basic_rate=10, company=cls.company
		)
		frappe.db.commit()
		cls.ready = True

	@classmethod
	def tearDownClass(cls):
		if getattr(cls, "ready", False):
			for name in frappe.get_all(
				"Sales Invoice Item", filters={"item_code": ["in", [STOCKED, EMPTY, BATCHED]]}, pluck="parent", distinct=True
			):
				cls._drop_invoice(name)
			entry = frappe.get_doc("Stock Entry", cls.stock_entry.name)
			if entry.docstatus == 1:
				entry.flags.ignore_permissions = True
				entry.cancel()
			frappe.delete_doc("Stock Entry", entry.name, force=True, ignore_permissions=True)
			for name in frappe.get_all("Bin", filters={"item_code": ["in", [STOCKED, EMPTY, BATCHED]]}, pluck="name"):
				frappe.delete_doc("Bin", name, force=True, ignore_permissions=True)
			for code in (STOCKED, EMPTY, BATCHED):
				if frappe.db.exists("Item", code):
					frappe.delete_doc("Item", code, force=True, ignore_permissions=True)
			for doctype, name in (("Item Group", ITEM_GROUP), ("Customer", CUSTOMER)):
				if frappe.db.exists(doctype, name):
					frappe.delete_doc(doctype, name, force=True, ignore_permissions=True)
			frappe.db.commit()
		super().tearDownClass()

	@staticmethod
	def _drop_invoice(name):
		if not name or not frappe.db.exists("Sales Invoice", name):
			return
		purge_voucher("Sales Invoice", name)
		frappe.db.commit()

	def setUp(self):
		super().setUp()
		if not getattr(self.__class__, "ready", False):
			self.skipTest("no enabled POS Profile with a warehouse on this site")
		frappe.set_user("Administrator")

	# Task 1

	def test_the_fields_exist(self):
		field = frappe.get_meta("Sales Invoice Item").get_field("custom_los_qty")
		self.assertIsNotNone(field)
		self.assertEqual((field.fieldtype, field.read_only, field.in_list_view, field.no_copy), ("Float", 1, 1, 1))
		self.assertIsNotNone(frappe.get_meta("POS Profile").get_field("custom_enable_loss_of_sale"))
		self.assertFalse(install_los_qty_field(), "a second install must be a no-op")

	def test_available_stock_is_net_of_reservations(self):
		from klik_pos.api.sales_invoice import get_available_stock_map

		keys = {(STOCKED, self.warehouse), (EMPTY, self.warehouse)}
		stock = get_available_stock_map(keys)
		self.assertEqual(stock[(STOCKED, self.warehouse)].available_qty, 10)
		self.assertEqual(stock[(EMPTY, self.warehouse)].available_qty, 0)

		with patch(
			"klik_pos.api.sales_invoice.get_reserved_stock_map",
			return_value={(STOCKED, self.warehouse): 4},
		):
			row = get_available_stock_map(keys)[(STOCKED, self.warehouse)]
		self.assertEqual((row.actual_qty, row.reserved_qty, row.available_qty), (10, 4, 6))

	# Task 2

	def _cart(self, *lines):
		return [
			{"id": code, "quantity": qty, "los_qty": los, "uom": "Nos", "bundle_entries": []}
			for code, qty, los in lines
		]

	def _split(self, cart, enabled=1):
		from klik_pos.overrides.loss_of_sale import split_cart_items

		with pos_profile_settings(self.profile.name, custom_enable_loss_of_sale=enabled):
			return split_cart_items(cart, frappe.get_doc("POS Profile", self.profile.name))

	def test_the_till_sells_what_is_in_stock(self):
		cart = self._cart((STOCKED, 16, 0))
		changes = self._split(cart)
		self.assertEqual((cart[0]["quantity"], cart[0]["los_qty"]), (10, 6))
		self.assertEqual(changes, [{"index": 0, "item_code": STOCKED, "quantity": 10, "los_qty": 6}])

	def test_with_loss_of_sale_off_nothing_changes(self):
		cart = self._cart((STOCKED, 16, 0), (STOCKED, 2, 3))
		self.assertEqual(self._split(cart, enabled=0), [])
		self.assertEqual([(i["quantity"], i["los_qty"]) for i in cart], [(16, 0), (2, 0)])

	def test_an_item_with_no_stock_stays_as_a_zero_line(self):
		cart = self._cart((STOCKED, 4, 0), (EMPTY, 6, 0))
		self._split(cart)
		self.assertEqual([(i["quantity"], i["los_qty"]) for i in cart], [(4, 0), (0, 6)])

	def test_a_batch_item_is_left_alone(self):
		cart = self._cart((STOCKED, 4, 0), (BATCHED, 6, 0))
		self._split(cart)
		self.assertEqual([(i["quantity"], i["los_qty"]) for i in cart], [(4, 0), (6, 0)])

	def test_loss_marked_on_a_batch_line_goes_back_to_its_quantity(self):
		cart = self._cart((STOCKED, 4, 0), (BATCHED, 4, 2))
		changes = self._split(cart)
		self.assertEqual([(i["quantity"], i["los_qty"]) for i in cart], [(4, 0), (6, 0)])
		self.assertEqual(changes, [{"index": 1, "item_code": BATCHED, "quantity": 6, "los_qty": 0}])

	def test_a_sale_with_nothing_in_stock_is_refused(self):
		with self.assertRaisesRegex(frappe.ValidationError, "Nothing on this sale is in stock"):
			self._split(self._cart((EMPTY, 6, 0)))

	def test_reserved_stock_is_not_offered(self):
		cart = self._cart((STOCKED, 16, 0))
		with patch(
			"klik_pos.api.sales_invoice.get_reserved_stock_map",
			return_value={(STOCKED, self.warehouse): 4},
		):
			self._split(cart)
		self.assertEqual((cart[0]["quantity"], cart[0]["los_qty"]), (6, 10))

	def test_splitting_twice_changes_nothing_the_second_time(self):
		cart = self._cart((STOCKED, 16, 0))
		self._split(cart)
		self.assertEqual(self._split(cart), [])

	# Task 3

	def _desk_invoice(self, *rows):
		invoice = frappe.new_doc("Sales Invoice")
		invoice.customer = self.customer
		invoice.company = self.company
		invoice.pos_profile = self.profile.name
		invoice.update_stock = 1
		for code, qty in rows:
			invoice.append("items", {"item_code": code, "qty": qty, "rate": 100, "warehouse": self.warehouse})
		invoice.insert(ignore_permissions=True)
		self.addCleanup(self._drop_invoice, invoice.name)
		return invoice

	def _ledger(self, invoice):
		return {
			row.item_code: row.actual_qty
			for row in frappe.get_all(
				"Stock Ledger Entry",
				filters={"voucher_no": invoice.name, "is_cancelled": 0},
				fields=["item_code", "actual_qty"],
			)
		}

	def test_desk_submit_sells_what_is_in_stock(self):
		invoice = self._desk_invoice((STOCKED, 16))
		with pos_profile_settings(self.profile.name, custom_enable_loss_of_sale=1):
			invoice.submit()
		self.assertEqual((invoice.items[0].qty, invoice.items[0].custom_los_qty), (10, 6))
		self.assertEqual(self._ledger(invoice), {STOCKED: -10})

	def test_desk_zero_stock_line_is_kept_without_a_ledger_entry(self):
		invoice = self._desk_invoice((STOCKED, 4), (EMPTY, 6))
		with pos_profile_settings(self.profile.name, custom_enable_loss_of_sale=1):
			invoice.submit()
		self.assertEqual([(row.qty, row.custom_los_qty) for row in invoice.items], [(4, 0), (0, 6)])
		self.assertEqual(self._ledger(invoice), {STOCKED: -4})

	def test_desk_with_loss_of_sale_off_still_refuses(self):
		invoice = self._desk_invoice((STOCKED, 16))
		with pos_profile_settings(self.profile.name, custom_enable_loss_of_sale=0):
			with self.assertRaises(frappe.ValidationError):
				invoice.submit()

	def test_a_till_invoice_is_not_shortened_on_submit(self):
		# The till split its cart before building the invoice; shortening it again in the
		# worker would bill less than the cashier showed, with no one to tell.
		invoice = self._desk_invoice((STOCKED, 16))
		invoice.custom_is_created_from_klik = 1
		with pos_profile_settings(self.profile.name, custom_enable_loss_of_sale=1):
			with self.assertRaises(frappe.ValidationError) as caught:  # NegativeStockError is one
				invoice.submit()
		self.assertIn("needed", str(caught.exception))
		self.assertEqual((invoice.items[0].qty, invoice.items[0].get("custom_los_qty") or 0), (16, 0))

	def test_desk_sale_with_nothing_in_stock_is_refused(self):
		invoice = self._desk_invoice((EMPTY, 6))
		with pos_profile_settings(self.profile.name, custom_enable_loss_of_sale=1):
			with self.assertRaisesRegex(frappe.ValidationError, "Nothing on this sale is in stock"):
				invoice.submit()

	def test_a_paid_invoice_is_never_shortened(self):
		from klik_pos.overrides.loss_of_sale import before_validate

		mode = frappe.db.get_value("Mode of Payment", {}, "name")
		sources = {
			"paid_amount": {"paid_amount": 50},
			"payment row": {"payments": [{"mode_of_payment": mode, "amount": 50}]},
			"loyalty": {"loyalty_amount": 50},
			"advance": {"total_advance": 50},
		}
		for label, money in sources.items():
			with self.subTest(label):
				invoice = frappe.new_doc("Sales Invoice")
				invoice.update({"customer": self.customer, "company": self.company, "pos_profile": self.profile.name})
				invoice.update_stock = 1
				invoice.update(money)
				invoice.append("items", {"item_code": STOCKED, "qty": 16, "rate": 100, "warehouse": self.warehouse})
				invoice._action = "submit"
				with pos_profile_settings(self.profile.name, custom_enable_loss_of_sale=1):
					before_validate(invoice)
				self.assertEqual((invoice.items[0].qty, invoice.items[0].get("custom_los_qty") or 0), (16, 0))

	# Task 4 - these sell through the till, on the class's own shift.

	def _sell(self, items, enabled=1, credit=False):
		"""A till sale: paid in full, or with credit=True an unpaid credit sale."""
		from klik_pos.api.sales_invoice import CHECKOUT_REQUEST_DOCTYPE, queue_sales_invoice
		from klik_pos.tests.pos_fixtures import payable_total, pick_payment_mode

		request_id = frappe.generate_hash(length=24)
		self.addCleanup(
			lambda: frappe.db.exists(CHECKOUT_REQUEST_DOCTYPE, request_id)
			and frappe.delete_doc(CHECKOUT_REQUEST_DOCTYPE, request_id, force=True, ignore_permissions=True)
		)
		payload = {
			"checkout_request_id": request_id,
			"customer": {"id": self.customer},
			"items": items,
			"businessType": "B2C",
		}
		settings = {"custom_enable_loss_of_sale": enabled}
		if credit:
			payload.update(
				{"isCreditSale": True, "amountPaid": 0, "paymentMethods": [], "dueDate": frappe.utils.add_days(frappe.utils.nowdate(), 7)}
			)
			settings["custom_allow_credit_sales_as_pos"] = 1
		else:
			mode = pick_payment_mode(self.profile.name)
			total = payable_total(self.customer, items, mode)
			payload.update({"amountPaid": total, "paymentMethods": [{"method": mode, "amount": total}]})
		with pos_profile_settings(self.profile.name, **settings):
			response = queue_sales_invoice(payload)
		if response.get("invoice_name"):
			self.addCleanup(self._drop_invoice, response["invoice_name"])
			frappe.db.commit()
		return response

	def test_the_checkout_preview_returns_the_split(self):
		from klik_pos.api.sales_invoice import validate_checkout_invoice

		payload = {
			"customer": {"id": self.customer},
			"items": [{"id": STOCKED, "quantity": 16, "price": 100, "uom": "Nos"}],
			"businessType": "B2C",
		}
		with pos_profile_settings(self.profile.name, custom_enable_loss_of_sale=1):
			response = validate_checkout_invoice(payload)
		self.assertTrue(response["success"], response.get("message"))
		self.assertEqual(
			response["los_adjustments"], [{"index": 0, "item_code": STOCKED, "quantity": 10, "los_qty": 6}]
		)
		self.assertEqual(response["tax_preview"]["items"][0]["qty"], 10)

	def test_a_paid_sale_records_the_loss_on_its_line(self):
		response = self._sell(
			[
				{"id": STOCKED, "quantity": 4, "los_qty": 0, "price": 100, "uom": "Nos"},
				{"id": EMPTY, "quantity": 0, "los_qty": 6, "price": 100, "uom": "Nos"},
			]
		)
		self.assertTrue(response["success"], response.get("message"))
		rows = frappe.get_all(
			"Sales Invoice Item",
			filters={"parent": response["invoice_name"]},
			fields=["item_code", "qty", "custom_los_qty"],
			order_by="idx",
		)
		self.assertEqual([(r.item_code, r.qty, r.custom_los_qty) for r in rows], [(STOCKED, 4, 0), (EMPTY, 0, 6)])
		self.assertFalse(
			frappe.db.exists("Stock Ledger Entry", {"voucher_no": response["invoice_name"], "item_code": EMPTY})
		)

	def test_a_paid_oversell_is_still_refused(self):
		response = self._sell([{"id": STOCKED, "quantity": 16, "los_qty": 0, "price": 100, "uom": "Nos"}])
		self.assertFalse(response["success"])
		self.assertIn("is free to sell", response["message"])

	def _rows(self, invoice_name):
		return [
			(r.item_code, r.qty, r.custom_los_qty)
			for r in frappe.get_all(
				"Sales Invoice Item",
				filters={"parent": invoice_name},
				fields=["item_code", "qty", "custom_los_qty"],
				order_by="idx",
			)
		]

	def test_an_unpaid_sale_whose_stock_moved_is_refused(self):
		# The cashier showed 16; billing 10 without telling the till is not on.
		response = self._sell([{"id": STOCKED, "quantity": 16, "los_qty": 0, "price": 100, "uom": "Nos"}], credit=True)
		self.assertFalse(response["success"], response)
		self.assertIn("Stock changed since checkout", response["message"])

	def test_an_unpaid_sale_the_preview_split_goes_through(self):
		response = self._sell([{"id": STOCKED, "quantity": 10, "los_qty": 6, "price": 100, "uom": "Nos"}], credit=True)
		self.assertTrue(response["success"], response.get("message"))
		self.assertEqual(self._rows(response["invoice_name"]), [(STOCKED, 10, 6)])

	def test_with_loss_of_sale_off_a_paid_sale_records_no_loss(self):
		response = self._sell([{"id": STOCKED, "quantity": 4, "los_qty": 3, "price": 100, "uom": "Nos"}], enabled=0)
		self.assertTrue(response["success"], response.get("message"))
		self.assertEqual(self._rows(response["invoice_name"]), [(STOCKED, 4, 0)])

	def _held_rows(self, save, enabled=1):
		"""save(payload) -> response with order_name; the order's (item, qty, LoS qty) rows."""
		with pos_profile_settings(self.profile.name, custom_enable_loss_of_sale=enabled):
			response = save(
				{
					"customer": {"id": self.customer},
					"items": [
						{"id": STOCKED, "quantity": 2, "los_qty": 0, "price": 100, "uom": "Nos"},
						{"id": EMPTY, "quantity": 0, "los_qty": 6, "price": 100, "uom": "Nos"},
					],
					"status": "held",
				}
			)
		self.assertTrue(response["success"], response.get("message"))
		self.addCleanup(
			lambda: frappe.db.exists("Sales Order", response["order_name"])
			and (frappe.delete_doc("Sales Order", response["order_name"], force=True, ignore_permissions=True), frappe.db.commit())
		)
		return [
			(r.item_code, r.qty, r.custom_los_qty)
			for r in frappe.get_all(
				"Sales Order Item",
				filters={"parent": response["order_name"]},
				fields=["item_code", "qty", "custom_los_qty"],
				order_by="idx",
			)
		]

	def test_a_held_order_keeps_the_till_s_split(self):
		"""So its print and total are for what is in stock; reopening it asks for the full qty again."""
		from klik_pos.api.sales_order import create_held_order

		self.assertEqual(self._held_rows(create_held_order), [(STOCKED, 2, 0), (EMPTY, 0, 6)])

	def test_without_loss_of_sale_a_held_order_holds_what_was_asked_for(self):
		from klik_pos.api.sales_order import create_held_order

		self.assertEqual(self._held_rows(create_held_order, enabled=0), [(STOCKED, 2, 0), (EMPTY, 6, 0)])

	def test_an_mpesa_order_holds_what_was_asked_for(self):
		"""Its push is for the order's total: the full ask."""
		from klik_pos.api.mpesa_order import save_mpesa_order

		self.assertEqual(self._held_rows(save_mpesa_order), [(STOCKED, 2, 0), (EMPTY, 6, 0)])
