import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { PublicPaymentLink } from "@/lib/payment-links";

import { PaymentForm } from "./payment-form";

vi.mock("qrcode", () => ({
  default: { toCanvas: vi.fn().mockResolvedValue(undefined) },
}));

const link: PublicPaymentLink = {
  merchant_name: "Test Merchant",
  amount: "25000.00",
  currency: "TZS",
  description: "Invoice for services",
  customer_name: null,
  customer_phone: null,
  expires_at: null,
  allowed_payment_methods: ["USSD_PUSH", "STK_PUSH", "SELCOM_PESA_PUSH", "DYNAMIC_QR"],
  status: "ACTIVE",
  success_redirect_url: null,
  failure_redirect_url: null,
};

describe("PaymentForm", () => {
  let fetchMock: ReturnType<typeof vi.fn>;

  beforeEach(async () => {
    fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    const QRCode = (await import("qrcode")).default;
    vi.mocked(QRCode.toCanvas).mockClear();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("shows PAYMENT REQUEST, amount, and description — no merchant-name eyebrow", () => {
    render(<PaymentForm slug="test-slug" link={link} />);

    expect(screen.getByText("Payment Request")).toBeInTheDocument();
    expect(screen.queryByText("Paying Test Merchant")).not.toBeInTheDocument();
    expect(screen.queryByText(/PAYING MERCHANT/i)).not.toBeInTheDocument();
    expect(screen.getByText("TZS 25,000.00")).toBeInTheDocument();
    expect(screen.getByText("Invoice for services")).toBeInTheDocument();
  });

  it("shows the InfinityPay logo mark in the header", () => {
    render(<PaymentForm slug="test-slug" link={link} />);

    expect(screen.getByText("InfinityPay")).toBeInTheDocument();
  });

  it("shows exactly the three active payment methods, nothing else", () => {
    render(<PaymentForm slug="test-slug" link={link} />);

    expect(screen.getByRole("button", { name: /Pay by Mobile Money Push/ })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Pay with Selcom Pesa/ })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Scan QR \/ TanQR/ })).toBeInTheDocument();

    expect(screen.queryByText(/Hosted Checkout/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/Pay securely/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/Debit\/Credit Card/i)).not.toBeInTheDocument();
    expect(screen.getByText("Choose how you want to pay")).toBeInTheDocument();
  });

  it("never prints a raw icon name on the payment cards", () => {
    // These were Material Symbols ligatures, where the markup IS the
    // icon's name — so before the icon font loaded the browser painted
    // the words "smartphone", "account_balance_wallet" and
    // "qr_code_scanner" over the card. On the one screen where someone
    // is deciding whether to hand over money, that reads as broken.
    // They are inline SVG now, which has nothing to fall back to.
    const { container } = render(<PaymentForm slug="test-slug" link={link} />);

    for (const ligature of ["smartphone", "account_balance_wallet", "qr_code_scanner"]) {
      expect(container.textContent).not.toContain(ligature);
    }
  });

  it("draws the payment method icons as SVG, not font glyphs", () => {
    const { container } = render(<PaymentForm slug="test-slug" link={link} />);

    expect(container.querySelectorAll("svg").length).toBeGreaterThanOrEqual(3);
    expect(container.querySelectorAll(".material-symbols-outlined")).toHaveLength(0);
  });

  it("asks for a phone number before submitting Mobile Money Push when the link has none on file", () => {
    render(<PaymentForm slug="test-slug" link={link} />);
    fireEvent.click(screen.getByRole("button", { name: /Pay by Mobile Money Push/ }));

    expect(screen.getByLabelText("Phone number")).toBeInTheDocument();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("submits Mobile Money Push immediately when the link already has a phone on file", async () => {
    fetchMock.mockResolvedValueOnce({
      ok: true,
      json: async () => ({
        success: true,
        data: {
          collection_id: "11111111-1111-1111-1111-111111111111",
          method: "WALLET_PUSH",
          status: "pending",
          message: "Payment prompt sent. Please approve on your phone.",
          qr: null,
          payment_token: null,
          payment_gateway_url: null,
        },
      }),
    });

    render(<PaymentForm slug="test-slug" link={{ ...link, customer_phone: "255747730270" }} />);
    fireEvent.click(screen.getByRole("button", { name: /Pay by Mobile Money Push/ }));

    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
    const [url, init] = fetchMock.mock.calls[0];
    expect(String(url)).toContain("/public/payment-links/test-slug/pay");
    expect(String(url)).not.toContain("/pay/wallet-push");
    expect(init.headers["Idempotency-Key"]).toBeTruthy();
    // The page declares it can show a USSD token; the server decides
    // whether that ever applies.
    expect(JSON.parse(init.body)).toEqual({
      method: "WALLET_PUSH",
      customer_phone: "255747730270",
      accepts_next_actions: ["manual_ussd"],
    });

    await waitFor(() => expect(screen.getByText("Payment prompt sent. Please approve on your phone.")).toBeInTheDocument());
  });

  it("submits Selcom Pesa with the typed phone number", async () => {
    fetchMock.mockResolvedValueOnce({
      ok: true,
      json: async () => ({
        success: true,
        data: {
          collection_id: "22222222-2222-2222-2222-222222222222",
          method: "SELCOM_PESA",
          status: "pending",
          message: "Selcom Pesa prompt sent. Please approve in your Selcom Pesa app.",
          qr: null,
          payment_token: null,
          payment_gateway_url: null,
        },
      }),
    });

    render(<PaymentForm slug="test-slug" link={link} />);
    fireEvent.click(screen.getByRole("button", { name: /Pay with Selcom Pesa/ }));
    fireEvent.change(screen.getByLabelText("Phone number"), { target: { value: "0747730270" } });
    fireEvent.click(screen.getByRole("button", { name: "Send Selcom Pesa prompt" }));

    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
    expect(JSON.parse(fetchMock.mock.calls[0][1].body)).toEqual({
      method: "SELCOM_PESA",
      customer_phone: "0747730270",
    });
    await waitFor(() =>
      expect(screen.getByText("Selcom Pesa prompt sent. Please approve in your Selcom Pesa app.")).toBeInTheDocument(),
    );
    expect(screen.getByRole("button", { name: "Refresh status" })).toBeInTheDocument();
  });

  it("submits Scan QR / TanQR immediately with no phone step, and renders Selcom's exact qr payload unaltered", async () => {
    const selcomQrPayload = "00020101021226580014COM.SELCOM.WWW02..."; // exact Selcom-shaped EMVCo text
    fetchMock.mockResolvedValueOnce({
      ok: true,
      json: async () => ({
        success: true,
        data: {
          collection_id: "33333333-3333-3333-3333-333333333333",
          method: "TANQR",
          status: "pending",
          message: "Scan this QR using your supported payment app.",
          qr: selcomQrPayload,
          payment_token: "80008000",
          payment_gateway_url: null,
        },
      }),
    });

    render(<PaymentForm slug="test-slug" link={link} />);
    fireEvent.click(screen.getByRole("button", { name: /Scan QR \/ TanQR/ }));

    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
    expect(JSON.parse(fetchMock.mock.calls[0][1].body)).toEqual({ method: "TANQR", customer_phone: null });

    await waitFor(() => expect(screen.getByText("Scan this QR using your supported payment app.")).toBeInTheDocument());
    expect(screen.getByText("Token: 80008000")).toBeInTheDocument();

    const QRCode = (await import("qrcode")).default;
    expect(QRCode.toCanvas).toHaveBeenCalledWith(
      expect.anything(),
      selcomQrPayload, // the exact string Selcom returned — never re-derived from order_id/amount/url
      expect.anything(),
    );

    expect(screen.getByText("Open your supported payment app.")).toBeInTheDocument();
    expect(screen.getByText("Choose Scan QR / TanQR.")).toBeInTheDocument();
    expect(screen.getByText("Scan the QR shown here.")).toBeInTheDocument();
    expect(screen.getByText("Confirm payment in your app.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Refresh status" })).toBeInTheDocument();
  });

  it("renders a Selcom-returned URL/image qr as an image, not a re-encoded QR", async () => {
    fetchMock.mockResolvedValueOnce({
      ok: true,
      json: async () => ({
        success: true,
        data: {
          collection_id: "44444444-4444-4444-4444-444444444444",
          method: "TANQR",
          status: "pending",
          message: "Scan this QR using your supported payment app.",
          qr: "https://selcom.example/qr/abc123.png",
          payment_token: null,
          payment_gateway_url: null,
        },
      }),
    });

    render(<PaymentForm slug="test-slug" link={link} />);
    fireEvent.click(screen.getByRole("button", { name: /Scan QR \/ TanQR/ }));

    await waitFor(() => expect(screen.getByAltText("Selcom payment QR code")).toBeInTheDocument());
    expect(screen.getByAltText("Selcom payment QR code")).toHaveAttribute("src", "https://selcom.example/qr/abc123.png");
    const QRCode = (await import("qrcode")).default;
    expect(QRCode.toCanvas).not.toHaveBeenCalled();
  });

  it("shows a failed state with the backend's message when the attempt fails outright", async () => {
    fetchMock.mockResolvedValueOnce({
      ok: true,
      json: async () => ({
        success: true,
        data: {
          collection_id: "11111111-1111-1111-1111-111111111111",
          method: "WALLET_PUSH",
          status: "failed",
          message: "This payment attempt failed.",
          qr: null,
          payment_token: null,
          payment_gateway_url: null,
        },
      }),
    });

    render(<PaymentForm slug="test-slug" link={{ ...link, customer_phone: "255747730270" }} />);
    fireEvent.click(screen.getByRole("button", { name: /Pay by Mobile Money Push/ }));

    await waitFor(() => expect(screen.getByText("This payment attempt failed.")).toBeInTheDocument());
  });

  it("shows the specific validation reason instead of the generic 'Invalid request' on a 422", async () => {
    fetchMock.mockResolvedValueOnce({
      ok: false,
      status: 422,
      json: async () => ({
        success: false,
        error: {
          code: "validation_error",
          message: "Invalid request",
          details: [
            {
              type: "value_error",
              loc: ["body", "customer_phone"],
              msg: "Value error, must be a valid Tanzanian phone number (e.g. 255747730270, 0747730270, or 747730270)",
              input: "not-a-phone",
            },
          ],
        },
      }),
    });

    render(<PaymentForm slug="test-slug" link={{ ...link, customer_phone: "255747730270" }} />);
    fireEvent.click(screen.getByRole("button", { name: /Pay by Mobile Money Push/ }));

    await waitFor(() =>
      expect(
        screen.getByText("must be a valid Tanzanian phone number (e.g. 255747730270, 0747730270, or 747730270)"),
      ).toBeInTheDocument(),
    );
    expect(screen.queryByText("Invalid request")).not.toBeInTheDocument();
  });

  it("falls back to the backend's top-level message when no field-level details are present", async () => {
    fetchMock.mockResolvedValueOnce({
      ok: false,
      status: 409,
      json: async () => ({
        success: false,
        error: { code: "conflict", message: "This payment link cannot be paid (status: EXPIRED)" },
      }),
    });

    render(<PaymentForm slug="test-slug" link={{ ...link, customer_phone: "255747730270" }} />);
    fireEvent.click(screen.getByRole("button", { name: /Pay by Mobile Money Push/ }));

    await waitFor(() =>
      expect(screen.getByText("This payment link cannot be paid (status: EXPIRED)")).toBeInTheDocument(),
    );
  });

  it("polls the collection-status endpoint and shows cancelled/rejected copy distinctly from a generic failure", async () => {
    vi.useFakeTimers();
    try {
      fetchMock
        .mockResolvedValueOnce({
          ok: true,
          json: async () => ({
            success: true,
            data: {
              collection_id: "col-1",
              method: "WALLET_PUSH",
              status: "pending",
              message: "Payment prompt sent. Please approve on your phone.",
              qr: null,
              payment_token: null,
              payment_gateway_url: null,
            },
          }),
        })
        .mockResolvedValueOnce({
          ok: true,
          json: async () => ({ success: true, data: { status: "user_cancelled", message: "You cancelled this payment." } }),
        });

      render(<PaymentForm slug="test-slug" link={{ ...link, customer_phone: "255747730270" }} />);
      fireEvent.click(screen.getByRole("button", { name: /Pay by Mobile Money Push/ }));

      await vi.waitFor(() =>
        expect(screen.getByText("Payment prompt sent. Please approve on your phone.")).toBeInTheDocument(),
      );
      await vi.advanceTimersByTimeAsync(3000);
      await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));

      const [pollUrl] = fetchMock.mock.calls[1];
      expect(String(pollUrl)).toContain("/public/payment-links/test-slug/collections/col-1/status");

      await vi.waitFor(() => expect(screen.getByText("Payment cancelled")).toBeInTheDocument());
      expect(screen.getByText("You cancelled this payment.")).toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });

  it("the Refresh status button checks status immediately, independent of the automatic poll", async () => {
    fetchMock
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({
          success: true,
          data: {
            collection_id: "col-refresh",
            method: "WALLET_PUSH",
            status: "pending",
            message: "Payment prompt sent. Please approve on your phone.",
            qr: null,
            payment_token: null,
            payment_gateway_url: null,
          },
        }),
      })
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({ success: true, data: { status: "completed", message: "Payment completed successfully." } }),
      });

    render(<PaymentForm slug="test-slug" link={{ ...link, customer_phone: "255747730270" }} />);
    fireEvent.click(screen.getByRole("button", { name: /Pay by Mobile Money Push/ }));

    await waitFor(() =>
      expect(screen.getByText("Payment prompt sent. Please approve on your phone.")).toBeInTheDocument(),
    );

    fireEvent.click(screen.getByRole("button", { name: "Refresh status" }));

    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
    const [pollUrl] = fetchMock.mock.calls[1];
    expect(String(pollUrl)).toContain("/public/payment-links/test-slug/collections/col-refresh/status");
    await waitFor(() => expect(screen.getByText("Payment completed")).toBeInTheDocument());
  });

  it("shows a completed state once the poll reports completed", async () => {
    vi.useFakeTimers();
    try {
      fetchMock
        .mockResolvedValueOnce({
          ok: true,
          json: async () => ({
            success: true,
            data: {
              collection_id: "col-2",
              method: "WALLET_PUSH",
              status: "pending",
              message: "Payment prompt sent. Please approve on your phone.",
              qr: null,
              payment_token: null,
              payment_gateway_url: null,
            },
          }),
        })
        .mockResolvedValueOnce({
          ok: true,
          json: async () => ({ success: true, data: { status: "completed", message: "Payment completed successfully." } }),
        });

      render(<PaymentForm slug="test-slug" link={{ ...link, customer_phone: "255747730270" }} />);
      fireEvent.click(screen.getByRole("button", { name: /Pay by Mobile Money Push/ }));

      await vi.waitFor(() =>
        expect(screen.getByText("Payment prompt sent. Please approve on your phone.")).toBeInTheDocument(),
      );
      await vi.advanceTimersByTimeAsync(3000);

      await vi.waitFor(() => expect(screen.getByText("Payment completed")).toBeInTheDocument());
    } finally {
      vi.useRealTimers();
    }
  });

  it("links to the receipt page once payment completes", async () => {
    vi.useFakeTimers();
    try {
      fetchMock
        .mockResolvedValueOnce({
          ok: true,
          json: async () => ({
            success: true,
            data: {
              collection_id: "col-3",
              method: "WALLET_PUSH",
              status: "pending",
              message: "Payment prompt sent. Please approve on your phone.",
              qr: null,
              payment_token: null,
              payment_gateway_url: null,
            },
          }),
        })
        .mockResolvedValueOnce({
          ok: true,
          json: async () => ({ success: true, data: { status: "completed", message: "Payment completed successfully." } }),
        });

      render(<PaymentForm slug="test-slug" link={{ ...link, customer_phone: "255747730270" }} />);
      fireEvent.click(screen.getByRole("button", { name: /Pay by Mobile Money Push/ }));

      await vi.waitFor(() =>
        expect(screen.getByText("Payment prompt sent. Please approve on your phone.")).toBeInTheDocument(),
      );
      await vi.advanceTimersByTimeAsync(3000);

      await vi.waitFor(() => expect(screen.getByText("Payment completed")).toBeInTheDocument());
      expect(screen.getByRole("link", { name: "View & Download Receipt" })).toHaveAttribute(
        "href",
        "/pay/test-slug/receipt/col-3",
      );
    } finally {
      vi.useRealTimers();
    }
  });

  it("does not show a receipt link when a success_redirect_url will navigate the customer away", async () => {
    vi.useFakeTimers();
    try {
      fetchMock
        .mockResolvedValueOnce({
          ok: true,
          json: async () => ({
            success: true,
            data: {
              collection_id: "col-4",
              method: "WALLET_PUSH",
              status: "pending",
              message: "Payment prompt sent. Please approve on your phone.",
              qr: null,
              payment_token: null,
              payment_gateway_url: null,
            },
          }),
        })
        .mockResolvedValueOnce({
          ok: true,
          json: async () => ({ success: true, data: { status: "completed", message: "Payment completed successfully." } }),
        });

      render(
        <PaymentForm
          slug="test-slug"
          link={{ ...link, customer_phone: "255747730270", success_redirect_url: "https://merchant.example/thanks" }}
        />,
      );
      fireEvent.click(screen.getByRole("button", { name: /Pay by Mobile Money Push/ }));

      await vi.waitFor(() =>
        expect(screen.getByText("Payment prompt sent. Please approve on your phone.")).toBeInTheDocument(),
      );
      await vi.advanceTimersByTimeAsync(3000);

      await vi.waitFor(() => expect(screen.getByText("Payment completed")).toBeInTheDocument());
      expect(screen.queryByRole("link", { name: "View & Download Receipt" })).not.toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });
});

describe("PaymentForm network minimum", () => {
  /**
   * Mixx by Yas (Tigo) refuses a push below TZS 1,000. The page catches
   * it so the customer is told while they are typing, rather than
   * watching a prompt that was never going to arrive. The API enforces
   * the same rule — this is convenience, not the control.
   */
  const lowAmountLink: PublicPaymentLink = { ...link, amount: "500.00" };
  const TIGO = "0713000000";
  const VODACOM = "0754000000";

  let fetchMock: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  function openPhoneStep(target: PublicPaymentLink) {
    render(<PaymentForm slug="test-slug" link={target} />);
    fireEvent.click(screen.getByRole("button", { name: /Pay by Mobile Money Push/ }));
  }

  it("explains the Tigo minimum in the customer's own words", () => {
    openPhoneStep(lowAmountLink);
    fireEvent.change(screen.getByLabelText("Phone number"), { target: { value: TIGO } });

    expect(
      screen.getByText(
        "Minimum amount for Tigo / Mixx by Yas is TZS 1,000. " +
          "Please enter TZS 1,000 or more, or use another mobile money network.",
      ),
    ).toBeInTheDocument();
  });

  it("blocks the submit button for a Tigo number below the minimum", () => {
    openPhoneStep(lowAmountLink);
    fireEvent.change(screen.getByLabelText("Phone number"), { target: { value: TIGO } });

    expect(screen.getByRole("button", { name: /Pay by Mobile Money Push/ })).toBeDisabled();
  });

  it("never calls the API for an amount the network would refuse", () => {
    openPhoneStep(lowAmountLink);
    fireEvent.change(screen.getByLabelText("Phone number"), { target: { value: TIGO } });
    fireEvent.submit(screen.getByLabelText("Phone number").closest("form")!);

    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("allows the same amount on a network that accepts it", () => {
    openPhoneStep(lowAmountLink);
    fireEvent.change(screen.getByLabelText("Phone number"), { target: { value: VODACOM } });

    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Pay by Mobile Money Push/ })).toBeEnabled();
  });

  it("says nothing while the number is still being typed", () => {
    // Warning someone before they have finished entering their number is
    // noise, not help.
    openPhoneStep(lowAmountLink);
    fireEvent.change(screen.getByLabelText("Phone number"), { target: { value: "071" } });

    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("lets a Tigo number through once the amount clears the minimum", () => {
    openPhoneStep({ ...link, amount: "1000.00" });
    fireEvent.change(screen.getByLabelText("Phone number"), { target: { value: TIGO } });

    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Pay by Mobile Money Push/ })).toBeEnabled();
  });

  it("shows no provider wording to the customer", () => {
    openPhoneStep(lowAmountLink);
    fireEvent.change(screen.getByLabelText("Phone number"), { target: { value: TIGO } });

    const alertText = screen.getByRole("alert").textContent ?? "";
    expect(alertText.toLowerCase()).not.toContain("selcom");
    expect(alertText.toLowerCase()).not.toContain("error");
    expect(alertText.toLowerCase()).not.toContain("operator_minimum");
  });
});


describe("PaymentForm Mixx by Yas token fallback", () => {
  /**
   * Below TZS 1,000 a Mixx by Yas push is refused. Where the merchant has
   * the token route (manual_ussd_available, decided by the server), the
   * customer is offered a token instead of the red minimum error, and
   * pays by dialling the shortcode. The amount never changes.
   */
  const fallbackLink: PublicPaymentLink = { ...link, amount: "500.00", manual_ussd_available: true };
  const TIGO = "0713000000";
  const TOKEN = "00412345";
  const action = {
    type: "manual_ussd",
    reason: "MIXX_BELOW_PUSH_MINIMUM",
    network: "MIXXBYYAS",
    shortcode: "*150*50*1#",
    payment_token: TOKEN,
    expires_at: null,
    instructions_sw: ["Piga *150*50*1# kwenye simu yako yenye Mixx by Yas."],
    instructions_en: ["Dial *150*50*1# from your Mixx by Yas phone."],
  };

  let fetchMock: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });

  function payResponse(overrides: Record<string, unknown> = {}) {
    return {
      ok: true,
      json: async () => ({
        success: true,
        data: {
          collection_id: "22222222-2222-2222-2222-222222222222",
          method: "WALLET_PUSH",
          status: "pending",
          message: "Waiting for your Mixx by Yas payment.",
          qr: null,
          payment_token: null,
          payment_gateway_url: null,
          next_action: action,
          ...overrides,
        },
      }),
    };
  }

  function typeTigo(target: PublicPaymentLink = fallbackLink) {
    render(<PaymentForm slug="test-slug" link={target} />);
    fireEvent.click(screen.getByRole("button", { name: /Pay by Mobile Money Push/ }));
    fireEvent.change(screen.getByLabelText("Phone number"), { target: { value: TIGO } });
  }

  it("offers the token instead of the blocking minimum error", () => {
    typeTigo();

    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.queryByText(/Please enter TZS 1,000 or more/)).not.toBeInTheDocument();
    expect(screen.getByText("Lipa kwa Mixx by Yas")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Get payment token/ })).toBeEnabled();
  });

  it("keeps the existing error where the merchant does not have the route", () => {
    typeTigo({ ...fallbackLink, manual_ussd_available: false });

    expect(screen.getByRole("alert")).toHaveTextContent("Minimum amount for Tigo / Mixx by Yas is TZS 1,000.");
    expect(screen.getByRole("button", { name: /Pay by Mobile Money Push/ })).toBeDisabled();
  });

  it("keeps the shared floor: below TZS 200 nothing is offered", () => {
    typeTigo({ ...fallbackLink, amount: "150.00" });

    expect(screen.queryByText("Lipa kwa Mixx by Yas")).not.toBeInTheDocument();
    expect(screen.getByRole("alert")).toBeInTheDocument();
  });

  it("shows the token, amount and shortcode instead of a QR, and never mentions a prompt", async () => {
    fetchMock.mockResolvedValueOnce(payResponse());
    typeTigo();
    fireEvent.submit(screen.getByLabelText("Phone number").closest("form")!);

    await waitFor(() => expect(screen.getByText(TOKEN)).toBeInTheDocument());
    const [, init] = fetchMock.mock.calls[0];
    expect(JSON.parse(init.body)).toEqual({
      method: "WALLET_PUSH",
      customer_phone: TIGO,
      accepts_next_actions: ["manual_ussd"],
    });
    // Leading zeros intact, shown as text.
    expect(screen.getByText(TOKEN).textContent).toBe("00412345");
    expect(screen.getByText("TZS 500.00")).toBeInTheDocument();
    expect(screen.getAllByText("*150*50*1#").length).toBeGreaterThan(0);
    expect(screen.getByRole("button", { name: "Copy payment token" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Dial/ })).toHaveAttribute("href", "tel:*150*50*1%23");
    expect(screen.getByRole("button", { name: /Check payment status/ })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Choose another method/ })).toBeInTheDocument();
    expect(screen.getByText(/Usilipe tena ikiwa tayari umekatwa/)).toBeInTheDocument();
    expect(screen.queryByText(/Scan the QR/)).not.toBeInTheDocument();
    expect(screen.queryByText(/sent to your phone/i)).not.toBeInTheDocument();
    // Never asks for a PIN on this page.
    expect(screen.queryByLabelText(/PIN/i)).not.toBeInTheDocument();
  });

  it("moves to success only when the status check says completed", async () => {
    fetchMock
      .mockResolvedValueOnce(payResponse())
      .mockResolvedValueOnce({ ok: true, json: async () => ({ success: true, data: { status: "pending", message: "Waiting" } }) })
      .mockResolvedValueOnce({ ok: true, json: async () => ({ success: true, data: { status: "completed", message: "Done" } }) });
    typeTigo();
    fireEvent.submit(screen.getByLabelText("Phone number").closest("form")!);
    await waitFor(() => expect(screen.getByText(TOKEN)).toBeInTheDocument());

    fireEvent.click(screen.getByRole("button", { name: /Check payment status/ }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
    expect(screen.getByText(TOKEN)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Check payment status/ }));
    await waitFor(() => expect(screen.getByText("Payment completed")).toBeInTheDocument());
    // The status endpoint, never the pay endpoint again: no second order.
    expect(String(fetchMock.mock.calls[2][0])).toContain("/collections/22222222-2222-2222-2222-222222222222/status");
  });

  it("shows an expired or failed attempt as such, not as payable", async () => {
    fetchMock
      .mockResolvedValueOnce(payResponse())
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({ success: true, data: { status: "failed", message: "This payment expired." } }),
      });
    typeTigo();
    fireEvent.submit(screen.getByLabelText("Phone number").closest("form")!);
    await waitFor(() => expect(screen.getByText(TOKEN)).toBeInTheDocument());

    fireEvent.click(screen.getByRole("button", { name: /Check payment status/ }));

    await waitFor(() => expect(screen.getByText("This payment expired.")).toBeInTheDocument());
    expect(screen.queryByText(TOKEN)).not.toBeInTheDocument();
  });

  it("shows a provider failure as a failure, with no token", async () => {
    fetchMock.mockResolvedValueOnce(
      payResponse({
        status: "failed",
        message: "We couldn't get a payment token right now. Please choose another method.",
        next_action: null,
      }),
    );
    typeTigo();
    fireEvent.submit(screen.getByLabelText("Phone number").closest("form")!);

    await waitFor(() =>
      expect(screen.getByText("We couldn't get a payment token right now. Please choose another method.")).toBeInTheDocument(),
    );
    expect(screen.queryByText(TOKEN)).not.toBeInTheDocument();
  });

  it("stops checking automatically after a while but keeps the token and warns against paying twice", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    fetchMock
      .mockResolvedValueOnce(payResponse())
      .mockResolvedValue({ ok: true, json: async () => ({ success: true, data: { status: "pending", message: "Waiting" } }) });
    typeTigo();
    fireEvent.submit(screen.getByLabelText("Phone number").closest("form")!);
    await waitFor(() => expect(screen.getByText(TOKEN)).toBeInTheDocument());

    await vi.advanceTimersByTimeAsync(16 * 60 * 1000);

    await waitFor(() => expect(screen.getByText(/We haven't received confirmation yet/)).toBeInTheDocument());
    expect(screen.getByText(TOKEN)).toBeInTheDocument();
    const callsAfterDeadline = fetchMock.mock.calls.length;
    // Bounded: no more than one check per 10 seconds over 15 minutes.
    expect(callsAfterDeadline).toBeLessThanOrEqual(1 + 15 * 6 + 1);
    await vi.advanceTimersByTimeAsync(5 * 60 * 1000);
    expect(fetchMock.mock.calls.length).toBe(callsAfterDeadline);
  });
});

describe("PaymentForm insufficient balance", () => {
  const SW_MESSAGE = "Huna salio la kutosha kukamilisha malipo. Tafadhali ongeza salio, kisha jaribu tena.";
  const EN_MESSAGE =
    "You do not have enough balance to complete this payment. Please top up your mobile-money wallet and try again.";
  let fetchMock: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  function failedPay(overrides: Record<string, unknown> = {}) {
    return {
      ok: true,
      json: async () => ({
        success: true,
        data: {
          collection_id: "col-ib",
          method: "WALLET_PUSH",
          status: "failed",
          message: EN_MESSAGE,
          qr: null,
          payment_token: null,
          payment_gateway_url: null,
          failure_reason_code: "insufficient_balance",
          failure_customer_message_en: EN_MESSAGE,
          failure_customer_message_sw: SW_MESSAGE,
          ...overrides,
        },
      }),
    };
  }

  it("shows the Swahili title and message when the push is refused outright", async () => {
    fetchMock.mockResolvedValueOnce(failedPay());

    render(<PaymentForm slug="test-slug" link={{ ...link, customer_phone: "255754000111" }} />);
    fireEvent.click(screen.getByRole("button", { name: /Pay by Mobile Money Push/ }));

    const title = await screen.findByText("Salio halitoshi");
    expect(title).toHaveAttribute("lang", "sw");
    expect(screen.getByText(SW_MESSAGE)).toHaveAttribute("lang", "sw");
    expect(screen.queryByText(/Pending/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/Payment successful/i)).not.toBeInTheDocument();
    expect(screen.queryByText("Processing your payment")).not.toBeInTheDocument();
    // The retry button stays English and outside the Swahili block.
    expect(screen.getByRole("button", { name: "Try again" })).not.toHaveAttribute("lang");
  });

  it("never retries by itself: a new attempt needs the customer's own click", async () => {
    fetchMock.mockResolvedValueOnce(failedPay());

    render(<PaymentForm slug="test-slug" link={{ ...link, customer_phone: "255754000111" }} />);
    fireEvent.click(screen.getByRole("button", { name: /Pay by Mobile Money Push/ }));
    await screen.findByText("Salio halitoshi");

    fireEvent.click(screen.getByRole("button", { name: "Try again" }));

    // Back to the method choice, with the package still on screen and no
    // second request sent.
    expect(screen.getByText("Choose how you want to pay")).toBeInTheDocument();
    expect(screen.getByText("TZS 25,000.00")).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("shows it when the failure arrives while polling, and stops polling", async () => {
    vi.useFakeTimers();
    try {
      fetchMock
        .mockResolvedValueOnce({
          ok: true,
          json: async () => ({
            success: true,
            data: {
              collection_id: "col-ib",
              method: "WALLET_PUSH",
              status: "pending",
              message: "Payment prompt sent. Please approve on your phone.",
              qr: null,
              payment_token: null,
              payment_gateway_url: null,
            },
          }),
        })
        .mockResolvedValueOnce({
          ok: true,
          json: async () => ({
            success: true,
            data: {
              status: "failed",
              message: EN_MESSAGE,
              failure_reason_code: "insufficient_balance",
              failure_customer_message_en: EN_MESSAGE,
              failure_customer_message_sw: SW_MESSAGE,
            },
          }),
        });

      render(<PaymentForm slug="test-slug" link={{ ...link, customer_phone: "255754000111" }} />);
      fireEvent.click(screen.getByRole("button", { name: /Pay by Mobile Money Push/ }));
      await vi.waitFor(() =>
        expect(screen.getByText("Payment prompt sent. Please approve on your phone.")).toBeInTheDocument(),
      );

      await vi.advanceTimersByTimeAsync(3000);
      await vi.waitFor(() => expect(screen.getByText("Salio halitoshi")).toBeInTheDocument());
      expect(screen.getByText(SW_MESSAGE)).toBeInTheDocument();

      // Terminal: no further status checks.
      await vi.advanceTimersByTimeAsync(30000);
      expect(fetchMock).toHaveBeenCalledTimes(2);
    } finally {
      vi.useRealTimers();
    }
  });

  it("renders server text as text, never as markup", async () => {
    fetchMock.mockResolvedValueOnce(
      failedPay({ failure_reason_code: "provider_declined", message: "<b>declined</b><img src=x onerror=alert(1)>" }),
    );

    const { container } = render(<PaymentForm slug="test-slug" link={{ ...link, customer_phone: "255754000111" }} />);
    fireEvent.click(screen.getByRole("button", { name: /Pay by Mobile Money Push/ }));

    await screen.findByText("<b>declined</b><img src=x onerror=alert(1)>");
    expect(container.querySelector("b")).toBeNull();
    expect(container.querySelector("img[src='x']")).toBeNull();
  });
});
