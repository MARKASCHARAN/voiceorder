import { Check, Copy, MessageCircle, X } from "lucide-react";
import { useState } from "react";
import { buildWhatsAppReceiptUrl, formatOrderReceiptText } from "../utils/receipt";

interface WhatsAppSlipModalProps {
  open: boolean;
  onClose: () => void;
  orderId: number;
  shopName?: string | null;
  drugLicenseNo?: string | null;
  phone?: string | null;
  items: Array<{
    product_label: string;
    quantity: number;
    count_unit?: string;
    unit_price_inr: string;
    line_total_inr: string;
  }>;
  totalInr: string;
  confirmedAt?: string | null;
}

export function WhatsAppSlipModal({
  open,
  onClose,
  orderId,
  shopName,
  drugLicenseNo,
  phone,
  items,
  totalInr,
  confirmedAt,
}: WhatsAppSlipModalProps) {
  const [copied, setCopied] = useState(false);
  if (!open) return null;

  const receiptText = formatOrderReceiptText({
    orderId,
    shopName,
    drugLicenseNo,
    items,
    totalInr,
    confirmedAt,
  });
  const waUrl = buildWhatsAppReceiptUrl({
    phone,
    orderId,
    shopName,
    drugLicenseNo,
    items,
    totalInr,
    confirmedAt,
  });

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4 backdrop-blur-xs">
      <div className="vo-card w-full max-w-md overflow-hidden p-5 space-y-4">
        <div className="flex items-center justify-between border-b border-[#EAE5DD] pb-3">
          <div className="flex items-center gap-2">
            <div className="flex h-8 w-8 items-center justify-center rounded-xl bg-emerald-50 text-emerald-700">
              <MessageCircle className="h-4 w-4" />
            </div>
            <div>
              <h3 className="text-sm font-bold text-[#111111]">
                WhatsApp Order Slip Preview
              </h3>
              <p className="text-[11px] text-[#57534E]">
                Order #{orderId} · PTR incl. 5% GST
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="rounded-lg border border-[#EAE5DD] p-1.5 text-[#57534E] hover:text-[#111111]"
            aria-label="Close slip preview"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <pre className="max-h-72 overflow-y-auto whitespace-pre-wrap rounded-xl border border-emerald-200 bg-[#FAF8F5] p-3.5 font-sans text-xs leading-relaxed text-[#111111]">
          {receiptText}
        </pre>

        <div className="flex items-center gap-2 pt-1">
          <a
            href={waUrl}
            target="_blank"
            rel="noopener noreferrer"
            className="inline-flex flex-1 items-center justify-center gap-1.5 rounded-xl bg-[#EA580C] px-3.5 py-2.5 text-xs font-semibold text-white shadow-sm hover:bg-[#C2410C]"
          >
            <MessageCircle className="h-3.5 w-3.5" />
            Send via WhatsApp
          </a>
          <button
            type="button"
            onClick={() => {
              navigator.clipboard.writeText(receiptText);
              setCopied(true);
              window.setTimeout(() => setCopied(false), 1800);
            }}
            className="inline-flex items-center gap-1.5 rounded-xl border border-[#EAE5DD] bg-white px-3.5 py-2.5 text-xs font-semibold text-[#111111] hover:border-[#D6CFC4]"
          >
            {copied ? (
              <Check className="h-3.5 w-3.5 text-emerald-600" />
            ) : (
              <Copy className="h-3.5 w-3.5" />
            )}
            {copied ? "Copied" : "Copy Text"}
          </button>
        </div>
      </div>
    </div>
  );
}

