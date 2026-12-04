import { useEffect, useState } from "react";
import { api, isApiError, type Batch, type DingtalkAutoImportSummary, type DingtalkAutoImportIssue, type PaymentRequest } from "./api";
import { useLanguage } from "./i18n";
import { shanghaiIsoDate } from "./dailyPayablesExport";
import { Modal } from "./Modal";

export type DingtalkImportFilter = "all" | "latest" | "pending";

export function matchesDingtalkImportFilter(row: Partial<PaymentRequest>, filter: DingtalkImportFilter, latestDay?: string | null) {
  if (filter === "pending") return row.dingtalk_review_pending === true;
  if (filter === "latest") return Boolean(latestDay) && row.dingtalk_auto_import_day === latestDay && !row.copied_from_request_id;
  return true;
}

export function useDingtalkImportSummary(batchId: number | undefined, refreshToken: number) {
  const [result, setResult] = useState<{ batchId: number; summary?: DingtalkAutoImportSummary; error?: string }>();
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    if (!batchId) return;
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
      if (batchId) setResult((current) => current?.batchId === batchId ? { batchId, summary } : current);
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
  onLookup: (approvalNo: string) => void;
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
  const today = shanghaiIsoDate();
  const canSetTarget = batch.status === "draft" && batch.start_date && batch.end_date && batch.start_date <= today && today <= batch.end_date;

  async function setTarget() {
    if (!window.confirm(t(`今后自动导入的请款将写入「${batch.name}」。确认设为目标批次？`, `Las próximas importaciones automáticas se guardarán en «${batch.name}». ¿Usar este lote como destino?`))) return;
    setSaving(true);
    setSaveError("");
    try {
      data.update(await api.setDingtalkImportTarget(batch.id));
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
      {summary && <span>{summary.target_batch_id
        ? t(`目标批次 · ${summary.target_batch_name || summary.target_batch_id}`, `Lote de destino · ${summary.target_batch_name || summary.target_batch_id}`)
        : t("尚未指定目标批次", "Lote de destino sin asignar")}</span>}
      {summary && canSetTarget && summary.target_batch_id !== batch.id &&
        <button type="button" className="text-button" disabled={saving} onClick={setTarget}>{t("设本批次为目标", "Usar este lote como destino")}</button>}
      <button type="button" className="text-button" disabled={refreshing || hasUnsavedChanges} onClick={refresh}
        title={hasUnsavedChanges ? t("请先保存或放弃未保存修改", "Guarde o descarte los cambios antes de actualizar.") : undefined}>
        {refreshing ? t("刷新中", "Actualizando") : t("刷新", "Actualizar")}
      </button>
    </div>
    {saveError && <p role="alert" className="error-text">{saveError}</p>}
    {error ? <div role="alert">{error} <button type="button" className="text-button" onClick={reload}>{t("重试", "Reintentar")}</button></div> : !summary ? <span role="status">{t("加载中", "Cargando")}</span> : <>
      <div className="auto-import-run" role="status">
        {run ? <>
          <span>{run.finished_at?.replace("T", " ").slice(0, 16) || run.run_day}</span>
          {run.status === "succeeded"
            ? <span>{t(`新增 ${run.imported_count} 条 · 异常 ${run.issue_count} 条`, `${run.imported_count} nuevas · ${run.issue_count} incidencias`)}</span>
            : <strong>{run.status === "waiting" ? (run.message ? t(run.message) : t("等待源数据更新", "En espera de los datos de origen")) : t("自动导入失败", "Falló la importación automática")}</strong>}
          {run.status !== "waiting" && run.message && <span>{t(run.message)}</span>}
        </> : t("暂无自动导入记录", "Todavía no hay ejecuciones automáticas")}
      </div>
      <div className="auto-import-filters">
        <button type="button" className="ghost-button" aria-pressed={filter === "latest"} disabled={!summary.latest_import_day}
          onClick={() => onFilter(filter === "latest" ? "all" : "latest")}>
          {t("最近一批新增", "Últimas incorporaciones")}{summary.latest_import_day && <small>{summary.latest_import_day}</small>}
        </button>
        <button type="button" className="ghost-button" aria-pressed={filter === "pending"} onClick={() => onFilter(filter === "pending" ? "all" : "pending")}>
          {t("待财务核对", "Pendientes de revisión financiera")} <b>{pendingCount}</b>
        </button>
        <button type="button" className="text-button" onClick={() => setIssuesOpen(true)}>
          {t("待处理异常", "Incidencias abiertas")} ({summary.open_issue_count})
        </button>
      </div>
    </>}
    {issuesOpen && <ImportIssues onClose={() => setIssuesOpen(false)} onLookup={(no) => { setIssuesOpen(false); onLookup(no); }} lookupEnabled={lookupEnabled} />}
  </section>;
}

function ImportIssues({ onClose, onLookup, lookupEnabled }: {
  onClose: () => void;
  onLookup: (approvalNo: string) => void;
  lookupEnabled: boolean;
}) {
  const { t } = useLanguage();
  const [issues, setIssues] = useState<DingtalkAutoImportIssue[] | null>(null);
  const [error, setError] = useState("");
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    setError("");
    api.dingtalkImportIssues(controller.signal)
      .then((value) => { if (!controller.signal.aborted) setIssues(value.issues); })
      .catch((err) => { if (!controller.signal.aborted) setError(err.message); });
    return () => controller.abort();
  }, [revision]);
  const sources: Record<DingtalkAutoImportIssue["source_type"], string> = {
    operation: t("运营支出", "Gastos operativos"), purchase: t("采购支出", "Gastos de compras"),
    monthly: t("月结付款", "Pagos mensuales"), logistics: t("物流费用支出", "Gastos de logística"),
  };
  return <Modal title={t("自动导入待处理异常", "Incidencias de importación automática")} onClose={onClose}>
    {error ? <p role="alert" className="error-text">{error} <button type="button" className="text-button" onClick={() => setRevision((v) => v + 1)}>{t("重试", "Reintentar")}</button></p>
      : issues === null ? <p role="status">{t("加载中", "Cargando")}</p>
      : !issues.length ? <p>{t("没有待处理的异常", "No hay incidencias abiertas")}</p>
      : <ul className="auto-import-issues">{issues.map((item) => <li key={`${item.source_type}:${item.source_id}`}>
        <strong>{item.approval_no || item.source_id}</strong>
        <small>{sources[item.source_type] || item.source_type} · {item.application_date || item.first_seen_day}</small>
        <span>{item.reason.split(/[；;]/).map((part) => t(part.trim())).join(" · ")}</span>
        {item.approval_no && lookupEnabled && <button type="button" className="text-button" onClick={() => onLookup(item.approval_no!)}>
          {t("在本批次查单", "Buscar en este lote")}
        </button>}
      </li>)}</ul>}
  </Modal>;
}

export function DingtalkPaymentReviewReason({ reason }: { reason: string }) {
  const { t } = useLanguage();
  const outsidePeriod = /^申请日期 (\d{4}-\d{2}-\d{2}) 不在原自动导入批次内，请核对是否仍需付款$/.exec(reason);
  const text = outsidePeriod
    ? t(reason, `La fecha de solicitud (${outsidePeriod[1]}) queda fuera del lote original de importación. Compruebe si el saldo sigue pendiente.`)
    : t(reason);
  return <span className="payment-review-reason" title={text}>{text}</span>;
}

export function DingtalkReviewControl({ batch, record, onReviewChanged }: {
  batch: Batch;
  record: Partial<PaymentRequest>;
  onReviewChanged?: (id: number, reviewedAt?: string) => Promise<void>;
}) {
  const { t } = useLanguage();
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  if (!record.id || (!record.dingtalk_review_pending && !record.dingtalk_reviewed_at && !record.dingtalk_auto_import_day)) return null;
  const id = record.id;
  const holdReason = record.dingtalk_payment_review_reason;
  async function review() {
    const key = holdReason ? record.dingtalk_payment_review_key || undefined : undefined;
    if (!onReviewChanged || (holdReason && !key)) return;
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
    <span>{t("财务核对", "Revisión financiera")}</span>
    <strong role="status">{holdReason ? t("付款待核对")
      : record.dingtalk_reviewed_at ? t(`已核对 · ${record.dingtalk_reviewed_at.replace("T", " ").slice(0, 16)}`, `Revisada · ${record.dingtalk_reviewed_at.replace("T", " ").slice(0, 16)}`)
      : t("待核对", "Pendiente de revisión")}</strong>
    {holdReason && <div className="payment-review-instructions">
      <DingtalkPaymentReviewReason reason={holdReason} />
      <span>{t("请核对流水，已支付的金额请在付款明细登记。", "Revise el movimiento bancario y registre el importe pagado en el detalle de pagos.")}</span>
    </div>}
    {onReviewChanged && batch.status === "draft" && record.dingtalk_review_pending && <button type="button" className="ghost-button" disabled={saving || Boolean(holdReason && !record.dingtalk_payment_review_key)} onClick={review}>
      {saving ? t("保存中", "Guardando") : holdReason
        ? t("确认余额仍应付，恢复待付款", "Confirmar que se adeuda el saldo y reactivar el pago pendiente")
        : t("标为已核对", "Marcar como revisada")}
    </button>}
    {error && <span role="alert" className="error-text">{error}</span>}
  </div>;
}
