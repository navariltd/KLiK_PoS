import { describe, expect, it, vi } from "vitest";
import {
  describeUnresolvedFailure,
  formatQueueFailure,
  stripHtml,
  summariseUnresolvedFailures,
  watchQueuedCheckout,
} from "./queueFailure";

describe("formatQueueFailure", () => {
  it("names the invoice, the customer and the reason", () => {
    expect(
      formatQueueFailure({
        invoice_name: "ACC-SINV-2026-00020",
        customer: "Derick",
        error: "Insufficient Permission for Stock Reservation Entry",
      }),
    ).toBe(
      "Invoice ACC-SINV-2026-00020 for Derick was not submitted: Insufficient Permission for Stock Reservation Entry",
    );
  });

  it("drops the customer when the event omits one", () => {
    expect(formatQueueFailure({ invoice_name: "INV-1", error: "boom" })).toBe(
      "Invoice INV-1 was not submitted: boom",
    );
  });

  it("says so plainly when no reason was recorded", () => {
    // Silence is the failure mode being fixed - never render an empty alert.
    expect(formatQueueFailure({ invoice_name: "INV-1" })).toBe(
      "Invoice INV-1 was not submitted. No reason was recorded.",
    );
  });

  it("still reports something useful for a malformed event", () => {
    expect(formatQueueFailure(null)).toBe("An invoice was not submitted. No reason was recorded.");
    expect(formatQueueFailure({})).toBe("An invoice was not submitted. No reason was recorded.");
  });

  it("ignores whitespace-only fields", () => {
    expect(formatQueueFailure({ invoice_name: "INV-1", customer: "   ", error: "  " })).toBe(
      "Invoice INV-1 was not submitted. No reason was recorded.",
    );
  });
});

describe("summariseUnresolvedFailures", () => {
  it("says nothing when the till is clean", () => {
    expect(summariseUnresolvedFailures([])).toBe("");
  });

  it("uses the singular for one unposted sale", () => {
    expect(summariseUnresolvedFailures([{ invoice_name: "INV-1" }])).toBe(
      "1 sale did not post and is not recorded yet.",
    );
  });

  it("uses the plural for several", () => {
    expect(
      summariseUnresolvedFailures([{ invoice_name: "INV-1" }, { invoice_name: "INV-2" }]),
    ).toBe("2 sales did not post and are not recorded yet.");
  });
});

describe("describeUnresolvedFailure", () => {
  it("names the invoice, customer, amount and reason", () => {
    expect(
      describeUnresolvedFailure({
        invoice_name: "ACC-SINV-2026-00042",
        customer: "ZAODON",
        grand_total: 1430,
        currency: "KES",
        error: "Insufficient Permission",
      }),
    ).toBe("ACC-SINV-2026-00042 · ZAODON · KES 1430 — Insufficient Permission");
  });

  it("degrades to just the invoice when nothing else is known", () => {
    expect(describeUnresolvedFailure({ invoice_name: "INV-1" })).toBe("INV-1");
  });

  it("omits a zero total rather than showing a misleading amount", () => {
    expect(describeUnresolvedFailure({ invoice_name: "INV-1", grand_total: 0 })).toBe("INV-1");
  });
});

describe("stripHtml", () => {
  it("removes markup that frappe.throw embeds in messages", () => {
    expect(
      stripHtml("Insufficient stock for item <strong>BOSCH DISC</strong> in <strong>Main</strong>."),
    ).toBe("Insufficient stock for item BOSCH DISC in Main.");
  });

  it("decodes the entities that come with it", () => {
    expect(stripHtml("A&amp;B &lt;tag&gt;&nbsp;here")).toBe("A&B <tag> here");
  });

  it("is empty for nothing", () => {
    expect(stripHtml(undefined)).toBe("");
    expect(stripHtml(null)).toBe("");
  });
});

describe("markup in rendered failure text", () => {
  it("never reaches the toast", () => {
    expect(
      formatQueueFailure({ invoice_name: "INV-1", error: "no <strong>stock</strong>" }),
    ).toBe("Invoice INV-1 was not submitted: no stock");
  });

  it("never reaches the banner row", () => {
    expect(
      describeUnresolvedFailure({ invoice_name: "INV-1", error: "no <strong>stock</strong>" }),
    ).toBe("INV-1 — no stock");
  });
});

describe("summariseUnresolvedFailures with a capped list", () => {
  it("counts every unposted sale, not just the listed ones", () => {
    // The endpoint caps the list at 20; reporting 20 to a till that has 40 would be the
    // silent truncation this banner exists to prevent.
    expect(summariseUnresolvedFailures([{ invoice_name: "INV-1" }], 40)).toBe(
      "40 sales did not post and are not recorded yet.",
    );
  });

  it("never reports fewer than it is showing", () => {
    expect(
      summariseUnresolvedFailures([{ invoice_name: "INV-1" }, { invoice_name: "INV-2" }], 0),
    ).toBe("2 sales did not post and are not recorded yet.");
  });
});

describe("watchQueuedCheckout", () => {
  const noWait = () => Promise.resolve();

  it("reports the failure once the worker fails the sale", async () => {
    const getStatus = vi
      .fn()
      .mockResolvedValueOnce({ checkout_status: "queued" })
      .mockResolvedValueOnce({
        checkout_status: "failed",
        invoice_name: "POS-1",
        invoice: { customer: "CRN TEST" },
        message: "At least one mode of payment is required for POS invoice.",
      });
    await expect(watchQueuedCheckout("REQ-1", getStatus, { tries: 5, wait: noWait })).resolves.toEqual({
      invoice_name: "POS-1",
      customer: "CRN TEST",
      error: "At least one mode of payment is required for POS invoice.",
    });
    expect(getStatus).toHaveBeenCalledWith("REQ-1");
  });

  it("stops quietly once the sale posts", async () => {
    const getStatus = vi.fn().mockResolvedValue({ checkout_status: "submitted" });
    await expect(watchQueuedCheckout("REQ-1", getStatus, { tries: 5, wait: noWait })).resolves.toBeNull();
    expect(getStatus).toHaveBeenCalledTimes(1);
  });

  it("gives up after its tries, and shrugs off a failed lookup", async () => {
    const getStatus = vi
      .fn()
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValue({ checkout_status: "queued" });
    await expect(watchQueuedCheckout("REQ-1", getStatus, { tries: 3, wait: noWait })).resolves.toBeNull();
    expect(getStatus).toHaveBeenCalledTimes(3);
  });
});

describe("why and To fix", () => {
  it("describeUnresolvedFailure prefers why", () => {
    expect(describeUnresolvedFailure({ invoice_name: "M/1", why: "W.", error: "raw" })).toBe("M/1 — W.");
  });
  it("formatQueueFailure adds the action line", () => {
    expect(formatQueueFailure({ invoice_name: "M/1", why: "W.", action: "Fix." })).toBe("Invoice M/1 was not submitted: W.\nTo fix: Fix.");
  });
  it("watchQueuedCheckout passes why and action through", async () => {
    const getStatus = vi.fn().mockResolvedValue({ checkout_status: "failed", invoice_name: "M/1", message: "m", why: "W.", action: "Fix." });
    expect(await watchQueuedCheckout("r", getStatus)).toMatchObject({ why: "W.", action: "Fix." });
  });
});
