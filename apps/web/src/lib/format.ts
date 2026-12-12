/** Amounts from the API arrive as strings (Decimal) — never numbers, to avoid
 * float precision surprises in transit. Accepts either here regardless. */
export function formatCurrency(amount: string | number, currency: string): string {
  const value = typeof amount === "string" ? Number(amount) : amount;

  try {
    return new Intl.NumberFormat("en-TZ", {
      style: "currency",
      currency,
      currencyDisplay: "code",
      maximumFractionDigits: 2,
    }).format(value);
  } catch {
    return `${currency} ${value.toLocaleString()}`;
  }
}

/** Masks a phone number or account number for display in the Super Admin
 * withdrawal approval queue — shows only the last 4 characters, e.g.
 * "+255700000000" -> "•••• 0000". Presentation-only: the raw value is never
 * withheld from the API response, only from what's rendered on screen. */
export function maskAccountIdentifier(identifier: string): string {
  const digits = identifier.trim();
  if (digits.length <= 4) return digits;
  return `•••• ${digits.slice(-4)}`;
}

/** Every InfinityPay merchant and operator is in Tanzania, so times are
 * always shown in East Africa Time. Without an explicit zone, a page
 * rendered on the server (Vercel runs on UTC) printed times three hours
 * early: the Super Admin platform-health page said 10:18 at 13:18 EAT. */
export const DISPLAY_TIME_ZONE = "Africa/Dar_es_Salaam";

const dateTimeFormat = new Intl.DateTimeFormat("en-GB", {
  dateStyle: "medium",
  timeStyle: "short",
  timeZone: DISPLAY_TIME_ZONE,
});

export function formatDateTime(iso: string): string {
  return dateTimeFormat.format(new Date(iso));
}
