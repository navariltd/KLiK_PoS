"""Till errors as the cashier should read them: why it happened, then what to do.

`explain(error, doc)` turns ERPNext/PowerPack/klik text into `{"why", "action"}`; `as_text` joins the
two for places that carry only a string. Unrecognised text passes through, cleaned of HTML.
Stored errors stay raw: translate on read, never on write.
"""

import re

import frappe
from frappe.utils import strip_html_tags

SEPARATOR = "\n\nTo fix: "
THIS_SHOP = "this shop"
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}|\d{2}-\d{2}-\d{4}")
_NEEDED = r"(?P<qty>[\d.,]+) units of (?P<item>.+?) needed in (?P<warehouse>.+?)"

# (pattern on HTML-stripped text, why, action). First match wins, so the narrow rules come first.
# Templates use the pattern's named groups plus: warehouse, date, stock_line, price_line.
RULES = [
	(
		r"Valuation Rate for the Item (?P<item>.+?), is required",
		"{item} has no cost price at {warehouse}: no stock of it has been received here, so the sale cannot be recorded.",
		"A manager receives or transfers {item} into {warehouse}, or sets its Valuation Rate on the item. Then Retry.",
	),
	(  # reserved: dated, no "for <voucher>" (that is the negative-stock text)
		_NEEDED + r" on \S+ \S+ to complete this transaction",
		"{item} in {warehouse} is held for other orders that are not finished.",
		"Finish or cancel the held sales of {item}, or ask a manager to receive stock.",
	),
	(
		_NEEDED + r"(?: on \S+ \S+ for .+?)? to complete this transaction",
		"{stock_line}",
		"Sell fewer, or ask a manager to receive or transfer stock.",
	),
	(
		r"(?:Batch|Serial) Nos? .*?mandatory for Item (?P<item>.+)",
		"{item} needs a batch (or serial) number with enough stock.",
		"Pick another batch, or ask a manager to check the item's batches.",
	),
	(
		r"Batch No (?P<batch>.+?) of an Item (?P<item>.+?) has negative stock of quantity (?P<qty>-?[\d.,]+) in the warehouse (?P<warehouse>.+)",
		"Batch {batch} of {item} has run out in {warehouse}.",
		"Pick another batch, or ask a manager to check the item's batches.",
	),
	(
		r"Credit limit has been crossed for customer (?P<customer>.+?) \((?P<used>[\d.,]+)/(?P<limit>[\d.,]+)\)",
		"{customer} has reached their credit limit ({used} of {limit}).",
		"Take payment now, or ask a manager to raise the limit.",
	),
	(
		r"below the minimum selling price|Price approval needed for row|Net selling rate should be at least"
		r"|Net total of this sale should be at least|Row \d+ \(.*?\): price should be at least",
		"{price_line}",
		"Hold for approval, or use the normal price.",
	),
	(
		r"Selling rate for item (?P<item>.+?) is lower than its",
		"{item} is priced below what it cost.",
		"Use a higher price, or ask a manager.",
	),
	(
		r"No (?:shift is )?open shift|No shift is open|open shifts\b|opened on an earlier day",
		"No shift is open on this till for today.",
		"Open a shift, or ask a manager to close yesterday's.",
	),
	(
		r"default Cash or Bank account in Mode of Payments? (?P<mode>.+)",
		"{mode} is not linked to an account.",
		"A manager sets the account on the payment method {mode}.",
	),
	(
		r"Please set Account in Warehouse (?P<warehouse>.+?) or Default Inventory Account",
		"{warehouse} is not linked to a stock account.",
		"A manager sets the warehouse account.",
	),
	(
		r"closed Accounting Period|not authorized to add or update entries before"
		r"|Stock transactions before .+ are frozen|not in any active Fiscal Year",
		"The books are closed for {date}.",
		"A manager reopens the period or checks the date.",
	),
	(
		r"Item (?P<item>.+?) (?:is disabled|has reached its end of life)",
		"{item} is no longer sold.",
		"Remove it from the cart, or ask a manager.",
	),
	(
		r"Document has been modified after you have opened it",
		"Someone else changed this record a moment ago.",
		"Reload and try again.",
	),
]
RULES = [(re.compile(p, re.I | re.S), why, action) for p, why, action in RULES]


def as_text(explained):
	"""`why` and `action` as one string, the form the SPA splits on SEPARATOR."""
	if not explained.get("action"):
		return explained["why"]
	return explained["why"] + SEPARATOR + explained["action"]


def explain(error, doc=None):
	"""`error`: an exception or text. `doc`: the invoice/order or its name, for the warehouse."""
	if isinstance(error, frappe.PermissionError):
		return {
			"why": strip_html_tags(frappe.flags.get("error_message") or str(error)) or "You do not have permission for this.",
			"action": "Ask a manager to check your role.",
		}
	if isinstance(error, frappe.QueryDeadlockError | frappe.QueryTimeoutError):
		return {"why": "The system is busy with another update.", "action": "Try again in a moment."}
	if isinstance(error, frappe.TimestampMismatchError):
		return {"why": "Someone else changed this record a moment ago.", "action": "Reload and try again."}

	raw = str(error or "")
	if SEPARATOR in raw:  # already explained
		why, action = raw.split(SEPARATOR, 1)
		return {"why": strip_html_tags(why).strip(), "action": strip_html_tags(action).strip()}

	text = " ".join(strip_html_tags(raw).split())
	for pattern, why, action in RULES:
		found = pattern.search(text)
		if found:
			ctx = _context(found.groupdict(), text, doc)
			return {"why": why.format(**ctx), "action": action.format(**ctx)}
	return {"why": text or error.__class__.__name__, "action": None}


def _context(groups, text, doc):
	doc = _load(doc)
	ctx = {k: (v or "").strip() for k, v in groups.items()}
	item = ctx.get("item")
	rows = _rows_for(item, doc) if item else []
	row = rows[0] if rows else None
	if not ctx.get("warehouse"):
		ctx["warehouse"] = (row or {}).get("warehouse") or (doc.get("set_warehouse") if doc else None) or THIS_SHOP
	found = _DATE.search(text)
	ctx["date"] = found.group(0) if found else "this date"
	if ctx.get("qty"):
		short = ctx["qty"]
		# Only trust the row qty when it is the whole story: one row, in stock units.
		single = len(rows) == 1 and frappe.utils.flt(row.get("conversion_factor") or 1) == 1
		need = row.get("qty") if single else None
		if need is not None and frappe.utils.flt(need) >= frappe.utils.flt(short.replace(",", "")):
			ctx["stock_line"] = "Only {:g} of {} in {}; this sale needs {:g}.".format(
				frappe.utils.flt(need) - frappe.utils.flt(short.replace(",", "")),
				item,
				ctx["warehouse"],
				frappe.utils.flt(need),
			)
		else:
			ctx["stock_line"] = f"{item} in {ctx['warehouse']} is short by {short}."
	numbered = re.search(r"[Rr]ow(?:\(s\)|s)? #?(\d[\d, ]*\d|\d)", text)
	if re.search(r"Net total of this sale", text) or not numbered:
		ctx["price_line"] = "This sale is priced below the minimum selling price."
	else:
		ctx["price_line"] = f"Row(s) {numbered.group(1)} are priced below the minimum selling price."
	return ctx


def _load(doc):
	if not isinstance(doc, str):
		return doc
	for doctype in ("Sales Invoice", "Sales Order"):
		try:
			return frappe.get_doc(doctype, doc)
		except frappe.DoesNotExistError:
			continue


def _rows_for(item, doc):
	return [
		row
		for row in (doc.get("items") if doc else None) or []
		if item in (row.get("item_code"), row.get("item_name"))
	]
