import type { PaymentRequest } from "./api";

type RequestPayment = Partial<PaymentRequest>;

const ledgerFields = [
  "finance_review", "payment_status", "payment_count", "paid_amount", "pending_amount", "actual_payment_date", "payer", "last_payment_registered_at",
] as const;

export function withReviewedPaymentFields<T extends RequestPayment>(draft: T, latest: RequestPayment, original?: RequestPayment): T {
  const changes = ledgerFields.filter((field) => original ? latest[field] !== original[field] : latest.version !== draft.version);
  return {
    ...draft,
    ...Object.fromEntries(changes.map((field) => [field, latest[field]])),
    dingtalk_review_pending: latest.dingtalk_review_pending,
    dingtalk_reviewed_at: latest.dingtalk_reviewed_at,
    dingtalk_payment_review_reason: latest.dingtalk_payment_review_reason,
    dingtalk_payment_review_key: latest.dingtalk_payment_review_key,
    recent_payment_review_pending: latest.recent_payment_review_pending,
  };
}

export function requestPaymentStatus(request: RequestPayment): string {
  if (requestIsPaymentRefused(request)) return "拒绝付款";
  if (request.dingtalk_payment_review_reason) return "付款待核对";
  return String(request.finance_review || request.payment_status || "未付款");
}

export function recentPaymentKind(request: RequestPayment, now = new Date()): "paid" | "partial" | null {
  if (request.recent_payment_review_pending === false) return null;
  const registeredDay = request.last_payment_registered_at?.slice(0, 10);
  if (!registeredDay) return null;
  const hour = 60 * 60 * 1000;
  const shanghaiTime = now.getTime() + 8 * hour;
  const today = new Date(shanghaiTime).toISOString().slice(0, 10);
  const firstDay = new Date(shanghaiTime - 6 * 24 * hour).toISOString().slice(0, 10);
  if (registeredDay < firstDay || registeredDay > today) return null;
  const status = requestPaymentStatus(request);
  if (status === "已付款") return "paid";
  if (status === "部分付款") return "partial";
  return null;
}

export function requestIsPaymentRefused(request: RequestPayment): boolean {
  return request.payment_status === "拒绝付款";
}

export function requestIsCompleted(request: RequestPayment): boolean {
  return ["已付款", "拒绝付款"].includes(requestPaymentStatus(request));
}

export function requestOutstandingAmount(request: RequestPayment): number {
  return requestIsPaymentRefused(request) ? 0 : Number(request.pending_amount || 0);
}

export function requestReadyToPayAmount(request: RequestPayment): number {
  return request.dingtalk_payment_review_reason ? 0 : requestOutstandingAmount(request);
}

export function requestCanAddPayment(request: RequestPayment): boolean {
  return !requestIsPaymentRefused(request) && requestOutstandingAmount(request) > 0;
}

export function matchesPaymentStatusFilter(request: RequestPayment, filter: string): boolean {
  if (!filter.trim()) return true;
  if (filter === "近期付款") return request.recent_payment_review_pending === true;
  return filter === "已完成" ? requestIsCompleted(request) : requestPaymentStatus(request) === filter.trim();
}

export function paymentStatusCounts(requests: RequestPayment[]) {
  const counts = { paid: 0, partial: 0, unpaid: 0, review: 0, refused: 0, completed: 0, total: requests.length };
  for (const request of requests) {
    const status = requestPaymentStatus(request);
    if (status === "已付款") counts.paid += 1;
    if (status === "部分付款") counts.partial += 1;
    if (status === "未付款") counts.unpaid += 1;
    if (status === "付款待核对") counts.review += 1;
    if (status === "拒绝付款") counts.refused += 1;
    if (requestIsCompleted(request)) counts.completed += 1;
  }
  return counts;
}
