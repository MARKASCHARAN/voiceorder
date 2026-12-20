import type { DraftItem } from "../types/voiceorder";

/** Mask middle digits of a phone number while keeping country prefix and last 4 digits readable. */
export function maskPhoneNumber(phone: string | null | undefined): string {
  const raw = (phone || "").trim();
  if (!raw) return "";
  if (raw.length <= 6) return raw;
  const prefix = raw.startsWith("+") ? raw.slice(0, 3) : raw.slice(0, 2);
  return `${prefix} •••••• ${raw.slice(-4)}`;
}

/** Build a clean itemized order receipt string for WhatsApp or SMS sharing. */
export function formatOrderReceiptText(params: {
  orderId: number;
  shopName?: string | null;
  items: DraftItem[];
  totalInr: string;
  confirmedAt?: string | null;
}): string {
  const lines = [
    `VoiceOrder Wholesale Receipt #${params.orderId}`,
    params.shopName ? `Retailer: ${params.shopName}` : null,
    "---",
    ...params.items.map(
      (it) => `- ${it.product_label} × ${it.quantity} @ ${it.unit_price_inr} = ${it.line_total_inr}`
    ),
    "---",
    `Total: ${params.totalInr}`,
    params.confirmedAt
      ? `Confirmed: ${new Date(params.confirmedAt).toLocaleString()}`
      : "Status: Confirmed",
  ].filter(Boolean);
  return lines.join("\n");
}

/** Generate a 1-tap wa.me receipt link prefilled with the authoritative confirmed order. */
export function buildWhatsAppReceiptUrl(params: {
  phone?: string | null;
  orderId: number;
  shopName?: string | null;
  items: DraftItem[];
  totalInr: string;
  confirmedAt?: string | null;
}): string {
  const digits = (params.phone || "").replace(/\D/g, "");
  const normalizedPhone =
    digits.length === 10 ? `91${digits}` : digits.length >= 11 ? digits : "";
  const text = encodeURIComponent(formatOrderReceiptText(params));
  return normalizedPhone
    ? `https://wa.me/${normalizedPhone}?text=${text}`
    : `https://wa.me/?text=${text}`;
}

