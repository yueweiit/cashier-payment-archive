import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
  BarChart3,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  ClipboardCopy,
  Clock3,
  ExternalLink,
  FileText,
  History,
  ListChecks,
  LoaderCircle,
  MapPin,
  Paperclip,
  RefreshCcw,
  Search,
  Settings2,
  SlidersHorizontal,
  UserRound,
  X,
} from "lucide-react";
import {
  api,
  scopedApiUrl,
  type MexicoCompanySheet,
  MexicoApproverStat,
  MexicoSyncRun,
  MexicoTrackingDetail,
  MexicoTrackingFilterOptions,
  MexicoTrackingItem,
  MexicoTrackingListParams,
  MexicoTrackingSettings,
  MexicoTrackingSummary,
  MexicoTrackingView,
  MexicoWarningLevel,
  User,
} from "./api";
import { useLanguage } from "./i18n";
import {
  compactDateTime,
  copyTextWithFallback,
  formatOriginalMoney,
  mexicoCompanyLabel,
  mexicoSheetLabel,
  mexicoSourceLabel,
  mexicoSyncPhaseLabel,
} from "./mexicoTracking";
import { MexicoAmountSummary, MexicoMoveDialog, MexicoSheetDirectory, type MoveApproval } from "./MexicoCompanySheets";

type Props = {
  user: User;
  setMessage: (message: string) => void;
};

type MexicoPageMode = "list" | "approvers";

type Filters = {
  keyword: string;
  company: string;
  sourceType: string;
  applicant: string;
  approver: string;
  node: string;
  warning: "" | MexicoWarningLevel;
  requestDateFrom: string;
  requestDateTo: string;
};

const emptySummary: MexicoTrackingSummary = {
  pending: 0,
  history: 0,
  review: 0,
  normal: 0,
  yellow: 0,
  red: 0,
};

const emptyOptions: MexicoTrackingFilterOptions = {
  companies: [],
  sheets: [],
  source_types: [],
  applicants: [],
  approvers: [],
  nodes: [],
};

const emptyFilters: Filters = {
  keyword: "",
  company: "",
  sourceType: "",
  applicant: "",
  approver: "",
  node: "",
  warning: "",
  requestDateFrom: "",
  requestDateTo: "",
};

const terminalSyncStates = new Set(["completed", "failed", "interrupted"]);
const refusalResults = new Set(["refuse", "refused", "reject", "rejected", "disagree", "disagreed"]);

function workflowStatus(item: MexicoTrackingItem) {
  const status = (item.workflow_status || "").trim().toUpperCase();
  const result = (item.workflow_result || "").trim().toLowerCase();
  return status !== "TERMINATED" && status !== "DELETED" && refusalResults.has(result)
    ? "REJECTED"
    : status;
}

function workflowStatusLabel(item: MexicoTrackingItem, language: "zh" | "es") {
  const labels: Record<string, [string, string]> = {
    RUNNING: ["审批中", "En aprobación"],
    COMPLETED: ["已完成", "Completada"],
    REJECTED: ["已拒绝", "Rechazada"],
    TERMINATED: ["已终止", "Terminada"],
    DELETED: ["钉钉已删除", "Eliminada en DingTalk"],
  };
  const value = labels[workflowStatus(item)];
  return value ? (language === "es" ? value[1] : value[0]) : item.workflow_status || "—";
}

function warningLabel(level: MexicoWarningLevel, language: "zh" | "es") {
  if (level === "red") return language === "es" ? "Urgente" : "严重超时";
  if (level === "yellow") return language === "es" ? "Atención" : "需要关注";
  return language === "es" ? "Normal" : "正常";
}

function formatReminder(item: MexicoTrackingItem, language: "zh" | "es") {
  if (!item.reminder) return "";
  return `${item.reminder.zh}\n\n${item.reminder.es}`;
}

function CurrentApprovers({ item }: { item: MexicoTrackingItem }) {
  const { t } = useLanguage();
  if (workflowStatus(item) !== "RUNNING") return null;
  return (
    <div className="mexico-approver-list">
      {item.current_approvers?.length
        ? item.current_approvers.map((name) => <span key={name}>{name}</span>)
        : <span>{item.current_approver_name || t("待识别待办人", "Responsable por identificar")}</span>}
    </div>
  );
}

function CurrentNodes({ item }: { item: MexicoTrackingItem }) {
  const { t } = useLanguage();
  if (workflowStatus(item) !== "RUNNING") return null;
  return (
    <div className="mexico-node-list">
      {item.current_nodes?.length
        ? item.current_nodes.map((node) => <span key={node}>{node}</span>)
        : <span>{item.current_node_name || t("待审批节点", "Etapa pendiente")}</span>}
    </div>
  );
}

export function MexicoTrackingPage({ user, setMessage }: Props) {
  const { language, t } = useLanguage();
  const [mode, setMode] = useState<MexicoPageMode>("list");
  const [view, setView] = useState<MexicoTrackingView>("pending");
  const [sheetId, setSheetId] = useState<number | undefined>();
  const [sheets, setSheets] = useState<MexicoCompanySheet[]>([]);
  const [checkedIds, setCheckedIds] = useState<number[]>([]);
  const [moveRows, setMoveRows] = useState<MoveApproval[] | null>(null);
  const [filters, setFilters] = useState<Filters>(emptyFilters);
  const [appliedFilters, setAppliedFilters] = useState<Filters>(emptyFilters);
  const [showAdvanced, setShowAdvanced] = useState(false);
  const [listResult, setListResult] = useState<{
    params: MexicoTrackingListParams;
    items: MexicoTrackingItem[];
    pages: number;
    total: number;
    amountTotals: Array<{ currency: string; amount: number }>;
    unverified: number;
  } | null>(null);
  const [summary, setSummary] = useState<MexicoTrackingSummary>(emptySummary);
  const [options, setOptions] = useState<MexicoTrackingFilterOptions>(emptyOptions);
  const [settings, setSettings] = useState<MexicoTrackingSettings | null>(null);
  const [approverStats, setApproverStats] = useState<MexicoApproverStat[]>([]);
  const [approverStatsLoading, setApproverStatsLoading] = useState(true);
  const [approverStatsError, setApproverStatsError] = useState("");
  const [page, setPage] = useState(1);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [selectedId, setSelectedId] = useState<number | null>(null);
  const [detail, setDetail] = useState<MexicoTrackingDetail | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [syncRun, setSyncRun] = useState<MexicoSyncRun | null>(null);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const requestSequence = useRef(0);
  const overviewSequence = useRef(0);
  const statsSequence = useRef(0);
  const detailSelection = useRef<number | null>(null);
  const detailRequestSequence = useRef(0);
  const autoSyncStarted = useRef(false);
  const syncPollInFlight = useRef(false);
  const lastRefreshedStateCommit = useRef<string | null>(null);

  const canAdmin = user.role === "admin";
  const canManage = Boolean(user.mexico_sheet_manage);
  const preview = Boolean(user.permission_preview);
  const historyView = view === "history";

  const listParams = useMemo(() => ({
    view,
    company_sheet_id: sheetId,
    page,
    page_size: 50,
    keyword: appliedFilters.keyword,
    company: appliedFilters.company,
    source_type: appliedFilters.sourceType,
    applicant: appliedFilters.applicant,
    approver: appliedFilters.approver,
    node: appliedFilters.node,
    warning: appliedFilters.warning,
    request_date_from: appliedFilters.requestDateFrom,
    request_date_to: appliedFilters.requestDateTo,
  } satisfies MexicoTrackingListParams), [view, sheetId, page, appliedFilters]);
  const visibleList = listResult?.params === listParams ? listResult : null;
  const { items = [], pages = 1, total = 0 } = visibleList ?? {};
  const checkedRows = items.filter((item) => checkedIds.includes(item.id));

  const currentListParams = useRef(listParams);
  useLayoutEffect(() => {
    currentListParams.current = listParams;
  }, [listParams]);

  const loadList = useCallback(async () => {
    const params = currentListParams.current;
    const sequence = ++requestSequence.current;
    const stillCurrent = () => sequence === requestSequence.current && params === currentListParams.current;
    setLoading(true);
    setError("");
    try {
      const response = await api.mexicoTrackingList(params);
      if (!stillCurrent()) return;
      setListResult({ params, items: response.items, pages: response.pages, total: response.total,
        amountTotals: response.amount_totals, unverified: response.unverified_amount_count });
      setCheckedIds([]);
      const lastPage = Math.max(1, response.pages);
      if (params.page > lastPage) setPage(lastPage);
    } catch (reason) {
      if (stillCurrent()) setError((reason as Error).message);
    } finally {
      if (stillCurrent()) setLoading(false);
    }
  }, []);

  const loadOverview = useCallback(async () => {
    const sequence = ++overviewSequence.current;
    const { company_sheet_id, view } = currentListParams.current;
    try {
      const [summaryResponse, optionsResponse, settingsResponse, sheetResponse] = await Promise.all([
        api.mexicoTrackingSummary(company_sheet_id),
        api.mexicoTrackingFilterOptions(company_sheet_id, view),
        api.mexicoTrackingSettings(),
        api.mexicoCompanySheets(),
      ]);
      if (sequence !== overviewSequence.current || currentListParams.current.company_sheet_id !== company_sheet_id || currentListParams.current.view !== view) return;
      setSheets(sheetResponse.sheets);
      if (company_sheet_id !== undefined && !sheetResponse.sheets.some((entry) => entry.id === company_sheet_id)) setSheetId(undefined);
      setSummary(summaryResponse.summary);
      setOptions(optionsResponse.options);
      setSettings(settingsResponse.settings);
      return sheetResponse.sheets;
    } catch (reason) {
      if (sequence === overviewSequence.current) setError((reason as Error).message);
    }
  }, []);

  const loadApproverStats = useCallback(async () => {
    const sequence = ++statsSequence.current;
    const { company_sheet_id } = currentListParams.current;
    setApproverStatsLoading(true);
    setApproverStatsError("");
    try {
      const response = await api.mexicoTrackingApproverStats(company_sheet_id);
      if (sequence === statsSequence.current && company_sheet_id === currentListParams.current.company_sheet_id) setApproverStats(response.items);
    } catch (reason) {
      if (sequence === statsSequence.current) setApproverStatsError((reason as Error).message);
    } finally {
      if (sequence === statsSequence.current) setApproverStatsLoading(false);
    }
  }, []);

  const refreshAll = useCallback(async () => {
    const [, refreshedSheets] = await Promise.all([loadList(), loadOverview(), loadApproverStats()]);
    return refreshedSheets;
  }, [loadApproverStats, loadList, loadOverview]);

  const selectDetail = useCallback((id: number | null) => {
    detailSelection.current = id;
    detailRequestSequence.current += 1;
    setSelectedId(id);
    setDetail(null);
    setDetailLoading(id !== null);
  }, []);

  const reloadDetail = useCallback(async (id: number, closeOnError = false) => {
    if (detailSelection.current !== id) return;
    const sequence = ++detailRequestSequence.current;
    const stillCurrent = () => detailSelection.current === id && sequence === detailRequestSequence.current;
    setDetailLoading(true);
    try {
      const response = await api.mexicoTrackingDetail(id);
      if (stillCurrent()) setDetail(response.item);
    } catch (reason) {
      if (!stillCurrent()) return;
      setMessage((reason as Error).message);
      if (closeOnError) selectDetail(null);
    } finally {
      if (stillCurrent()) setDetailLoading(false);
    }
  }, [selectDetail, setMessage]);

  const reloadSelectedDetail = useCallback(async () => {
    const id = detailSelection.current;
    if (id !== null) await reloadDetail(id);
  }, [reloadDetail]);

  useEffect(() => {
    loadList();
  }, [loadList, listParams]);

  useEffect(() => {
    loadOverview();
  }, [loadOverview, sheetId, view]);

  useEffect(() => {
    loadApproverStats();
  }, [loadApproverStats, sheetId]);

  const startSync = useCallback(async (manual: boolean) => {
    if (preview) return;
    try {
      const response = await api.startMexicoTrackingSync(manual ? 0 : 300, manual ? "manual" : "automatic");
      setSyncRun(response.run);
      if (response.run.status === "completed") await refreshAll();
      if (manual) {
        setMessage(response.reused
          ? t("正在复用已有的墨西哥审批同步任务", "Se está reutilizando la sincronización en curso")
          : t("已开始同步墨西哥审批", "La sincronización de México ha comenzado"));
      }
    } catch (reason) {
      if (manual) setMessage((reason as Error).message);
    }
  }, [preview, refreshAll, setMessage, t]);

  useEffect(() => {
    if (autoSyncStarted.current) return;
    autoSyncStarted.current = true;
    startSync(false);
  }, [startSync]);

  useEffect(() => {
    if (!syncRun || terminalSyncStates.has(syncRun.status)) return;
    const timer = window.setInterval(async () => {
      if (syncPollInFlight.current) return;
      syncPollInFlight.current = true;
      try {
        const response = await api.mexicoTrackingSyncRun(syncRun.id);
        setSyncRun(response.run);
        const stateCommit = response.run.state_committed_at || null;
        if (stateCommit && stateCommit !== lastRefreshedStateCommit.current) {
          lastRefreshedStateCommit.current = stateCommit;
          await refreshAll();
          await reloadSelectedDetail();
          setMessage(t(
            "审批状态已更新，附件正在后台处理",
            "El estado ya está actualizado; los archivos continúan en segundo plano",
          ));
        }
        if (response.run.status === "completed") {
          await refreshAll();
          setMessage(t("墨西哥审批同步完成", "Sincronización de México completada"));
        } else if (response.run.status === "failed") {
          setMessage(response.run.error_message || t("墨西哥审批同步失败", "Falló la sincronización de México"));
        }
      } catch (reason) {
        setMessage((reason as Error).message);
      } finally {
        syncPollInFlight.current = false;
      }
    }, 1500);
    return () => {
      window.clearInterval(timer);
      syncPollInFlight.current = false;
    };
  }, [syncRun?.id, syncRun?.status, refreshAll, reloadSelectedDetail, setMessage, t]);

  async function openDetail(id: number) {
    selectDetail(id);
    await reloadDetail(id, true);
  }

  function changeView(next: MexicoTrackingView) {
    if (next !== view) {
      setLoading(true);
      setError("");
    }
    setView(next);
    if (next === "review") setSheetId(undefined);
    setCheckedIds([]);
    setPage(1);
    selectDetail(null);
  }

  function selectSheet(id?: number) {
    setSheetId(id);
    setPage(1);
    setCheckedIds([]);
    setFilters(emptyFilters);
    setAppliedFilters(emptyFilters);
    selectDetail(null);
    if (view === "review") setView("pending");
  }

  function rowCheckbox(item: MexicoTrackingItem) {
    if (!canManage || view === "review") return null;
    return <input type="checkbox" className="mx-row-check" aria-label={t(`选择 ${item.approval_no}`, `Seleccionar ${item.approval_no}`)}
      checked={checkedIds.includes(item.id)} onClick={(event) => event.stopPropagation()} onDoubleClick={(event) => event.stopPropagation()}
      onChange={(event) => {
        const checked = event.currentTarget.checked;
        setCheckedIds((ids) => checked ? [...ids, item.id] : ids.filter((id) => id !== item.id));
      }} />;
  }

  function rowCompanyLabel(item: MexicoTrackingItem) {
    return view === "review" ? mexicoCompanyLabel(item) : mexicoSheetLabel(item.company_sheet_id, item.company_sheet_name, language);
  }

  function selectView(next: MexicoTrackingView) {
    setFilters(emptyFilters);
    setAppliedFilters(emptyFilters);
    changeView(next);
  }

  function applyFilters() {
    setAppliedFilters({ ...filters });
    setPage(1);
  }

  function resetFilters() {
    setFilters(emptyFilters);
    setAppliedFilters(emptyFilters);
    setPage(1);
  }

  function applyWarningFilter(warning: "yellow" | "red") {
    const nextFilters: Filters = {
      ...emptyFilters,
      approver: appliedFilters.approver,
      warning,
    };
    setFilters(nextFilters);
    setAppliedFilters(nextFilters);
    setMode("list");
    changeView("pending");
  }

  function applyApproverStat(approverName: string) {
    const nextFilters: Filters = { ...appliedFilters, approver: approverName };
    setFilters(nextFilters);
    setAppliedFilters(nextFilters);
    setMode("list");
    changeView("pending");
  }

  async function copyReminder(item: MexicoTrackingItem) {
    const text = formatReminder(item, language);
    if (!text) return;
    try {
      await copyTextWithFallback(text);
      setMessage(t("双语提醒已复制", "Recordatorio bilingüe copiado"));
    } catch (reason) {
      setMessage((reason as Error).message);
    }
  }

  const activeFilterCount = Object.values(appliedFilters).filter(Boolean).length;
  const syncActive = Boolean(syncRun && !terminalSyncStates.has(syncRun.status));
  const attachmentSyncActive = Boolean(
    syncRun && ["querying_attachments", "syncing_attachments"].includes(syncRun.phase),
  );
  const syncTotal = (attachmentSyncActive ? syncRun?.attachment_total_count : syncRun?.total_count) ?? 0;
  const syncProcessed = (attachmentSyncActive ? syncRun?.attachment_processed_count : syncRun?.processed_count) ?? 0;
  const syncPercent = syncTotal > 0 ? Math.min(100, Math.round((syncProcessed / syncTotal) * 100)) : 0;

  return (
    <section className="mexico-tracking-page" data-page="mexico-tracking">
      <div className="mexico-tracking-hero">
        <div>
          <div className="mexico-eyebrow"><MapPin size={16} /> México</div>
          <h2>{t("墨西哥审批跟进", "Seguimiento de aprobaciones de México")}</h2>
        </div>
        <div className="mexico-hero-actions">
          {canAdmin && <button className="icon-text" type="button" onClick={() => setSettingsOpen(true)}><Settings2 size={16} />{t("预警设置", "Configurar alertas")}</button>}
          <button className="primary icon-text" type="button" disabled={preview || syncActive} onClick={() => startSync(true)}>
            {syncActive ? <LoaderCircle className="spin" size={16} /> : <RefreshCcw size={16} />}
            {syncActive ? mexicoSyncPhaseLabel(syncRun?.phase, language) : t("同步钉钉审批", "Sincronizar DingTalk")}
          </button>
        </div>
      </div>

      {syncRun && (syncActive || syncRun.status === "failed") && (
        <div className={`mexico-sync-status ${syncRun.status}`} role="status">
          <div className="mexico-sync-status-head">
            <span>
              {syncActive && <LoaderCircle className="spin" size={15} />}
              {attachmentSyncActive
                ? t("附件正在后台处理", "Los archivos se procesan en segundo plano")
                : mexicoSyncPhaseLabel(syncRun.phase, language)}
            </span>
            {syncTotal > 0 && <strong>{syncProcessed}/{syncTotal}</strong>}
          </div>
          {syncActive && syncTotal > 0 && <div className="mexico-sync-progress"><span style={{ width: `${syncPercent}%` }} /></div>}
          {syncRun.error_message && <small>{syncRun.error_message}</small>}
        </div>
      )}

      <div className="mexico-view-tabs" role="tablist" aria-label={t("墨西哥审批视图", "Vistas de aprobaciones de México")}>
        <button
          type="button"
          role="tab"
          aria-selected={mode === "list"}
          className={mode === "list" ? "active" : ""}
          onClick={() => setMode("list")}
        >
          <ListChecks size={17} />
          <span>{t("审批列表", "Lista de aprobaciones")}</span>
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={mode === "approvers"}
          className={mode === "approvers" ? "active" : ""}
          onClick={() => setMode("approvers")}
        >
          <BarChart3 size={17} />
          <span>{t("审批人统计", "Resumen por aprobador")}</span>
        </button>
      </div>

      {(view !== "review" || mode === "approvers") && <MexicoSheetDirectory sheets={sheets} selectedId={sheetId} history={historyView && mode === "list"}
        canManage={canManage} preview={preview} onSelect={selectSheet} onChanged={refreshAll} notify={setMessage} />}
      {mode === "approvers" && (
        <section className="mexico-approver-stats">
          <header>
            <div>
              <h3>{t("当前审批人工作量", "Carga actual por aprobador")}</h3>
              <p>{t(
                "点击审批人即可返回审批列表并筛选其当前待办。多人审批会分别计入，同一单重复任务只计算一次。",
                "Seleccione un aprobador para volver a la lista y filtrar sus tareas actuales.",
              )}</p>
            </div>
            <span>{approverStats.length} {t("位审批人", "aprobadores")}</span>
          </header>
          {approverStatsError && (
            <div className="mexico-error" role="alert">
              {approverStatsError}
              <button type="button" onClick={loadApproverStats}>{t("重试", "Reintentar")}</button>
            </div>
          )}
          {approverStatsLoading ? (
            <div className="mexico-stats-loading"><LoaderCircle className="spin" />{t("正在统计审批人", "Calculando aprobadores")}</div>
          ) : (
            <div className="mexico-approver-stat-grid">
              <button className="mexico-approver-stat-card all" type="button" onClick={() => applyApproverStat("")}>
                <span className="mexico-stat-person"><UserRound size={18} />{t("全部审批人", "Todos los aprobadores")}</span>
                <strong>{summary.pending}</strong>
                <small>{t("当前待审批总数", "pendientes actuales")}</small>
              </button>
              {approverStats.map((stat) => (
                <button
                  key={stat.approver_name}
                  className={`mexico-approver-stat-card ${stat.severe > 0 ? "severe" : stat.overdue > 0 ? "overdue" : "normal"}`}
                  type="button"
                  onClick={() => applyApproverStat(stat.approver_name)}
                >
                  <span className="mexico-stat-person"><UserRound size={18} />{stat.approver_name}</span>
                  <span className="mexico-stat-metrics">
                    <span><small>{t("待审批", "Pendientes")}</small><strong>{stat.pending}</strong></span>
                    <span className="overdue"><small>{t("已超时", "Vencidas")}</small><strong>{stat.overdue}</strong></span>
                    <span className="severe"><small>{t("严重超时", "Urgentes")}</small><strong>{stat.severe}</strong></span>
                  </span>
                </button>
              ))}
              {!approverStats.length && !approverStatsError && (
                <div className="mexico-stats-empty"><CheckCircle2 />{t("当前没有待审批任务", "No hay tareas pendientes")}</div>
              )}
            </div>
          )}
        </section>
      )}

      {mode === "list" && <>
      <div className="mexico-kpi-grid">
        <button className={view === "pending" && !appliedFilters.warning ? "active" : ""} onClick={() => selectView("pending")}>
          <Clock3 /> <span>{t("待审批", "Pendientes")}</span><strong>{summary.pending}</strong>
        </button>
        <button className={view === "pending" && appliedFilters.warning === "yellow" ? "active warning-yellow" : "warning-yellow"} onClick={() => applyWarningFilter("yellow")}>
          <AlertTriangle /> <span>{t("超过关注时限", "Requieren atención")}</span><strong>{summary.yellow}</strong>
        </button>
        <button className={view === "pending" && appliedFilters.warning === "red" ? "active warning-red" : "warning-red"} onClick={() => applyWarningFilter("red")}>
          <AlertTriangle /> <span>{t("严重超时", "Urgentes")}</span><strong>{summary.red}</strong>
        </button>
        <button className={view === "history" ? "active" : ""} onClick={() => selectView("history")}>
          <History /> <span>{t("历史流程", "Historial")}</span><strong>{summary.history}</strong>
        </button>
        {canAdmin && (
          <button className={view === "review" ? "active warning-neutral" : "warning-neutral"} onClick={() => selectView("review")}>
            <MapPin /> <span>{t("地区待核对", "Región por revisar")}</span><strong>{summary.review}</strong>
          </button>
        )}
      </div>

      <div className="mexico-filter-panel">
        <div className="mexico-filter-main">
          <label className="mexico-search-field">
            <Search size={17} />
            <input value={filters.keyword} onChange={(event) => setFilters((current) => ({ ...current, keyword: event.target.value }))} onKeyDown={(event) => event.key === "Enter" && applyFilters()} placeholder={t("搜索单号、申请人、摘要", "Buscar número, solicitante o concepto")} />
          </label>
          <select value={filters.approver} onChange={(event) => setFilters((current) => ({ ...current, approver: event.target.value }))}>
            <option value="">{t("全部当前审批人", "Todos los aprobadores")}</option>
            {options.approvers.map((value) => <option key={value}>{value}</option>)}
          </select>
          <button className="icon-text" type="button" onClick={() => setShowAdvanced((value) => !value)}><SlidersHorizontal size={16} />{t("更多筛选", "Más filtros")}{activeFilterCount > 0 && <b>{activeFilterCount}</b>}</button>
          <button className="primary" type="button" onClick={applyFilters}>{t("查询", "Buscar")}</button>
        </div>
        {showAdvanced && (
          <div className="mexico-filter-extra">
            <select aria-label={t("原单公司", "Empresa de origen")} value={filters.company} onChange={(event) => setFilters((current) => ({ ...current, company: event.target.value }))}>
              <option value="">{t("全部原单公司", "Todas las empresas de origen")}</option>
              {options.companies.map((value) => <option key={value}>{value}</option>)}
            </select>
            <select value={filters.applicant} onChange={(event) => setFilters((current) => ({ ...current, applicant: event.target.value }))}><option value="">{t("全部申请人", "Todos los solicitantes")}</option>{options.applicants.map((value) => <option key={value}>{value}</option>)}</select>
            <select value={filters.node} onChange={(event) => setFilters((current) => ({ ...current, node: event.target.value }))}><option value="">{t("全部流程节点", "Todas las etapas")}</option>{options.nodes.map((value) => <option key={value}>{value}</option>)}</select>
            <select value={filters.sourceType} onChange={(event) => setFilters((current) => ({ ...current, sourceType: event.target.value }))}><option value="">{t("全部来源", "Todos los orígenes")}</option>{options.source_types.map((value) => <option key={value} value={value}>{mexicoSourceLabel(value, language)}</option>)}</select>
            <select value={filters.warning} onChange={(event) => setFilters((current) => ({ ...current, warning: event.target.value as Filters["warning"] }))}><option value="">{t("全部预警", "Todas las alertas")}</option><option value="normal">{t("正常", "Normal")}</option><option value="yellow">{t("需要关注", "Atención")}</option><option value="red">{t("严重超时", "Urgente")}</option></select>
            <label>{t("申请日期从", "Desde")}<input type="date" value={filters.requestDateFrom} onChange={(event) => setFilters((current) => ({ ...current, requestDateFrom: event.target.value }))} /></label>
            <label>{t("至", "Hasta")}<input type="date" value={filters.requestDateTo} onChange={(event) => setFilters((current) => ({ ...current, requestDateTo: event.target.value }))} /></label>
            <button type="button" onClick={resetFilters}>{t("清空筛选", "Limpiar filtros")}</button>
          </div>
        )}
      </div>

      {visibleList && view !== "review" && <MexicoAmountSummary totals={visibleList.amountTotals} unverified={visibleList.unverified} />}
      <div className="mexico-list-heading">
        <div><strong>{view === "pending" ? t("当前待审批", "Pendientes actuales") : view === "history" ? t("历史流程", "Historial") : t("地区待核对", "Región por revisar")}</strong><span>{total} {t("条", "registros")}</span></div>
        {settings && <small>{t("预警阈值", "Umbrales")}: {settings.yellow_days}/{settings.red_days} {t("天", "días")}</small>}
      </div>

      {canManage && view !== "review" && items.length > 0 && <div className="mx-batch-move">
        <label><input type="checkbox" aria-label={t("选择本页全部审批", "Seleccionar todas las aprobaciones de esta página")} checked={checkedRows.length === items.length}
          onChange={(event) => setCheckedIds(event.target.checked ? items.map((row) => row.id) : [])} />{t("全选本页", "Seleccionar página")}</label>
        {checkedRows.length > 0 && <span>{t(`已选 ${checkedRows.length} 笔`, `${checkedRows.length} seleccionadas`)}</span>}
        <button type="button" disabled={!checkedRows.length} onClick={() => setMoveRows(checkedRows)}>{t("移动所选审批", "Mover selección")}</button>
      </div>}
      {error && <div className="mexico-error" role="alert">{error}<button onClick={refreshAll}>{t("重试", "Reintentar")}</button></div>}
      <div className={`mexico-table-wrap ${loading ? "loading" : ""}`}>
        {loading && <div className="mexico-loading"><LoaderCircle className="spin" />{t("加载中", "Cargando")}</div>}
        {!loading && !error && !items.length && <div className="mexico-empty"><CheckCircle2 /><strong>{t("当前没有符合条件的审批", "No hay solicitudes que coincidan")}</strong><span>{t("可以调整筛选条件，或同步最新钉钉流程。", "Ajuste los filtros o sincronice DingTalk.")}</span></div>}
        {items.length > 0 && (
          <>
            <table className="mexico-tracking-table">
              <thead><tr><th>{historyView ? t("流程状态", "Estado del flujo") : t("预警", "Alerta")}</th><th>{t("审批单", "Solicitud")}</th><th>{t("申请信息", "Solicitante y empresa")}</th><th>{t("摘要", "Concepto")}</th><th>{historyView ? t("操作", "Acciones") : t("当前待办", "Tarea actual")}</th>{!historyView && <th>{t("停留 / 操作", "Tiempo / Acciones")}</th>}</tr></thead>
              <tbody>{items.map((item) => (
                <tr key={item.id} className={`mexico-row${historyView ? "" : ` warning-${item.warning_level}`}`} onDoubleClick={() => openDetail(item.id)}>
                  <td>{rowCheckbox(item)}{historyView
                    ? workflowStatusLabel(item, language)
                    : <span className={`mexico-warning-chip ${item.warning_level}`}>{warningLabel(item.warning_level, language)}</span>}</td>
                  <td><button className="link-button" onClick={() => openDetail(item.id)}>{item.approval_no}</button><small>{mexicoSourceLabel(item.source_type, language)} · {item.request_date || "—"}</small></td>
                  <td className="mexico-request-cell">
                    <strong title={item.applicant_name || "—"}>{item.applicant_name || "—"}</strong>
                    <span className="mexico-company-clamp" title={rowCompanyLabel(item)}>{rowCompanyLabel(item)}</span>
                    {item.applicant_department && <small title={item.applicant_department}>{item.applicant_department}</small>}
                  </td>
                  <td className="mexico-summary-cell"><span className="mexico-summary-clamp" title={item.summary || "—"}>{item.summary || "—"}</span><small>{formatOriginalMoney(item.amount, item.currency, language)}</small></td>
                  {!historyView && <td className="mexico-current-task-cell"><CurrentNodes item={item} /><CurrentApprovers item={item} /><small>{workflowStatusLabel(item, language)}</small></td>}
                  <td className="mexico-duration-actions">
                    {!historyView && <div className="mexico-node-age"><strong>{item.age_days} {t("天", "días")}</strong><small>{compactDateTime(item.current_node_entered_at, language)}</small></div>}
                    <div className="mexico-row-actions"><button onClick={() => openDetail(item.id)}>{t("查看", "Ver")}</button><MexicoOriginalLink workflowUrl={item.workflow_url} desktopUrl={item.workflow_desktop_url} label={t("原单", "Original")} />{!historyView && item.reminder && <button title={t("复制双语提醒", "Copiar recordatorio bilingüe")} onClick={() => copyReminder(item)}><ClipboardCopy size={15} /></button>}</div>
                  </td>
                </tr>
              ))}</tbody>
            </table>
            <div className="mexico-card-list">{items.map((item) => (
              <article key={item.id} className={`mexico-tracking-card${historyView ? "" : ` warning-${item.warning_level}`}`} onClick={() => openDetail(item.id)}>
                <header>{rowCheckbox(item)}{historyView
                  ? <strong>{workflowStatusLabel(item, language)}</strong>
                  : <><span className={`mexico-warning-chip ${item.warning_level}`}>{warningLabel(item.warning_level, language)}</span><strong>{item.age_days} {t("天", "días")}</strong></>}</header>
                <h3>{item.summary || item.approval_no}</h3>
                <p>{rowCompanyLabel(item)}</p>
                <dl>
                  <div><dt>{t("申请人", "Solicitante")}</dt><dd>{item.applicant_name || "—"}</dd></div>
                  {!historyView && <>
                    <div><dt>{t("当前节点", "Etapa")}</dt><dd><CurrentNodes item={item} /></dd></div>
                    <div><dt>{t("当前审批人", "Aprobador")}</dt><dd><CurrentApprovers item={item} /></dd></div>
                  </>}
                  <div><dt>{t("金额", "Importe")}</dt><dd>{formatOriginalMoney(item.amount, item.currency, language)}</dd></div>
                </dl>
                <footer><span>{item.approval_no}</span><div>{!historyView && item.reminder && <button onClick={(event) => { event.stopPropagation(); copyReminder(item); }}><ClipboardCopy size={15} />{t("提醒", "Recordar")}</button>}<MexicoOriginalLink workflowUrl={item.workflow_url} desktopUrl={item.workflow_desktop_url} label={t("原单", "Original")} /><button>{t("查看", "Ver")}</button></div></footer>
              </article>
            ))}</div>
          </>
        )}
      </div>

      {pages > 1 && <div className="mexico-pagination"><button disabled={page <= 1} onClick={() => setPage((value) => value - 1)}><ChevronLeft /></button><span>{page} / {pages}</span><button disabled={page >= pages} onClick={() => setPage((value) => value + 1)}><ChevronRight /></button></div>}
      </>}

      {selectedId !== null && (
        <MexicoDetailDrawer
          key={selectedId}
          item={detail?.id === selectedId ? detail : null}
          loading={detailLoading}
          canAdmin={canAdmin}
          preview={preview}
          onMove={canManage && detail?.resolved_region === "mexico" ? () => setMoveRows([detail]) : undefined}
          language={language}
          onClose={() => selectDetail(null)}
          onCopy={() => detail && copyReminder(detail)}
          onReload={reloadSelectedDetail}
          onResolved={async (resolved) => {
            setDetail((current) => current?.id === resolved.id ? { ...current, ...resolved } : current);
            await refreshAll();
          }}
          setMessage={setMessage}
        />
      )}

      {moveRows && canManage && <MexicoMoveDialog rows={moveRows} sheets={sheets} preview={preview} onClose={() => setMoveRows(null)}
        onRefresh={async () => { await Promise.all([refreshAll(), reloadSelectedDetail()]); }}
        onMoved={async (moved, name) => {
          setMoveRows(null);
          setCheckedIds([]);
          setMessage(t(`已将 ${moved} 笔审批移至 ${name}`, `Se trasladaron ${moved} aprobaciones a ${name}.`));
          await Promise.all([refreshAll(), reloadSelectedDetail()]);
        }} />}
      {settingsOpen && settings && (
        <MexicoSettingsDialog settings={settings} preview={preview} onClose={() => setSettingsOpen(false)} onSaved={(saved) => { setSettings(saved); setSettingsOpen(false); refreshAll(); setMessage(t("预警设置已保存", "Configuración guardada")); }} />
      )}
    </section>
  );
}

function MexicoOriginalLink({ workflowUrl, desktopUrl, label, className = "mexico-original-link" }: {
  workflowUrl?: string | null;
  desktopUrl?: string | null;
  label: string;
  className?: string;
}) {
  const mobile = typeof navigator !== "undefined" && (
    /Android|iPhone|iPad|iPod|Mobile/i.test(navigator.userAgent)
    || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1)
  );
  const opensClient = !mobile && Boolean(desktopUrl);
  const href = opensClient ? desktopUrl : workflowUrl;
  if (!href) return null;
  return (
    <a className={className} href={href} target={opensClient ? undefined : "_blank"} rel="noopener noreferrer"
      onClick={(event) => event.stopPropagation()} onDoubleClick={(event) => event.stopPropagation()}>
      <ExternalLink size={15} />{label}
    </a>
  );
}

function MexicoDetailDrawer({
  item,
  loading,
  canAdmin,
  preview,
  onMove,
  language,
  onClose,
  onCopy,
  onReload,
  onResolved,
  setMessage,
}: {
  item: MexicoTrackingDetail | null;
  loading: boolean;
  canAdmin: boolean;
  preview: boolean;
  onMove?: () => void;
  language: "zh" | "es";
  onClose: () => void;
  onCopy: () => void;
  onReload: () => Promise<void>;
  onResolved: (item: MexicoTrackingItem) => Promise<void>;
  setMessage: (message: string) => void;
}) {
  const { t } = useLanguage();
  const [resolving, setResolving] = useState(false);
  const [attachmentRun, setAttachmentRun] = useState<MexicoSyncRun | null>(null);
  const [attachmentStarting, setAttachmentStarting] = useState(false);
  const attachmentPollInFlight = useRef(false);
  const running = item && workflowStatus(item) === "RUNNING";

  const attachmentStatusText = item?.attachment_status.complete
    ? t("附件已完成", "Archivos completos")
    : (item?.attachment_status.failed || 0) > 0
      ? t("部分附件失败，可重试", "Algunos archivos fallaron; puede reintentar")
      : (item?.attachment_status.downloading || 0) > 0
        ? t("附件加载中", "Cargando archivos")
        : (item?.attachment_status.queued || 0) > 0
          ? t("附件已排队", "Archivos en cola")
          : t("附件尚未加载", "Archivos aún no cargados");

  async function startAttachments() {
    if (preview || !item) return;
    setAttachmentStarting(true);
    try {
      const response = await api.syncMexicoTrackingAttachments(item.id);
      setAttachmentRun(response.run);
      await onReload();
      setMessage(response.reused
        ? t("已加入现有附件任务", "Se añadió a la tarea de archivos existente")
        : t("本单附件已开始加载", "Se inició la carga de archivos de esta solicitud"));
    } catch (reason) {
      setMessage((reason as Error).message);
    } finally {
      setAttachmentStarting(false);
    }
  }

  useEffect(() => {
    if (!attachmentRun || terminalSyncStates.has(attachmentRun.status)) return;
    const timer = window.setInterval(async () => {
      if (attachmentPollInFlight.current) return;
      attachmentPollInFlight.current = true;
      try {
        const response = await api.mexicoTrackingSyncRun(attachmentRun.id);
        setAttachmentRun(response.run);
        if (terminalSyncStates.has(response.run.status)) {
          await onReload();
          setMessage(response.run.status === "completed"
            ? t("本单附件状态已更新", "El estado de los archivos se actualizó")
            : response.run.error_message || t("附件加载失败", "Falló la carga de archivos"));
        }
      } catch (reason) {
        setMessage((reason as Error).message);
      } finally {
        attachmentPollInFlight.current = false;
      }
    }, 1200);
    return () => {
      window.clearInterval(timer);
      attachmentPollInFlight.current = false;
    };
  }, [attachmentRun?.id, attachmentRun?.status, onReload, setMessage, t]);

  async function resolveRegion(region: "china" | "mexico") {
    if (preview || !item) return;
    setResolving(true);
    try {
      const response = await api.resolveMexicoTrackingRegion(item.id, region, item.version);
      await onResolved(response.item);
      setMessage(t("执行地区已确认", "Región confirmada"));
    } catch (reason) {
      setMessage((reason as Error).message);
    } finally {
      setResolving(false);
    }
  }

  return (
    <div className="mexico-detail-backdrop" role="presentation" onMouseDown={(event) => event.target === event.currentTarget && onClose()}>
      <aside className="mexico-detail-drawer" role="dialog" aria-modal="true" aria-label={t("墨西哥审批详情", "Detalle de aprobación de México")}>
        <header className="mexico-detail-header"><div><small>{t("墨西哥审批跟进", "Seguimiento de México")}</small><h2>{item?.summary || item?.approval_no || t("加载中", "Cargando")}</h2></div><button onClick={onClose} aria-label={t("关闭", "Cerrar")}><X /></button></header>
        {loading && <div className="mexico-detail-loading"><LoaderCircle className="spin" />{t("正在加载审批时间线", "Cargando la línea de tiempo")}</div>}
        {item && (
          <div className="mexico-detail-content">
            <section className="mexico-detail-overview">
              <div><span>{t("钉钉单号", "N.º DingTalk")}</span><strong>{item.approval_no}</strong></div>
              <div><span>{t("状态", "Estado")}</span><strong>{workflowStatusLabel(item, language)}</strong></div>
              {running && <>
                <div><span>{t("当前节点", "Etapa actual")}</span><CurrentNodes item={item} /></div>
                <div><span>{t("当前审批人", "Aprobador actual")}</span><CurrentApprovers item={item} /></div>
                <div><span>{t("停留时长", "Tiempo en etapa")}</span><strong>{item.age_days} {t("天", "días")}</strong></div>
              </>}
              <div><span>{t("金额", "Importe")}</span><strong>{formatOriginalMoney(item.amount, item.currency, language)}</strong></div>
            </section>
            {running && item.reminder && <section className="mexico-reminder-box"><div><strong>{t("双语催办提醒", "Recordatorio bilingüe")}</strong><span>{t("复制后可直接发给流程负责人", "Listo para enviar al responsable")}</span></div><button onClick={onCopy}><ClipboardCopy size={16} />{t("复制双语提醒", "Copiar recordatorio bilingüe")}</button></section>}
            {canAdmin && item.region_review_status === "pending" && <section className="mexico-region-review"><AlertTriangle /><div><strong>{t("执行地区待核对", "Región por revisar")}</strong><p>{item.region_conflict_reason || t("来源信息存在冲突，请人工确认。", "La información de origen es inconsistente.")}</p></div><div><button disabled={preview || resolving} onClick={() => resolveRegion("china")}>{t("归为中国", "Asignar a China")}</button><button className="primary" disabled={preview || resolving} onClick={() => resolveRegion("mexico")}>{t("归为墨西哥", "Asignar a México")}</button></div></section>}
            {item.resolved_region === "mexico" && <section className="mx-detail-sheet"><div><small>{t("所属公司 Sheet", "Hoja de empresa")}</small>
              <strong>{mexicoSheetLabel(item.company_sheet_id, item.company_sheet_name, language)}</strong>
              {item.company_sheet_manual && <small>{t("人工归组", "Asignación manual")}</small>}</div>
              {onMove && <button type="button" onClick={onMove}>{t("移动审批", "Mover aprobación")}</button>}</section>}
            <section className="mexico-detail-meta">
              <h3>{t("申请信息", "Información de solicitud")}</h3>
              <dl><div><dt>{t("原单公司", "Empresa de origen")}</dt><dd>{item.company_name || "—"}</dd></div><div><dt>{t("原始 Sheet", "Hoja de origen")}</dt><dd>{item.source_sheet || "—"}</dd></div><div><dt>{t("申请人", "Solicitante")}</dt><dd>{item.applicant_name || "—"}</dd></div><div><dt>{t("部门", "Departamento")}</dt><dd>{item.applicant_department || "—"}</dd></div><div><dt>{t("来源", "Origen")}</dt><dd>{mexicoSourceLabel(item.source_type, language)}</dd></div><div><dt>{t("申请日期", "Fecha de solicitud")}</dt><dd>{item.request_date || "—"}</dd></div><div><dt>{t("最近同步", "Última sincronización")}</dt><dd>{compactDateTime(item.last_synced_at, language)}</dd></div></dl>
              <MexicoOriginalLink workflowUrl={item.workflow_url} desktopUrl={item.workflow_desktop_url} label={t("在钉钉中查看流程", "Ver flujo en DingTalk")} className="mexico-workflow-link" />
            </section>
            <section className="mexico-timeline-section"><h3>{t("审批时间线", "Línea de aprobación")} <span>{item.events.length}</span></h3>{!item.events.length ? <div className="mexico-inline-empty">{t("尚未同步到流程节点", "Todavía no hay etapas sincronizadas")}</div> : <ol className="mexico-timeline">{item.events.map((event) => <li key={event.event_key || event.id} className={running && event.is_current ? "current" : ""}><i /><div className="mexico-timeline-card"><header><div><strong>{event.node_name || event.event_type || t("流程事件", "Evento")}</strong>{running && event.is_current && <span>{t("当前节点", "Actual")}</span>}</div><time>{compactDateTime(event.event_time, language)}</time></header><p className="mexico-event-operator"><UserRound size={14} />{event.operator_name || "—"}{event.result && ` · ${event.result}`}</p>{event.remark && <blockquote>{event.remark}</blockquote>}{((event.images?.length || 0) + (event.attachments?.length || 0)) > 0 && <small><Paperclip size={13} />{t("流程包含附件", "El evento contiene archivos")} {event.images?.length || 0} + {event.attachments?.length || 0}</small>}</div></li>)}</ol>}</section>
            <section className="mexico-attachments-section"><header><h3>{t("流程附件", "Archivos del flujo")} <span>{item.attachments.length}</span></h3><div className="mexico-attachment-actions"><small>{attachmentStatusText}</small><button disabled={preview || attachmentStarting} onClick={startAttachments}>{attachmentStarting ? <LoaderCircle className="spin" size={15} /> : <Paperclip size={15} />}{t("加载此单附件", "Cargar archivos de esta solicitud")}</button></div></header>{!item.attachments.length ? <div className="mexico-inline-empty">{t("暂无已同步附件", "No hay archivos sincronizados")}</div> : <div className="mexico-attachment-list">{item.attachments.map((attachment) => attachment.content_url ? <a key={attachment.id} href={scopedApiUrl(attachment.content_url)} target="_blank" rel="noreferrer"><FileText /><span><strong>{attachment.file_name}</strong><small>{attachment.mime_type || attachment.status}</small></span><ExternalLink /></a> : <div key={attachment.id} className="disabled"><FileText /><span><strong>{attachment.file_name}</strong><small>{attachment.last_error || attachment.status}</small></span></div>)}</div>}</section>
            {item.linked_requests.length > 0 && <section className="mexico-linked-section"><h3>{t("关联请款", "Solicitudes relacionadas")} <span>{item.linked_requests.length}</span></h3>{item.linked_requests.map((request) => <div key={request.id}><span>{request.batch_name}</span><strong>{request.summary || request.dingding_id}</strong><small>{formatOriginalMoney(request.amount, request.currency, language)}</small></div>)}</section>}
          </div>
        )}
      </aside>
    </div>
  );
}

function MexicoSettingsDialog({ settings, preview, onClose, onSaved }: { settings: MexicoTrackingSettings; preview: boolean; onClose: () => void; onSaved: (settings: MexicoTrackingSettings) => void }) {
  const { t } = useLanguage();
  const [form, setForm] = useState(settings);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  async function save() {
    if (preview) return;
    setSaving(true);
    setError("");
    try {
      const response = await api.updateMexicoTrackingSettings(form);
      onSaved(response.settings);
    } catch (reason) {
      setError((reason as Error).message);
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="modal-backdrop" onMouseDown={(event) => event.target === event.currentTarget && !saving && onClose()}>
      <div className="modal-card mexico-settings-dialog" role="dialog" aria-modal="true">
        <header><div><h2>{t("墨西哥审批预警设置", "Alertas de aprobación de México")}</h2><p>{t("根据当前节点停留天数分级提醒。", "Clasifica alertas según los días en la etapa actual.")}</p></div><button disabled={saving} onClick={onClose}><X /></button></header>
        <div className="mexico-settings-form"><label>{t("黄色提醒（天）", "Alerta amarilla (días)")}<input type="number" min={1} value={form.yellow_days} onChange={(event) => setForm((current) => ({ ...current, yellow_days: Number(event.target.value) }))} /></label><label>{t("红色提醒（天）", "Alerta roja (días)")}<input type="number" min={2} value={form.red_days} onChange={(event) => setForm((current) => ({ ...current, red_days: Number(event.target.value) }))} /></label><label>{t("自动同步缓存（秒）", "Caché automático (segundos)")}<input type="number" min={0} value={form.cache_stale_seconds} onChange={(event) => setForm((current) => ({ ...current, cache_stale_seconds: Number(event.target.value) }))} /></label></div>
        {error && <p className="mexico-error">{error}</p>}
        <footer><button disabled={saving} onClick={onClose}>{t("取消", "Cancelar")}</button><button className="primary" disabled={saving || preview || form.yellow_days >= form.red_days} onClick={save}>{saving ? t("保存中", "Guardando") : t("保存", "Guardar")}</button></footer>
      </div>
    </div>
  );
}
