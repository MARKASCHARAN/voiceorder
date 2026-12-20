export function maskPhoneNumber(phone: string | null | undefined): string {
  if (!phone) return "";
  const cleaned = phone.trim();
  if (cleaned.length <= 6) return cleaned;
  const digits = cleaned.replace(/\D/g, "");
  if (digits.length >= 10) {
    const prefix = cleaned.startsWith("+") ? `+${digits.slice(0, digits.length - 10)} ` : "";
    const last4 = digits.slice(-4);
    return `${prefix}•••••• ${last4}`;
  }
  return `${cleaned.slice(0, 3)}•••${cleaned.slice(-4)}`;
}

export function formatOrderReceiptText(params: {
  orderId: number;
  shopName?: string | null;
  drugLicenseNo?: string | null;
  items: Array<{
    product_label: string;
    quantity: number;
    count_unit?: string;
    unit_price_inr: string;
    line_total_inr: string;
  }>;
  totalInr: string;
  confirmedAt?: string | null;
}): string {
  const { orderId, shopName, drugLicenseNo, items, totalInr, confirmedAt } = params;
  const shop = shopName?.trim() || "Walk-in Chemist";
  const dlPart = drugLicenseNo?.trim() ? ` (DL: ${drugLicenseNo.trim()})` : "";
  const dateStr = confirmedAt
    ? new Date(confirmedAt).toLocaleString("en-IN", {
        timeZone: "Asia/Kolkata",
        dateStyle: "medium",
        timeStyle: "short",
      })
    : new Date().toLocaleString("en-IN", {
        timeZone: "Asia/Kolkata",
        dateStyle: "medium",
        timeStyle: "short",
      });

  const lines = items.map(
    (it) =>
      `• ${it.quantity} × ${it.product_label}${it.count_unit ? ` (${it.count_unit})` : ""} @ ${it.unit_price_inr} = ${it.line_total_inr}`
  );

  return [
    "VoiceOrder Pharma — Order Confirmed ✅",
    `Order #${orderId} | ${shop}${dlPart}`,
    `Date: ${dateStr} IST`,
    "",
    ...lines,
    "",
    `Total (PTR incl. 5% GST): ${totalInr}`,
    "Est. Dispatch: Same-day afternoon van",
    "Note: Prescription-only items excluded & queued for pharmacist verification.",
  ].join("\n");
}

export function buildWhatsAppReceiptUrl(params: {
  phone?: string | null;
  orderId: number;
  shopName?: string | null;
  drugLicenseNo?: string | null;
  items: Array<{
    product_label: string;
    quantity: number;
    count_unit?: string;
    unit_price_inr: string;
    line_total_inr: string;
  }>;
  totalInr: string;
  confirmedAt?: string | null;
}): string {
  const digits = (params.phone || "").replace(/\D/g, "");
  const text = formatOrderReceiptText(params);
  if (digits.length >= 10) {
    return `https://wa.me/${digits}?text=${encodeURIComponent(text)}`;
  }
  return `https://wa.me/?text=${encodeURIComponent(text)}`;
}
