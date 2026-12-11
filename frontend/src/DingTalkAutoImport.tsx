import { useEffect, useState, type ReactNode } from "react";
import { ChevronRight, RefreshCw } from "lucide-react";
import {
  api, isApiError, type Batch, type DingtalkAutoImportSummary, type DingtalkAutoImportIssue,
  type DingtalkUnassignedRequest, type ExternalExpenseSourceType, type PaymentRequest,
} from "./api";
import { importIssueReasons, useLanguage } from "./i18n";
import { shanghaiIsoDate } from "./dailyPayablesExport";
import { Modal } from "./Modal";

export type DingtalkImportFilter = "all" | "latest" | "pending";

const sourceNames: Record<ExternalExpenseSourceType, string> = {
  operation: "运营支出", purchase: "采购支出", monthly: "月结付款", logistics: "物流费用支出",
};

export function matchesDingtalkImportFilter(row: Partial<PaymentRequest>, filter: DingtalkImportFilter, summary?: DingtalkAutoImportSummary) {
  if (filter === "pending") return row.dingtalk_review_pending === true;
  if (filter !== "latest") return true;
  if (!summary?.latest_import_day || row.dingtalk_auto_import_day !== summary.latest_import_day || row.copied_from_request_id) return false;
  if (!summary.period_start || !summary.period_end) return true;
  const date = row.raw_extra?.external_source?.application_date;
  return Boolean(date && summary.period_start <= date && date <= summary.period_end && date <= summary.latest_import_day);
}

function importRunMessage(message: string, t: ReturnType<typeof useLanguage>["t"]) {
  const sources = /^(.+)（([^（）]+)）$/.exec(message);
  return sources ? t(message, `${t(sources[1])} (${sources[2].split("、").map((name) => t(name)).join(", ")})`) : t(message);
}

export function useDingtalkImportSummary(batchId: number | null | undefined, refreshToken: number) {
  const [result, setResult] = useState<{ batchId: number | null; summary?: DingtalkAutoImportSummary; error?: string }>();
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    if (batchId === undefined) return;
    const controller = new AbortController();
    api.dingtalkImportSummary(batchId, controller.signal)
      .then((summary) => { if (!controller.signal.aborted) setResult({ batchId, summary }); })
      .catch((error) => { if (!controller.signal.aborted) setResult({ batchId, error: error.message }); });
    return () => controller.abort();
  }, [batchId, refreshToken, revision]);
  return {
    summary: result?.batchId === batchId ? result?.summary : undefined,
    error: result?.batchId === batchId ? result?.error : undefined,
    reload: () => setRevision((value) => value + 1),
    update: (summary: DingtalkAutoImportSummary) => {
      if (batchId !== undefined) setResult((current) => current?.batchId === batchId ? { batchId, summary } : current);
      setRevision((value) => value + 1);
    },
  };
}

export function DingtalkAutoImportPanel({ batch, data, filter, onFilter, pendingCount, onLookup, lookupEnabled, onRefresh, hasUnsavedChanges }: {
  batch: Batch;
  data: ReturnType<typeof useDingtalkImportSummary>;
  filter: DingtalkImportFilter;
  onFilter: (filter: DingtalkImportFilter) => void;
  pendingCount: number;
  onLookup: (issue: DingtalkAutoImportIssue) => void;
  lookupEnabled: boolean;
  onRefresh: () => Promise<void>;
  hasUnsavedChanges: boolean;
}) {
  const { t } = useLanguage();
  const { summary, error, reload } = data;
  const [issuesOpen, setIssuesOpen] = useState(false);
  const [saving, setSaving] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [saveError, setSaveError] = useState("");
  const run = summary?.latest_run;
  const latestDay = summary?.latest_import_day;
  const runHasLatestRows = run?.status === "succeeded" && run.imported_count > 0 && run.run_day === latestDay;
  const today = shanghaiIsoDate();
  const canSetTarget = batch.status === "draft" && batch.start_date && batch.end_date && batch.start_date <= today && today <= batch.end_date;
  const catchUp = summary?.catch_up;
  const changeTarget = summary?.designated_batch_id !== batch.id;
  const canRetryCatchUp = !changeTarget && (catchUp?.status === "failed" || catchUp?.status === "waiting");

  async function setTarget() {
    if (hasUnsavedChanges) return;
    if (changeTarget && !window.confirm(t(
      `设为目标后将补导「${batch.name}」期间符合条件的请款。确认继续？`,
      `Al seleccionar «${batch.name}» se importarán las solicitudes elegibles de ese período. ¿Continuar?`,
    ))) return;
    setSaving(true);
    setSaveError("");
    try {
      const summary = await api.setDingtalkImportTarget(batch.id);
      data.update(summary);
      if (summary.catch_up?.imported_count) await onRefresh();
    } catch (err) {
      setSaveError((err as Error).message);
    } finally {
      setSaving(false);
    }
  }

  async function refresh() {
    setRefreshing(true);
    setSaveError("");
    try {
      await onRefresh();
    } catch (err) {
      setSaveError((err as Error).message);
    } finally {
      setRefreshing(false);
    }
  }

  return <section className="auto-import-panel" aria-label={t("钉钉自动导入", "Importación automática de DingTalk")}>
    <div className="auto-import-heading">
      <strong>{t("钉钉自动导入", "Importación automática de DingTalk")}</strong>
      {summary && summary.target_batch_id !== batch.id && <span>{summary.target_batch_id
        ? t(`目标批次 · ${summary.target_batch_name || summary.target_batch_id}`, `Lote de destino · ${summary.target_batch_name || summary.target_batch_id}`)
        : t("尚未指定目标批次", "Lote de destino sin asignar")}</span>}
      {summary && canSetTarget && (changeTarget || canRetryCatchUp) &&
        <button type="button" className="text-button" disabled={saving || hasUnsavedChanges} onClick={setTarget}>
          {saving ? t("补导中", "Importando")
            : canRetryCatchUp ? t("重试补导", "Reintentar importación")
            : t("设本批次为目标", "Usar este lote como destino")}
        </button>}
      {catchUp && <span className="auto-import-run" role="status">
        {catchUp.status === "succeeded" ? t(`补导完成 · ${catchUp.imported_count ?? 0} 条`, `Importación completada · ${catchUp.imported_count ?? 0}`)
          : catchUp.status === "failed" ? t("补导失败", "Falló la importación pendiente")
          : catchUp.imported_count
            ? t(`已补导 ${catchUp.imported_count} 条，等待其余来源`, `${catchUp.imported_count} importadas, quedan orígenes pendientes`)
            : t("等待补导", "Importación pendiente")}
        {catchUp.message && <span>{importRunMessage(catchUp.message, t)}</span>}
      </span>}
      {run && <span className="auto-import-run" role="status">
        <time dateTime={run.finished_at || run.run_day}>{run.finished_at?.replace("T", " ").slice(0, 16) || run.run_day}</time>
        {run.status === "succeeded" && !runHasLatestRows && <span>{t(`新增 ${run.imported_count} 条`, `${run.imported_count} nuevas`)}</span>}
        {run.status === "waiting" && !run.message && <span>{t("等待源数据更新", "En espera de los datos de origen")}</span>}
        {run.status === "failed" && <strong>{t("导入失败", "Falló la importación")}</strong>}
        {run.message && <span>{importRunMessage(run.message, t)}</span>}
      </span>}
      {!error && !summary && <span role="status">{t("加载中", "Cargando")}</span>}
      {summary?.target_batch_id === batch.id && !run && !catchUp && <span>{t("暂无自动导入记录", "Sin importaciones automáticas")}</span>}
    </div>
    <div className="auto-import-filters">
      {(latestDay || filter === "latest") && <button type="button" className="text-button" aria-pressed={filter === "latest"}
        title={latestDay ? t(`查看 ${latestDay} 新增的请款`, `Ver las solicitudes incorporadas el ${latestDay}`) : undefined}
        onClick={() => onFilter(filter === "latest" ? "all" : "latest")}>
        {runHasLatestRows ? t(`新增 ${run.imported_count} 条`, `${run.imported_count} nuevas`) : t("最近新增", "Últimas incorporaciones")}
      </button>}
      {(pendingCount > 0 || filter === "pending") && <button type="button" className="text-button" aria-pressed={filter === "pending"} onClick={() => onFilter(filter === "pending" ? "all" : "pending")}>
        {t(`待财务核对 ${pendingCount}`, `Pendientes de revisión ${pendingCount}`)}
      </button>}
      {summary && summary.open_issue_count > 0 && <button type="button" className="text-button" onClick={() => setIssuesOpen(true)}>
        {t(`导入异常 ${summary.open_issue_count}`, `Incidencias ${summary.open_issue_count}`)}
      </button>}
      {summary && (!summary.target_batch_id || summary.unassigned_count > 0) &&
        <DingtalkUnassignedButton count={summary.unassigned_count} />}
      <button type="button" className="text-button" disabled={refreshing || hasUnsavedChanges} onClick={refresh}
        aria-label={refreshing ? t("刷新中", "Actualizando") : t("刷新", "Actualizar")}
        title={hasUnsavedChanges ? t("请先保存或放弃未保存修改", "Guarde o descarte los cambios antes de actualizar.") : t("刷新", "Actualizar")}>
        <RefreshCw size={15} aria-hidden="true" className={refreshing ? "sync-progress-spinner" : undefined} />
      </button>
    </div>
    {saveError && <p role="alert" className="error-text">{saveError}</p>}
    {error && <div role="alert">{error} <button type="button" className="text-button" onClick={reload}>{t("重试", "Reintentar")}</button></div>}
    {issuesOpen && <ImportIssues batchId={batch.id} onClose={() => setIssuesOpen(false)} onLookup={(issue) => { setIssuesOpen(false); onLookup(issue); }} lookupEnabled={lookupEnabled} />}
  </section>;
}

export function DingtalkUnassignedButton({ count }: { count?: number }) {
  const { t } = useLanguage();
  const [open, setOpen] = useState(false);
  return <>
    <button type="button" className="text-button" onClick={() => setOpen(true)}>
      {count === undefined ? t("待归批", "Sin lote") : t(`待归批 ${count}`, `Sin lote ${count}`)}
    </button>
    {open && <UnassignedRequests onClose={() => setOpen(false)} />}
  </>;
}

function UnassignedRequests({ onClose }: { onClose: () => void }) {
  const { t } = useLanguage();
  const [input, setInput] = useState("");
  const [query, setQuery] = useState({ approvalNo: "" });
  const [requests, setRequests] = useState<DingtalkUnassignedRequest[] | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    setRequests(null);
    setError("");
    api.dingtalkUnassignedRequests(query.approvalNo, controller.signal)
      .then((value) => { if (!controller.signal.aborted) setRequests(value.requests); })
      .catch((error: Error) => { if (!controller.signal.aborted) setError(error.message); });
    return () => controller.abort();
  }, [query]);
  return <Modal title={t("待归批的钉钉请款", "Solicitudes de DingTalk sin lote")} onClose={onClose}>
    <form className="auto-import-search" onSubmit={(event) => { event.preventDefault(); setQuery({ approvalNo: input.trim() }); }}>
      <input type="search" autoFocus maxLength={100} value={input} onChange={(event) => setInput(event.target.value)}
        aria-label={t("钉钉单号", "Número de DingTalk")} placeholder={t("输入钉钉单号", "Número de DingTalk")} />
      <button type="submit" className="ghost-button">{t("查询", "Buscar")}</button>
    </form>
    {error ? <p role="alert" className="error-text">{error}</p>
      : requests === null ? <p role="status">{t("加载中", "Cargando")}</p>
      : requests.length === 0 ? <p>{t("没有符合条件的待归批请款", "No hay solicitudes sin lote que coincidan")}</p>
      : <ul className="auto-import-issues">{requests.map((item) =>
        <li key={`${item.source_type}:${item.source_id}`}><strong>{item.approval_no}</strong>
          <small>{t(sourceNames[item.source_type])} · {item.application_date}</small></li>
      )}</ul>}
  </Modal>;
}

function ImportIssues({ batchId, onClose, onLookup, lookupEnabled }: {
  batchId: number;
  onClose: () => void;
  onLookup: (issue: DingtalkAutoImportIssue) => void;
  lookupEnabled: boolean;
}) {
  const { t } = useLanguage();
  const [issues, setIssues] = useState<DingtalkAutoImportIssue[] | null>(null);
  const [error, setError] = useState("");
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    setError("");
    api.dingtalkImportIssues(batchId, controller.signal)
      .then((value) => { if (!controller.signal.aborted) setIssues(value.issues); })
      .catch((err) => { if (!controller.signal.aborted) setError(err.message); });
    return () => controller.abort();
  }, [batchId, revision]);
  return <Modal title={t("导入异常", "Incidencias de importación")} onClose={onClose}>
    {error ? <p role="alert" className="error-text">{error} <button type="button" className="text-button" onClick={() => setRevision((v) => v + 1)}>{t("重试", "Reintentar")}</button></p>
      : issues === null ? <p role="status">{t("加载中", "Cargando")}</p>
      : !issues.length ? <p>{t("没有待处理的异常", "No hay incidencias abiertas")}</p>
      : <ul className="auto-import-issues">{issues.map((item) => <li key={`${item.source_type}:${item.source_id}`}>
        <div>
          <button type="button" className="text-button" disabled={!lookupEnabled} onClick={() => onLookup(item)}
            aria-label={t(`查看来源单 ${item.approval_no || item.source_id}`, `Ver solicitud de origen ${item.approval_no || item.source_id}`)}>
            {item.approval_no || item.source_id}<ChevronRight size={14} aria-hidden="true" />
          </button>
          <small>{t(sourceNames[item.source_type] || item.source_type)} · {item.application_date || item.first_seen_day}</small>
        </div>
        <span>{importIssueReasons(item.reason).map((part) => t(part)).join(" · ")}</span>
      </li>)}</ul>}
  </Modal>;
}

function DingtalkPaymentReviewReason({ reason }: { reason: string }) {
  const { t } = useLanguage();
  const outsidePeriod = /^申请日期 (\d{4}-\d{2}-\d{2}) 不在原自动导入批次内，请核对是否仍需付款$/.exec(reason);
  const text = outsidePeriod
    ? t(reason, `La fecha de solicitud (${outsidePeriod[1]}) queda fuera del lote original de importación. Compruebe si el saldo sigue pendiente.`)
    : t(reason);
  return <span className="payment-review-reason">{text}</span>;
}

export function DingtalkReviewControl({ batch, record, onReviewChanged, showReview = true, originalAction }: {
  batch: Batch;
  record: Partial<PaymentRequest>;
  onReviewChanged?: (id: number, reviewedAt?: string) => Promise<void>;
  showReview?: boolean;
  originalAction?: ReactNode;
}) {
  const { t } = useLanguage();
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const hasReview = showReview && (record.dingtalk_review_pending || record.dingtalk_reviewed_at || record.dingtalk_auto_import_day);
  if (!record.id || (!hasReview && !originalAction)) return null;
  const id = record.id;
  const holdReason = record.dingtalk_payment_review_reason;
  async function review() {
    const key = holdReason ? record.dingtalk_payment_review_key || undefined : undefined;
    if (!onReviewChanged || (holdReason && !key)) return;
    if (holdReason && !window.confirm(t(
      `恢复后，${record.dingding_id || `#${id}`} 的未付余额将重新计入待付款。确认这笔余额仍需支付？`,
      `El saldo de ${record.dingding_id || `#${id}`} volverá a incluirse en los pagos pendientes. ¿Confirma que aún se adeuda?`,
    ))) return;
    setSaving(true);
    setError("");
    try {
      const { reviewed_at } = await api.reviewDingtalkRequest(batch.id, id, key);
      await onReviewChanged(id, reviewed_at);
    } catch (err) {
      setError((err as Error).message);
      if (isApiError(err) && err.status === 409) {
        try {
          await onReviewChanged(id);
        } catch (refreshError) {
          setError((refreshError as Error).message);
        }
      }
    } finally {
      setSaving(false);
    }
  }
  return <div className="dingtalk-review-control">
    {hasReview && <>
      <span>{t("财务核对", "Revisión financiera")}</span>
      <strong role="status">{holdReason ? t("付款待核对")
        : record.dingtalk_reviewed_at ? t(`已核对 · ${record.dingtalk_reviewed_at.replace("T", " ").slice(0, 16)}`, `Revisada · ${record.dingtalk_reviewed_at.replace("T", " ").slice(0, 16)}`)
        : t("待核对", "Pendiente de revisión")}</strong>
      {holdReason && <DingtalkPaymentReviewReason reason={holdReason} />}
      {onReviewChanged && batch.status === "draft" && record.dingtalk_review_pending && <button type="button" className="ghost-button" disabled={saving || Boolean(holdReason && !record.dingtalk_payment_review_key)} onClick={review}>
        {saving ? t("保存中", "Guardando") : holdReason
          ? t("恢复待付款", "Reactivar pago pendiente")
          : t("标为已核对", "Marcar como revisada")}
      </button>}
      {error && <span role="alert" className="error-text">{error}</span>}
    </>}
    {originalAction && <div className="dingtalk-review-original">{originalAction}</div>}
  </div>;
}
