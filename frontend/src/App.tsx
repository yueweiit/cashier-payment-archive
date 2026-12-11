import { ClipboardEvent, DragEvent, FormEvent, Fragment, KeyboardEvent, Suspense, lazy, useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import {
  AlignLeft,
  AlertTriangle,
  ArrowRight,
  Archive,
  ArrowLeftRight,
  ChevronLeft,
  ChevronRight,
  Download,
  Database,
  Eye,
  FileSpreadsheet,
  Filter,
  History,
  Image as ImageIcon,
  LayoutList,
  Languages,
  LogOut,
  MoreHorizontal,
  MessageSquareText,
  Paperclip,
  Plus,
  RefreshCcw,
  Save,
  Search,
  SlidersHorizontal,
  Table2,
  Trash2,
  Upload,
  Undo2,
  Users,
} from "lucide-react";
import {
  api,
  scopedApiUrl,
  AuthMode,
  type AdminUser,
  isApiError,
  AttachmentLink,
  AuditLog,
  Batch,
  BatchOperation,
  CurrencyCode,
  CurrencyConversionPreview,
  DailyPayableCurrencyTotal,
  DailyPayableDetail,
  DailyPayableSnapshot,
  DailyPayableTrend,
  ForeignAmountCorrectionPreview,
  HistoricalCurrencyRestorePreview,
  MexicoCompanySheet,
  type DingtalkAutoImportIssue,
  type DingtalkOriginalApproval,
  type DingtalkPaymentDraft,
  DingtalkWorkflow,
  EmployeeDepartmentImportResult,
  ExternalExpenseImportResult,
  ExternalExpensePreview,
  ExternalExpensePreviewFilter,
  ExternalExpensePreviewRow,
  ExternalExpenseResultFilter,
  ExternalExpenseSourceType,
  ExternalSourceSnapshot,
  PaymentRecord,
  PaymentRecordPayload,
  PaymentRequest,
  PaymentSummary,
  PaymentVoucher,
  RequestGridPreference,
  RolloverCopyMode,
  SheetGroupPermissionState,
  User,
  UserRole,
  WeeklyMergeApplyResult,
  WeeklyMergePreview,
  WeeklyMergeResolution,
  WeeklyMergeRow,
} from "./api";
import { Login } from "./Login";
import { Modal } from "./Modal";
import { DingtalkOriginalLink } from "./DingtalkOriginalLink";
import {
  DingtalkAutoImportPanel, DingtalkReviewControl, DingtalkUnassignedButton,
  matchesDingtalkImportFilter, useDingtalkImportSummary, type DingtalkImportFilter,
} from "./DingTalkAutoImport";
import { currentLanguage, importIssueReasons, LanguageProvider, useLanguage } from "./i18n";
import { buildDirtyGridPayload, sameSheetOrder } from "./gridSave";
import { canDirectlyEditGridField, isErpLockedRequestField, normalizeCellValue, parseClipboardTable } from "./gridClipboard";
import { AppNavigation, type AppTab, type AppWorkspace } from "./AppNavigation";
import { CostCenterPage } from "./CostCenterPage";
import { defaultDailyPayablesExportRange, shanghaiIsoDate, validateDailyPayablesExportRange } from "./dailyPayablesExport";
import { matchesPaymentStatusFilter, paymentStatusCounts, recentPaymentKind, requestCanAddPayment, requestIsCompleted, requestIsPaymentRefused, requestOutstandingAmount, requestPaymentStatus, requestReadyToPayAmount, withReviewedPaymentFields } from "./paymentStatus";
import { batchWorkbenchSheetOrder, canRenameWorkbenchSheet, moveToWorkbenchSheet, normalizeWorkbenchSheet, requestWorkbenchSheet, shouldResetWorkbenchSheets, withoutWorkbenchSheet, workbenchGridColumnOrder, workbenchGridColumnVisible, workbenchSheetTarget } from "./workbenchSheets";
import { assignExternalExpenseGroup, externalExpenseImportPlan, externalExpenseRowKey, toggleExternalExpenseKeys } from "./externalExpenseGroups";
import { requestEditorSheetChoices, selectRequestEditorSheet } from "./requestEditorSheets";
import { weeklyImportSheetTarget } from "./weeklyImportSheets";
import { changeLegacySheetPermission, changeSheetGroupPermission, sheetGroupPermissionState, sheetPermissionPatch, type SheetGroupChanges } from "./sheetPermissionGroups";
import {
  WorkspaceAccessFields, validateWorkspaceAccess, workspaceAccessDraft, workspaceAccessPayload, type WorkspaceAccessDraft,
  type WorkspaceAccessInvalidField,
} from "./WorkspaceAccessFields";

type Tab = AppTab;
type RequestEditorTab = "request" | "approval" | "payments" | "workflow" | "attachments";
type PendingEditorNavigation =
  | { kind: "close" }
  | { kind: "switch"; request: Partial<PaymentRequest>; initialTab: RequestEditorTab };

const MexicoTrackingPage = lazy(() => import("./MexicoTrackingPage").then((module) => ({ default: module.MexicoTrackingPage })));

const emptyRequest: Partial<PaymentRequest> = {
  payment_account: "私户",
  invoice_status: "无票",
  currency: "CNY",
};

const financeApprovalOptions = ["未付款", "部分付款", "已付款"];
const financeStatusFilters = [...financeApprovalOptions, "付款待核对", "拒绝付款", "已完成"];
const generalManagerApprovalOptions = ["同意付款", "延缓批付", "存在争议"];
const generalManagerApprovalFilterOptions = [...generalManagerApprovalOptions, "无需审批"];
const GENERAL_MANAGER_EMPTY_FILTER = "__empty_general_manager_approval__";
const selectOptionsByField: Partial<Record<keyof PaymentRequest, string[]>> = {
  currency: ["CNY", "USD", "MXN"],
  finance_review: financeApprovalOptions,
  general_manager_approval: generalManagerApprovalOptions,
};
const strictSelectFields = new Set<keyof PaymentRequest>(["currency", "finance_review", "general_manager_approval"]);

const roleLabels: Record<UserRole, string> = {
  business: "业务人员",
  finance: "财务",
  general_manager: "总经理",
  admin: "管理员",
};

const financeControlledFields = new Set<keyof PaymentRequest>([
  "currency",
  "paid_amount",
  "finance_review",
  "finance_manager_approval",
  "actual_payment_date",
  "overdue_status",
  "payer",
]);
const generalManagerControlledFields = new Set<keyof PaymentRequest>([
  "general_manager_approval",
  "general_manager_approval_date",
  "general_manager_opinion",
]);
const calculatedRequestFields = new Set<keyof PaymentRequest>([
  "dingtalk_auto_import_day",
  "dingtalk_review_pending",
  "dingtalk_reviewed_at",
  "dingtalk_payment_review_reason",
  "dingtalk_payment_review_key",
  "last_payment_registered_at",
  "recent_payment_review_pending",
  "business_unit",
  "paid_amount",
  "pending_amount",
  "finance_review",
  "actual_payment_date",
  "payer",
  "payment_status",
]);
const moneyFields = new Set<keyof PaymentRequest>(["amount", "paid_amount", "pending_amount"]);

function isPrivilegedRole(role: UserRole) {
  return role === "admin" || role === "general_manager";
}

function canEditRequestField(role: UserRole, field: keyof PaymentRequest) {
  if (calculatedRequestFields.has(field)) return false;
  if (isPrivilegedRole(role)) return true;
  if (role === "finance") return !generalManagerControlledFields.has(field);
  return !financeControlledFields.has(field) && !generalManagerControlledFields.has(field);
}

const fieldLabels: Record<string, string> = {
  dingding_id: "钉钉申请单号",
  applicant: "申请人",
  payment_account: "付款账户",
  expected_payment_account: "预计支付账户",
  expense_type: "费用性质",
  summary: "摘要",
  style_name: "款式",
  amount: "应付金额",
  paid_amount: "已支付金额",
  pending_amount: "待付款金额（自动计算）",
  project: "项目归属",
  bu: "BU归属",
  payee_account: "收款账户/账号",
  payee_name: "收款人",
  bank_name: "开户行",
  invoice_status: "开票情况",
  needed_payment_date: "需求付款日期",
  owner_confirmation: "负责人确认",
  finance_review: "财务审批",
  finance_manager_approval: "财务主管审批",
  general_manager_approval: "总经理审批",
  general_manager_approval_date: "总经理审批时间",
  general_manager_opinion: "总经理意见",
  actual_payment_date: "财务付款时间",
  remark: "备注",
  overdue_status: "逾期情况",
  payer: "付款人",
  source_sheet: "所属 Sheet",
  currency: "货币类型",
  base_amount_cny: "折合人民币金额",
  fx_rate_cny_per_unit: "人民币兑本币汇率",
  fx_rate_date: "汇率日期",
  fx_rate_actual_date: "实际汇率日期",
};

type GridRow = Partial<PaymentRequest> & {
  __localId: string;
  __isNew?: boolean;
  __deleted?: boolean;
};

type GridHeaderLanguage = "zh" | "es";
type MobileViewOverride = "cards" | "table" | null;

type GridColumn = {
  key: keyof PaymentRequest;
  labelZh: string;
  labelEs: string;
  width: number;
  type?: "number" | "date";
};

const gridColumns: GridColumn[] = [
  { key: "dingding_id", labelZh: "钉钉申请单号", labelEs: "Número de solicitud en DingTalk", width: 220 },
  { key: "business_unit", labelZh: "业务单元", labelEs: "Unidad de negocio del solicitante", width: 190 },
  { key: "source_sheet", labelZh: "应付款公司", labelEs: "Empresa a pagar", width: 220 },
  { key: "applicant", labelZh: "申请人", labelEs: "Solicitante", width: 210 },
  { key: "payment_account", labelZh: "账户性质", labelEs: "Tipo de cuenta", width: 150 },
  { key: "expected_payment_account", labelZh: "预计支付账户", labelEs: "Cuenta de pago prevista", width: 220 },
  { key: "expense_type", labelZh: "支出性质", labelEs: "Naturaleza del gasto", width: 190 },
  { key: "style_name", labelZh: "支出类别", labelEs: "Categoría del gasto", width: 190 },
  { key: "summary", labelZh: "摘要", labelEs: "Resumen / Concepto", width: 360 },
  { key: "amount", labelZh: "应付金额", labelEs: "Monto a pagar", width: 140, type: "number" },
  { key: "paid_amount", labelZh: "已支付金额", labelEs: "Monto pagado", width: 140, type: "number" },
  { key: "pending_amount", labelZh: "待付款金额", labelEs: "Monto pendiente de pago", width: 180, type: "number" },
  { key: "currency", labelZh: "货币类型", labelEs: "Tipo de moneda", width: 140 },
  { key: "project", labelZh: "项目归属", labelEs: "Proyecto al que pertenece", width: 210 },
  { key: "bu", labelZh: "BU 归属", labelEs: "Unidad de negocio", width: 180 },
  { key: "payee_name", labelZh: "收款人", labelEs: "Nombre del beneficiario", width: 200 },
  { key: "payee_account", labelZh: "收款账号", labelEs: "Cuenta del beneficiario", width: 220 },
  { key: "bank_name", labelZh: "收款行", labelEs: "Banco / Sucursal del beneficiario", width: 240 },
  { key: "invoice_status", labelZh: "是否开具发票", labelEs: "¿Factura emitida?", width: 180 },
  { key: "needed_payment_date", labelZh: "需求付款日期", labelEs: "Fecha de pago requerida", width: 190, type: "date" },
  { key: "owner_confirmation", labelZh: "负责人确认", labelEs: "Confirmación del responsable", width: 190 },
  { key: "finance_review", labelZh: "财务审批", labelEs: "Revisión financiera", width: 170 },
  { key: "finance_manager_approval", labelZh: "财务主管审批", labelEs: "Aprobación del responsable financiero", width: 220 },
  { key: "general_manager_approval", labelZh: "总经理审批", labelEs: "Aprobación de dirección general", width: 210 },
  { key: "general_manager_approval_date", labelZh: "总经理审批时间", labelEs: "Fecha de aprobación de dirección", width: 220, type: "date" },
  { key: "general_manager_opinion", labelZh: "总经理意见", labelEs: "Opinión de dirección general", width: 260 },
  { key: "actual_payment_date", labelZh: "财务付款时间", labelEs: "Fecha real de pago", width: 190, type: "date" },
  { key: "payer", labelZh: "付款人", labelEs: "Pagador", width: 170 },
  { key: "remark", labelZh: "备注", labelEs: "Observaciones", width: 240 },
  { key: "overdue_status", labelZh: "逾期情况", labelEs: "Estado de vencimiento", width: 180 },
];

const defaultVisibleGridColumnKeys = new Set<keyof PaymentRequest>([
  "dingding_id",
  "business_unit",
  "payment_account",
  "expected_payment_account",
  "summary",
  "amount",
  "paid_amount",
  "pending_amount",
  "currency",
  "project",
  "payee_name",
  "needed_payment_date",
  "remark",
  "overdue_status",
]);

function defaultGridPreference(): RequestGridPreference {
  return {
    version: 1,
    order: gridColumns.map((column) => String(column.key)),
    hidden: gridColumns.filter((column) => !defaultVisibleGridColumnKeys.has(column.key)).map((column) => String(column.key)),
  };
}

const ALL_SHEET = "__all__";
type SheetTab = {
  key: string;
  label: string;
  count: number;
  deletedCount?: number;
  pendingDelete?: boolean;
};
const wrappableColumnKeys = new Set<keyof PaymentRequest>([
  "payment_account",
  "expected_payment_account",
  "expense_type",
  "style_name",
  "summary",
  "project",
  "payee_account",
  "payee_name",
  "bank_name",
  "invoice_status",
  "remark",
  "overdue_status",
  "source_sheet",
]);

function useSmallScreen() {
  const [isSmallScreen, setIsSmallScreen] = useState(() => window.matchMedia("(max-width: 980px)").matches);

  useEffect(() => {
    const media = window.matchMedia("(max-width: 980px)");
    const update = () => setIsSmallScreen(media.matches);
    update();
    media.addEventListener("change", update);
    return () => media.removeEventListener("change", update);
  }, []);

  return isSmallScreen;
}

export function App() {
  return <LanguageProvider><AppContent /></LanguageProvider>;
}

function AppContent() {
  const [user, setUser] = useState<User | null>(null);
  const [authMode, setAuthMode] = useState<AuthMode>("local");
  const [loading, setLoading] = useState(true);
  const [message, setMessage] = useState("");
  const [previewError, setPreviewError] = useState("");
  const previewRequested = new URLSearchParams(window.location.search).has("preview_user_id");

  useEffect(() => {
    async function initialize() {
      try {
        const config = await api.authConfig();
        setAuthMode(config.mode);
        try {
          const result = await api.me();
          setUser(result.user);
        } catch (error) {
          if (previewRequested) {
            setPreviewError((error as Error).message);
          } else if (isApiError(error) && error.status === 401) {
            setUser(null);
          } else {
            setMessage((error as Error).message);
          }
        }
      } catch (error) {
        if (previewRequested) setPreviewError((error as Error).message);
        else setMessage((error as Error).message);
      } finally {
        setLoading(false);
      }
    }
    initialize();
  }, [previewRequested]);

  const loggedIn = Boolean(user);
  useEffect(() => {
    if (!loggedIn) return;
    let cancelled = false;
    const refreshAccess = () => {
      api.me().then((result) => { if (!cancelled) setUser(result.user); }).catch((error: unknown) => {
        if (cancelled || !isApiError(error)) return;
        if (previewRequested && [401, 403, 404].includes(error.status)) setPreviewError(error.message);
        else if (error.status === 401) setUser(null);
      });
    };
    window.addEventListener("focus", refreshAccess);
    return () => { cancelled = true; window.removeEventListener("focus", refreshAccess); };
  }, [loggedIn, previewRequested]);

  const loginParams = new URLSearchParams(window.location.search);
  const ssoError = loginParams.get("sso_error");
  const logoutReason = loginParams.get("logged_out");
  const loggedOut = logoutReason === "1" || logoutReason === "binding_changed" ? logoutReason : null;

  function completeLocalLogin(nextUser: User) {
    const url = new URL(window.location.href);
    url.searchParams.delete("sso_error");
    url.searchParams.delete("logged_out");
    window.history.replaceState(null, "", `${url.pathname}${url.search}${url.hash}`);
    setUser(nextUser);
  }

  useEffect(() => {
    if (!previewRequested && !loading && !user && authMode === "eims" && !ssoError && !loggedOut && !message) {
      window.location.replace("/api/auth/eims/start");
    }
  }, [previewRequested, loading, user, authMode, ssoError, loggedOut, message]);

  const { t } = useLanguage();
  if (loading) return <div className="center-screen">{t("加载中", "Cargando")}</div>;
  if (previewError) return (
    <div className="center-screen">
      <section className="login-panel">
        <strong>{t("无法预览员工工作台", "No se pudo abrir la vista del empleado")}</strong>
        <p>{previewError}</p>
        <a href="?panel=users">{t("返回用户管理", "Volver a usuarios")}</a>
      </section>
    </div>
  );
  if (!user && authMode === "eims" && !ssoError && !loggedOut && !message) {
    return <div className="center-screen">{t("正在前往 EIMS 登录", "Redirigiendo a EIMS")}</div>;
  }
  if (!user || ssoError) return <Login onLogin={completeLocalLogin} authMode={authMode} ssoError={ssoError} loggedOut={loggedOut} configError={message} />;

  return <Shell key={user.id} user={user} authMode={authMode} message={message} setMessage={setMessage} onLogout={() => setUser(null)} />;
}

function GlobalFeedback({
  message,
  accountNotice,
  setMessage,
  setAccountNotice,
}: {
  message: string;
  accountNotice: string;
  setMessage: (message: string) => void;
  setAccountNotice: (message: string) => void;
}) {
  const { t } = useLanguage();

  useEffect(() => {
    if (!message) return;
    const timer = window.setTimeout(() => setMessage(""), 5000);
    return () => window.clearTimeout(timer);
  }, [message, setMessage]);

  useEffect(() => {
    if (!accountNotice) return;
    const timer = window.setTimeout(() => setAccountNotice(""), 5000);
    return () => window.clearTimeout(timer);
  }, [accountNotice, setAccountNotice]);

  if (!message && !accountNotice) return null;

  const renderToast = (text: string, onDismiss: () => void, key: string) => {
    const separatorIndex = text.indexOf("：");
    const title = separatorIndex >= 0 ? text.slice(0, separatorIndex) : text;
    const detail = separatorIndex >= 0 ? text.slice(separatorIndex + 1).trim() : "";
    return (
      <div className="global-feedback-toast" role="status" key={key}>
        <div className="global-feedback-copy">
          <strong>{title}</strong>
          {detail && <span>{detail}</span>}
        </div>
        <button
          className="global-feedback-close"
          type="button"
          aria-label={t("关闭提示", "Cerrar aviso")}
          title={t("关闭", "Cerrar")}
          onClick={onDismiss}
        >
          ×
        </button>
      </div>
    );
  };

  return (
    <div className="global-feedback-viewport" aria-live="polite" aria-atomic="true">
      {message && renderToast(message, () => setMessage(""), "message")}
      {accountNotice && renderToast(accountNotice, () => setAccountNotice(""), "account")}
    </div>
  );
}

function Shell({
  user,
  authMode,
  message,
  setMessage,
  onLogout,
}: {
  user: User;
  authMode: AuthMode;
  message: string;
  setMessage: (message: string) => void;
  onLogout: () => void;
}) {
  const { language, t, toggleLanguage } = useLanguage();
  const canChina = user.role === "admin" || user.china_access;
  const canMexico = user.role === "admin" || user.mexico_access_scope !== "none";
  const preview = Boolean(user.permission_preview);
  const [requestedWorkspace, setWorkspace] = useState<AppWorkspace>(() =>
    new URLSearchParams(window.location.search).get("workspace") === "mexico" ? "mexico" : "china",
  );
  const workspace: AppWorkspace = requestedWorkspace === "mexico" ? (canMexico ? "mexico" : "china") : (canChina ? "china" : "mexico");
  const workspaceTab: Tab = workspace === "china" ? "workspace" : "mexico-tracking";
  const canAdmin = !preview && (user.role === "admin" || (workspace === "china" && user.role === "general_manager"));
  const [requestedTab, setTab] = useState<Tab>(() =>
    new URLSearchParams(window.location.search).get("panel") === "users" ? "admin" : workspaceTab,
  );
  const tab = requestedTab === "admin" ? (canAdmin ? "admin" : workspaceTab)
    : workspace === "mexico" || requestedTab === "mexico-tracking" ? workspaceTab : requestedTab;
  const chinaPermissions = JSON.stringify([user.role, user.sheet_permissions, user.china_sheet_group_permissions]);
  const [batchResult, setBatchResult] = useState<{ permissions: string; batches: Batch[] } | null>(null);
  const batches = batchResult?.permissions === chinaPermissions ? batchResult.batches : [];
  const [selectedBatchId, setSelectedBatchId] = useState<number | null>(null);
  const [workspaceRefreshToken, setWorkspaceRefreshToken] = useState(0);
  const [passwordDialogOpen, setPasswordDialogOpen] = useState(false);
  const [accountNotice, setAccountNotice] = useState("");
  const [workspaceDirty, setWorkspaceDirty] = useState(false);
  const batchLoad = useRef(0);
  const chinaData = workspace === "china" && (tab === "workspace" || tab === "archive");
  const mexicoPermissions = JSON.stringify([user.mexico_access_scope, user.mexico_identity_name, user.mexico_sheet_ids, user.mexico_sheet_manage]);

  const selectedBatch = batches.find((batch) => batch.id === selectedBatchId) || batches[0] || null;

  async function loadBatches() {
    const sequence = ++batchLoad.current;
    const res = await api.batches();
    if (sequence !== batchLoad.current) return;
    setBatchResult({ permissions: chinaPermissions, batches: res.batches });
    setSelectedBatchId((current) => res.batches.some((batch) => batch.id === current) ? current : res.batches[0]?.id ?? null);
  }

  useEffect(() => {
    if (!chinaData) { setBatchResult(null); return; }
    let active = true;
    loadBatches().catch((error: Error) => { if (active) setMessage(error.message); });
    return () => { active = false; batchLoad.current += 1; };
  }, [chinaData, chinaPermissions, setMessage]);

  function allowNavigation() {
    return !workspaceDirty || window.confirm(t(
      "当前请款有未保存的更改。继续离开工作台？",
      "Hay cambios sin guardar. ¿Salir del panel de trabajo?",
    ));
  }

  function selectWorkspace(next: AppWorkspace) {
    if (next === workspace || !allowNavigation()) return;
    if ((next === "china" && !canChina) || (next === "mexico" && !canMexico)) return;
    setWorkspaceDirty(false);
    setWorkspace(next);
    setTab(next === "china" ? "workspace" : "mexico-tracking");
    const url = new URL(window.location.href);
    url.searchParams.set("workspace", next);
    url.searchParams.delete("panel");
    history.replaceState(null, "", url);
  }

  function selectTab(next: Tab) {
    if (next === tab || !allowNavigation()) return;
    setWorkspaceDirty(false);
    setTab(next);
    const url = new URL(window.location.href);
    if (next === "admin") url.searchParams.set("panel", "users");
    else url.searchParams.delete("panel");
    url.searchParams.set("workspace", workspace);
    history.replaceState(null, "", url);
  }

  async function logout() {
    try {
      const result = await api.logout();
      if (result.redirect_url) {
        window.location.assign(result.redirect_url);
        return;
      }
      onLogout();
      if (result.eims_logout_unavailable) {
        window.location.assign("/?sso_error=provider_unavailable");
      }
    } catch (error) {
      setMessage((error as Error).message);
    }
  }

  return (
    <div className="app-shell">
      <header className="app-header" data-language={language}>
        <div className="app-brand">
          <FileSpreadsheet />
          <strong>{t("出纳请款明细", "Detalle de solicitudes de pago de tesorería")}</strong>
          {canChina && canMexico && (
            <label className="app-workspace-switch">
              <ArrowLeftRight size={15} aria-hidden="true" />
              <select aria-label={t("切换工作台", "Cambiar de espacio de trabajo")} value={workspace}
                onChange={(event) => selectWorkspace(event.target.value as AppWorkspace)}>
                <option value="china">{t("中国工作台", "Tesorería de China")}</option>
                <option value="mexico">{t("墨西哥工作台", "Aprobaciones de México")}</option>
              </select>
            </label>
          )}
        </div>
        <AppNavigation
          tab={tab}
          canAdmin={canAdmin}
          workspace={workspace}
          onSelect={selectTab}
        />
        <div className="app-userbar">
          <button className="icon-text language-button" type="button" onClick={toggleLanguage} title={language === "zh" ? "Cambiar a español" : "切换为中文"}>
            <Languages size={15} />{language === "zh" ? "Español" : "中文"}
          </button>
          {authMode === "eims" || preview ? (
            <div className="app-user" aria-label={`${user.display_name}，${roleLabels[user.role]}`}>
              <span>{user.display_name}</span>
              <small>{roleLabels[user.role]}</small>
            </div>
          ) : (
            <button className="app-user account-button" type="button" title="修改密码" aria-label={`${user.display_name}，${roleLabels[user.role]}，修改密码`} onClick={() => setPasswordDialogOpen(true)}>
              <span>{user.display_name}</span>
              <small>{roleLabels[user.role]}</small>
            </button>
          )}
          {!preview && <button className="icon-text" onClick={logout}>
            <LogOut size={15} />
            退出
          </button>}
        </div>
      </header>
      <GlobalFeedback
        message={message}
        accountNotice={accountNotice}
        setMessage={setMessage}
        setAccountNotice={setAccountNotice}
      />
      <main className="main-pane">
        {preview && (
          <div className="permission-preview-bar">
            <span>{t("只读权限预览", "Vista de solo lectura")} · <strong>{user.display_name}</strong></span>
            <a href={`?panel=users&workspace=${workspace}`}>{t("返回用户管理", "Volver a usuarios")}</a>
          </div>
        )}
        {tab !== "mexico-tracking" && (
          <header className="topbar">
            <h1>{tabTitle(tab, language)}</h1>
          </header>
        )}
        {tab === "workspace" && (
          <Workspace
            key={chinaPermissions}
            user={user}
            batches={batches}
            selectedBatch={selectedBatch}
            setSelectedBatchId={setSelectedBatchId}
            reloadBatches={loadBatches}
            refreshToken={workspaceRefreshToken}
            onImported={() => setWorkspaceRefreshToken((value) => value + 1)}
            setMessage={setMessage}
            onDirtyChange={setWorkspaceDirty}
          />
        )}
        {tab === "cost-centers" && <CostCenterPage />}
        {tab === "daily-payables" && <DailyPayablesView key={chinaPermissions} setMessage={setMessage} />}
        {tab === "mexico-tracking" && canMexico && (
          <Suspense fallback={<p role="status">{t("正在加载墨西哥审批", "Cargando aprobaciones de México")}</p>}>
            <MexicoTrackingPage key={mexicoPermissions} user={user} setMessage={setMessage} />
          </Suspense>
        )}
        {tab === "archive" && (
          <ArchiveView
            key={chinaPermissions}
            user={user}
            batches={batches}
            selectedBatch={selectedBatch}
            setSelectedBatchId={setSelectedBatchId}
            onOpenBatch={(batchId) => {
              setSelectedBatchId(batchId);
              setTab("workspace");
            }}
            reloadBatches={loadBatches}
            setMessage={setMessage}
          />
        )}
        {tab === "admin" && canAdmin && <AdminView user={user} workspace={workspace} authMode={authMode} setMessage={setMessage} />}
      </main>
      {passwordDialogOpen && authMode !== "eims" && (
        <ChangePasswordDialog
          onClose={() => setPasswordDialogOpen(false)}
          onSuccess={(signedOutSessions) => {
            setPasswordDialogOpen(false);
            setAccountNotice(`密码已修改，其他设备的登录会话已退出${signedOutSessions ? `（${signedOutSessions} 个）` : ""}`);
          }}
        />
      )}
    </div>
  );
}

function ChangePasswordDialog({ onClose, onSuccess }: { onClose: () => void; onSuccess: (signedOutSessions: number) => void }) {
  const [currentPassword, setCurrentPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [error, setError] = useState("");
  const [submitting, setSubmitting] = useState(false);

  function close() {
    if (!submitting) onClose();
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    setError("");
    if (!currentPassword || !newPassword || !confirmPassword) {
      setError("当前密码、新密码和确认密码不能为空");
      return;
    }
    if (newPassword.length < 6) {
      setError("新密码至少需要 6 位");
      return;
    }
    if (newPassword !== confirmPassword) {
      setError("两次输入的新密码不一致");
      return;
    }
    if (newPassword === currentPassword) {
      setError("新密码不能与当前密码相同");
      return;
    }

    setSubmitting(true);
    try {
      const result = await api.changePassword({
        current_password: currentPassword,
        new_password: newPassword,
        confirm_password: confirmPassword,
      });
      setCurrentPassword("");
      setNewPassword("");
      setConfirmPassword("");
      onSuccess(result.signed_out_sessions);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <Modal title="修改密码" onClose={close} className="change-password-modal">
      <form className="change-password-form" onSubmit={submit}>
        <p className="form-hint">修改成功后，当前设备保持登录，其他设备将自动退出。</p>
        <label>
          当前密码
          <input type="password" autoComplete="current-password" autoFocus value={currentPassword} onChange={(event) => setCurrentPassword(event.target.value)} disabled={submitting} />
        </label>
        <label>
          新密码
          <input type="password" autoComplete="new-password" value={newPassword} onChange={(event) => setNewPassword(event.target.value)} disabled={submitting} />
          <small>至少 6 位，且不能与当前密码相同。</small>
        </label>
        <label>
          确认新密码
          <input type="password" autoComplete="new-password" value={confirmPassword} onChange={(event) => setConfirmPassword(event.target.value)} disabled={submitting} />
        </label>
        {error && <p className="error-text" role="alert">{error}</p>}
        <div className="change-password-actions">
          <button className="ghost-button" type="button" onClick={close} disabled={submitting}>取消</button>
          <button className="primary-button" type="submit" disabled={submitting}>
            <Save size={16} />
            {submitting ? "修改中" : "确认修改"}
          </button>
        </div>
      </form>
    </Modal>
  );
}

function tabTitle(tab: Tab, language: GridHeaderLanguage = "zh") {
  return language === "es"
    ? { workspace: "Panel de la semana actual", "cost-centers": "Centros de costos", "daily-payables": "Pagos diarios pendientes", "mexico-tracking": "Seguimiento de aprobaciones de México", archive: "Archivo histórico", admin: "Gestión de usuarios" }[tab]
    : { workspace: "当前周工作台", "cost-centers": "成本中心", "daily-payables": "每日应付", "mexico-tracking": "墨西哥审批跟进", archive: "历史归档", admin: "用户管理" }[tab];
}

type DailyTrendCurrency = "CNY_EQ" | CurrencyCode;

function shiftIsoDate(value: string, days: number) {
  const dateValue = new Date(`${value}T12:00:00`);
  dateValue.setDate(dateValue.getDate() + days);
  return localIsoDate(dateValue);
}

function dailyCurrencyTotal(snapshot: DailyPayableSnapshot | undefined, currency: CurrencyCode): DailyPayableCurrencyTotal {
  return snapshot?.currency_totals.find((item) => item.currency === currency) || {
    currency,
    due_today: 0,
    paid_today: 0,
    end_pending: 0,
    overdue_pending: 0,
  };
}

function DailyPayablesView({ setMessage }: { setMessage: (message: string) => void }) {
  const { language, t } = useLanguage();
  const [selectedDate, setSelectedDate] = useState(localIsoDate(new Date()));
  const [trendEndDate, setTrendEndDate] = useState(localIsoDate(new Date()));
  const [snapshot, setSnapshot] = useState<DailyPayableSnapshot | null>(null);
  const [details, setDetails] = useState<DailyPayableDetail[]>([]);
  const [trend, setTrend] = useState<DailyPayableTrend | null>(null);
  const [trendCurrency, setTrendCurrency] = useState<DailyTrendCurrency>("CNY_EQ");
  const [detailCurrency, setDetailCurrency] = useState<"" | CurrencyCode>("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [exportOpen, setExportOpen] = useState(false);
  const [exportStart, setExportStart] = useState("");
  const [exportEnd, setExportEnd] = useState("");
  const [exporting, setExporting] = useState(false);
  const [exportError, setExportError] = useState("");

  function selectQueryDate(value: string) {
    setSelectedDate(value);
    setTrendEndDate(value);
  }

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError("");
    api.dailyPayablesDetails(selectedDate, detailCurrency)
      .then(async (response) => {
        const start = shiftIsoDate(trendEndDate, -13) < response.history_start_date
          ? response.history_start_date
          : shiftIsoDate(trendEndDate, -13);
        const trendResponse = await api.dailyPayablesTrend(start, trendEndDate);
        if (cancelled) return;
        setSnapshot(response);
        setDetails(response.items || []);
        setTrend(trendResponse);
      })
      .catch((err) => {
        if (cancelled) return;
        const message = (err as Error).message;
        setSnapshot(null);
        setDetails([]);
        setTrend(null);
        setError(message);
        setMessage(message);
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => { cancelled = true; };
  }, [detailCurrency, selectedDate, setMessage, trendEndDate]);

  const trendValues = useMemo(() => (trend?.points || []).map((point) => {
    if (trendCurrency === "CNY_EQ") return Number(point.totals_cny.end_pending || 0);
    return Number(dailyCurrencyTotal(point as DailyPayableSnapshot, trendCurrency).end_pending || 0);
  }), [trend, trendCurrency]);

  const historyStart = snapshot?.history_start_date || trend?.history_start_date || selectedDate;
  const today = shanghaiIsoDate();
  const currencyCards: CurrencyCode[] = ["CNY", "USD", "MXN"];
  const dateLocale = language === "es" ? "es-MX" : "zh-CN";

  function exportErrorMessage(code: string) {
    switch (code) {
      case "EXPORT_DATE_REQUIRED":
        return t("请选择开始和结束日期", "Seleccione las fechas de inicio y fin");
      case "HISTORY_NOT_AVAILABLE":
        return t(`开始日期不得早于 ${historyStart}`, `La fecha inicial no puede ser anterior a ${historyStart}`);
      case "INVALID_EXPORT_RANGE":
        return t("开始日期不得晚于结束日期", "La fecha inicial no puede ser posterior a la fecha final");
      case "FUTURE_EXPORT_DATE":
        return t("结束日期不得晚于今天", "La fecha final no puede ser posterior a hoy");
      case "EXPORT_RANGE_TOO_LARGE":
        return t("日期区间最多为六个自然月", "El intervalo máximo es de seis meses naturales");
      case "EXPORT_TOO_LARGE":
        return t("明细超过单次导出容量上限，请缩短日期区间", "El detalle supera el límite de una exportación; reduzca el intervalo");
      case "EXPORT_BUSY":
        return t("当前导出任务较多，请稍后重试", "Hay varias exportaciones en curso; inténtelo de nuevo más tarde");
      case "INVALID_EXPORT_DATA":
        return t("历史数据包含无效日期，请联系管理员处理", "Los datos históricos contienen una fecha no válida; contacte al administrador");
      default:
        return t("导出失败，请稍后重试", "No se pudo exportar. Inténtelo de nuevo más tarde");
    }
  }

  function openExportDialog() {
    const range = defaultDailyPayablesExportRange(selectedDate, historyStart, today);
    setExportStart(range.start);
    setExportEnd(range.end);
    setExportError("");
    setExportOpen(true);
  }

  async function exportDailyPayables() {
    const validationError = validateDailyPayablesExportRange(exportStart, exportEnd, historyStart, today);
    if (validationError) {
      setExportError(exportErrorMessage(validationError));
      return;
    }
    setExporting(true);
    setExportError("");
    try {
      const result = await api.dailyPayablesExport(exportStart, exportEnd);
      const url = URL.createObjectURL(result.blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = result.filename;
      document.body.appendChild(link);
      link.click();
      link.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 0);
      setExportOpen(false);
    } catch (err) {
      const code = isApiError(err) ? err.code : undefined;
      setExportError(code ? exportErrorMessage(code) : (err as Error).message || exportErrorMessage(""));
    } finally {
      setExporting(false);
    }
  }

  return (
    <section className="daily-payables-page">
      <div className="daily-payables-toolbar">
        <div>
          <strong>{t("查看日期", "Fecha de consulta")}</strong>
          <span>{t("按当天结束时的状态计算，不受以后付款影响", "Calculado al cierre del día, sin alterarse por pagos posteriores")}</span>
        </div>
        <div className="daily-payables-toolbar-actions">
          <label>
            <span>{t("选择日期", "Seleccionar fecha")}</span>
            <input type="date" min={historyStart} max={today} value={selectedDate} onChange={(event) => selectQueryDate(event.target.value)} />
          </label>
          <button className="ghost-button daily-export-button" type="button" onClick={openExportDialog} disabled={!snapshot}>
            <Download size={17} />
            {t("导出数据", "Exportar datos")}
          </button>
        </div>
      </div>

      <div className="daily-history-note">
        <History size={16} />
        {t("历史数据自", "Datos históricos registrados desde")} <strong>{historyStart}</strong> {t("开始记录", "en adelante")}
      </div>

      {error && <div className="daily-payables-error" role="alert">{error}</div>}

      <div className="daily-payables-overview">
        {currencyCards.map((currency) => {
          const total = dailyCurrencyTotal(snapshot || undefined, currency);
          const active = detailCurrency === currency;
          return (
            <button
              className={`daily-currency-card currency-${currency.toLowerCase()}${active ? " active" : ""}`}
              key={currency}
              type="button"
              onClick={() => setDetailCurrency(active ? "" : currency)}
            >
              <span>{currencyLabel(currency)}</span>
              <div><small>{t("当天新增到期", "Nuevo vencimiento hoy")}</small><strong>{formatMoney(total.due_today, currency)}</strong></div>
              <div><small>{t("当日支付", "Pagado hoy")}</small><strong>{formatMoney(total.paid_today, currency)}</strong></div>
              <div className="daily-card-pending"><small>{t("日终待付", "Pendiente al cierre")}</small><strong>{formatMoney(total.end_pending, currency)}</strong></div>
              <small>{t("其中逾期", "Vencido")} {formatMoney(total.overdue_pending, currency)}</small>
            </button>
          );
        })}
      </div>

      <div className="daily-cny-summary">
        <div><span>{t("当天新增到期（折合人民币）", "Nuevo vencimiento hoy (equivalente CNY)")}</span><strong>{formatMoney(snapshot?.totals_cny.due_today || 0)}</strong></div>
        <div><span>{t("当日支付（折合人民币）", "Pagado hoy (equivalente CNY)")}</span><strong>{formatMoney(snapshot?.totals_cny.paid_today || 0)}</strong></div>
        <div><span>{t("日终待付（折合人民币）", "Pendiente al cierre (equivalente CNY)")}</span><strong>{formatMoney(snapshot?.totals_cny.end_pending || 0)}</strong></div>
        <div><span>{t("逾期待付（折合人民币）", "Vencido pendiente (equivalente CNY)")}</span><strong>{formatMoney(snapshot?.totals_cny.overdue_pending || 0)}</strong></div>
      </div>

      <div className="daily-payables-panel">
        <div className="daily-panel-head">
          <div>
            <h2>{t("近 14 日待付变化", "Evolución pendiente de los últimos 14 días")}</h2>
            <span>{t("点击趋势节点可查看当天明细", "Seleccione un punto para consultar el detalle del día")}</span>
          </div>
          <div className="daily-trend-switch" role="group" aria-label={t("趋势币种", "Moneda del gráfico")}>
            {(["CNY_EQ", "CNY", "USD", "MXN"] as DailyTrendCurrency[]).map((currency) => (
              <button className={trendCurrency === currency ? "active" : ""} key={currency} type="button" onClick={() => setTrendCurrency(currency)}>
                {currency === "CNY_EQ" ? t("折合人民币", "Equivalente CNY") : currency}
              </button>
            ))}
          </div>
        </div>
        <DailyPayablesTrendChart
          points={trend?.points || []}
          values={trendValues}
          currency={trendCurrency}
          selectedDate={selectedDate}
          onSelectDate={setSelectedDate}
        />
      </div>

      <div className="daily-payables-panel daily-details-panel">
        <div className="daily-panel-head">
          <div>
            <h2>{t("当天应付明细", "Detalle de pagos del día")}</h2>
            <span>{new Date(`${selectedDate}T12:00:00`).toLocaleDateString(dateLocale)} · {t("截至日终", "al cierre del día")}</span>
          </div>
          <div className="daily-counts">
            <span>{t("当日到期", "Vence hoy")} <strong>{snapshot?.counts.due_today || 0}</strong></span>
            <span>{t("日终未付", "Pendiente al cierre")} <strong>{snapshot?.counts.end_pending || 0}</strong></span>
            <span>{t("其中逾期", "Vencido")} <strong>{snapshot?.counts.overdue_pending || 0}</strong></span>
          </div>
        </div>
        <div className="daily-detail-filter">
          <button className={detailCurrency === "" ? "active" : ""} type="button" onClick={() => setDetailCurrency("")}>{t("全部币种", "Todas las monedas")}</button>
          {currencyCards.map((currency) => <button className={detailCurrency === currency ? "active" : ""} type="button" key={currency} onClick={() => setDetailCurrency(currency)}>{currency}</button>)}
        </div>
        {loading ? (
          <div className="daily-empty">{t("加载中", "Cargando")}</div>
        ) : details.length ? (
          <>
            <div className="daily-detail-table-wrap">
              <table className="daily-detail-table">
                <thead><tr>
                  <th>{t("状态", "Estado")}</th>
                  <th>{t("应付款公司", "Empresa a pagar")}</th>
                  <th>{t("申请人", "Solicitante")}</th>
                  <th>{t("摘要", "Resumen / Concepto")}</th>
                  <th>{t("需求付款日期", "Fecha requerida")}</th>
                  <th>{t("应付金额", "Monto a pagar")}</th>
                  <th>{t("当日支付", "Pagado hoy")}</th>
                  <th>{t("日终待付", "Pendiente al cierre")}</th>
                </tr></thead>
                <tbody>{details.map((item) => <DailyPayableDetailRow item={item} key={item.logical_request_id} />)}</tbody>
              </table>
            </div>
            <div className="daily-detail-cards">{details.map((item) => <DailyPayableDetailCard item={item} key={item.logical_request_id} />)}</div>
          </>
        ) : (
          <div className="daily-empty">{t("当天没有应付或逾期待付记录", "No hay pagos con vencimiento ni pendientes vencidos para este día")}</div>
        )}
      </div>

      {exportOpen && (
        <Modal
          title={t("导出每日应付", "Exportar pagos diarios")}
          className="daily-export-modal"
          onClose={() => { if (!exporting) setExportOpen(false); }}
        >
          <div className="daily-export-form">
            <label>
              <span>{t("开始日期", "Fecha inicial")}</span>
              <input
                type="date"
                min={historyStart}
                max={today}
                value={exportStart}
                onChange={(event) => { setExportStart(event.target.value); setExportError(""); }}
                disabled={exporting}
              />
            </label>
            <label>
              <span>{t("结束日期", "Fecha final")}</span>
              <input
                type="date"
                min={historyStart}
                max={today}
                value={exportEnd}
                onChange={(event) => { setExportEnd(event.target.value); setExportError(""); }}
                disabled={exporting}
              />
            </label>
            <p className="daily-export-hint">{t("默认最近 30 天，最多选择六个自然月", "De forma predeterminada se seleccionan los últimos 30 días; el máximo es de seis meses naturales")}</p>
            {exportError && <div className="daily-export-error" role="alert">{exportError}</div>}
            <div className="daily-export-actions">
              <button className="ghost-button" type="button" onClick={() => setExportOpen(false)} disabled={exporting}>{t("取消", "Cancelar")}</button>
              <button className="primary-button" type="button" onClick={exportDailyPayables} disabled={exporting}>
                <Download size={17} />
                {exporting ? t("生成中", "Generando") : t("导出 Excel", "Exportar Excel")}
              </button>
            </div>
          </div>
        </Modal>
      )}
    </section>
  );
}

function DailyPayablesTrendChart({
  points,
  values,
  currency,
  selectedDate,
  onSelectDate,
}: {
  points: DailyPayableTrend["points"];
  values: number[];
  currency: DailyTrendCurrency;
  selectedDate: string;
  onSelectDate: (value: string) => void;
}) {
  const { t } = useLanguage();
  if (!points.length) return <div className="daily-chart-empty">{t("暂无趋势数据", "No hay datos de tendencia")}</div>;
  const width = 900;
  const height = 210;
  const paddingX = 46;
  const paddingTop = 18;
  const paddingBottom = 40;
  const maxValue = Math.max(...values, 1);
  const x = (index: number) => points.length === 1 ? width / 2 : paddingX + index * ((width - paddingX * 2) / (points.length - 1));
  const y = (value: number) => paddingTop + (1 - value / maxValue) * (height - paddingTop - paddingBottom);
  const polyline = values.map((value, index) => `${x(index)},${y(value)}`).join(" ");
  const displayCurrency = currency === "CNY_EQ" ? "CNY" : currency;
  return (
    <div className="daily-chart-scroll">
      <svg className="daily-trend-chart" viewBox={`0 0 ${width} ${height}`} role="img" aria-label={t("日终待付趋势", "Tendencia pendiente al cierre")}>
        {[0, 0.5, 1].map((ratio) => {
          const lineY = y(maxValue * ratio);
          return <line x1={paddingX} x2={width - paddingX} y1={lineY} y2={lineY} className="daily-chart-grid" key={ratio} />;
        })}
        <polyline points={polyline} className="daily-chart-line" />
        {points.map((point, index) => {
          const active = point.date === selectedDate;
          const showLabel = points.length <= 7 || index === 0 || index === points.length - 1 || index % 2 === 0;
          return <g className="daily-chart-point" key={point.date} onClick={() => onSelectDate(point.date)}>
            <circle cx={x(index)} cy={y(values[index])} r={active ? 7 : 5} className={active ? "active" : ""} />
            <title>{point.date} · {formatMoney(values[index], displayCurrency)}</title>
            {showLabel && <text x={x(index)} y={height - 14} textAnchor="middle">{point.date.slice(5)}</text>}
          </g>;
        })}
      </svg>
    </div>
  );
}

function DailyPayableStatus({ item }: { item: DailyPayableDetail }) {
  const { t } = useLanguage();
  if (item.is_overdue) return <span className="daily-status overdue">{t("逾期待付", "Vencido")}</span>;
  if (item.pending_amount > 0) return <span className="daily-status due">{t("当日待付", "Pendiente hoy")}</span>;
  return <span className="daily-status paid">{t("当日已结清", "Liquidado hoy")}</span>;
}

function DailyPayableDetailRow({ item }: { item: DailyPayableDetail }) {
  return <tr>
    <td><DailyPayableStatus item={item} /></td>
    <td>{item.workbench_sheet || item.source_sheet || "—"}</td>
    <td>{item.applicant || "—"}</td>
    <td className="daily-summary-cell" title={item.summary || ""}>{item.summary || "—"}</td>
    <td>{item.needed_payment_date}</td>
    <td className="amount">{formatMoney(item.amount, item.currency)}</td>
    <td className="amount">{formatMoney(item.paid_today, item.currency)}</td>
    <td className="amount daily-pending-amount">{formatMoney(item.pending_amount, item.currency)}</td>
  </tr>;
}

function DailyPayableDetailCard({ item }: { item: DailyPayableDetail }) {
  const { t } = useLanguage();
  return <article className="daily-detail-card">
    <header><DailyPayableStatus item={item} /><strong>{item.workbench_sheet || item.source_sheet || "—"}</strong></header>
    <p>{item.summary || "—"}</p>
    <div className="daily-detail-meta"><span>{t("申请人", "Solicitante")}：{item.applicant || "—"}</span><span>{t("需求付款日期", "Fecha requerida")}：{item.needed_payment_date}</span></div>
    <div className="daily-detail-amounts">
      <div><small>{t("应付", "A pagar")}</small><strong>{formatMoney(item.amount, item.currency)}</strong></div>
      <div><small>{t("当日支付", "Pagado hoy")}</small><strong>{formatMoney(item.paid_today, item.currency)}</strong></div>
      <div><small>{t("日终待付", "Pendiente al cierre")}</small><strong>{formatMoney(item.pending_amount, item.currency)}</strong></div>
    </div>
  </article>;
}

function TopbarImportActions({
  selectedBatch,
  toolsCollapsed,
  autoImport,
  hasUnsavedChanges,
  reloadBatches,
  onImported,
  setMessage,
}: {
  selectedBatch: Batch | null;
  toolsCollapsed: boolean;
  autoImport: {
    data: ReturnType<typeof useDingtalkImportSummary>;
    filter: DingtalkImportFilter;
    onFilter: (filter: DingtalkImportFilter) => void;
    pendingCount: number;
  };
  hasUnsavedChanges: boolean;
  reloadBatches: () => Promise<void>;
  onImported: () => void;
  setMessage: (message: string) => void;
}) {
  const [weeklyFile, setWeeklyFile] = useState<File | null>(null);
  const [weeklyTargetSheet, setWeeklyTargetSheet] = useState("");
  const [dingtalkFile, setDingtalkFile] = useState<File | null>(null);
  const [employeeFile, setEmployeeFile] = useState<File | null>(null);
  const [mapping, setMapping] = useState<Record<string, string> | null>(null);
  const [headers, setHeaders] = useState<string[]>([]);
  const [mappingOpen, setMappingOpen] = useState(false);
  const [mappingGroupOptions, setMappingGroupOptions] = useState<string[]>([]);
  const [mappingGroup, setMappingGroup] = useState("");
  const [mappingError, setMappingError] = useState("");
  const [importLookup, setImportLookup] = useState<DingtalkAutoImportIssue | "manual" | null>(null);
  const [mergePreview, setMergePreview] = useState<WeeklyMergePreview | null>(null);
  const [importToolsOpen, setImportToolsOpen] = useState(false);
  const [busyAction, setBusyAction] = useState<"weekly" | "weekly-merge" | "dingtalk" | "employee-departments" | "rollback" | null>(null);
  const [syncOperation, setSyncOperation] = useState<BatchOperation | null>(null);
  const [weeklyInputKey, setWeeklyInputKey] = useState(0);
  const [dingtalkInputKey, setDingtalkInputKey] = useState(0);
  const [employeeInputKey, setEmployeeInputKey] = useState(0);
  const silentSyncBatchRef = useRef<number | null>(null);
  const syncStatusRefreshedRef = useRef<string | null>(null);
  const syncFinishedRef = useRef<string | null>(null);
  const syncRefreshPendingRef = useRef<string | null>(null);
  const hasUnsavedChangesRef = useRef(hasUnsavedChanges);
  const weeklyTargetOptions = batchWorkbenchSheetOrder(selectedBatch);
  const importTargetGroup = weeklyTargetOptions.includes(weeklyTargetSheet) ? weeklyTargetSheet : "";
  const importTargetSheet = weeklyImportSheetTarget(importTargetGroup, selectedBatch);

  useEffect(() => {
    setWeeklyTargetSheet("");
  }, [selectedBatch?.id]);

  useEffect(() => {
    hasUnsavedChangesRef.current = hasUnsavedChanges;
    if (!hasUnsavedChanges && syncRefreshPendingRef.current) {
      const operationId = syncRefreshPendingRef.current;
      syncRefreshPendingRef.current = null;
      syncStatusRefreshedRef.current = operationId;
      void reloadBatches().then(onImported);
    }
  }, [hasUnsavedChanges]);

  async function refreshAfterImport(message: string) {
    await reloadBatches();
    onImported();
    setMessage(message);
  }

  async function uploadWeekly() {
    if (!weeklyFile) return;
    setBusyAction("weekly");
    try {
      await api.uploadWeekly(weeklyFile, selectedBatch?.id, importTargetSheet);
      setWeeklyFile(null);
      setWeeklyInputKey((value) => value + 1);
      await refreshAfterImport("周报 Excel 已导入");
    } catch (err) {
      setMessage((err as Error).message);
    } finally {
      setBusyAction(null);
    }
  }

  async function previewWeeklyMerge() {
    if (!weeklyFile || !selectedBatch || hasUnsavedChanges) return;
    setBusyAction("weekly-merge");
    setMessage("");
    try {
      const preview = await api.previewWeeklyMerge(weeklyFile, selectedBatch.id, importTargetSheet);
      setMergePreview(preview);
    } catch (err) {
      setMessage((err as Error).message);
    } finally {
      setBusyAction(null);
    }
  }

  async function uploadDingTalk(withMapping: boolean) {
    if (!dingtalkFile || busyAction !== null) return;
    if (withMapping && mappingGroup && !mappingGroupOptions.includes(mappingGroup)) {
      setMappingError("请选择现有分组");
      return;
    }
    setBusyAction("dingtalk");
    setMappingError("");
    try {
      const res = await api.uploadDingTalk(dingtalkFile, selectedBatch?.id, withMapping ? mapping || undefined : undefined,
        withMapping && mappingGroup ? mappingGroup : undefined);
      if (res.status === "needs_mapping") {
        setHeaders(res.headers as string[]);
        setMapping(res.suggested_mapping as Record<string, string>);
        setMappingGroupOptions(Array.isArray(res.workbench_sheet_options)
          ? res.workbench_sheet_options.filter((group): group is string => typeof group === "string" && Boolean(group.trim())) : []);
        setMappingGroup("");
        setMappingOpen(true);
        setMessage("请确认钉钉字段映射");
        return;
      }
      setDingtalkFile(null);
      setDingtalkInputKey((value) => value + 1);
      setMapping(null);
      setHeaders([]);
      setMappingGroupOptions([]);
      setMappingGroup("");
      setMappingOpen(false);
      await refreshAfterImport("钉钉导出表已导入");
    } catch (err) {
      if (withMapping) {
        setMappingError((err as Error).message);
        setMappingOpen(true);
      }
      setMessage((err as Error).message);
    } finally {
      setBusyAction(null);
    }
  }

  async function importEmployeeDepartments() {
    if (!employeeFile || !selectedBatch || selectedBatch.status !== "draft" || hasUnsavedChanges) return;
    setBusyAction("employee-departments");
    setMessage("");
    try {
      const result: EmployeeDepartmentImportResult = await api.importEmployeeDepartments(selectedBatch.id, employeeFile);
      setEmployeeFile(null);
      setEmployeeInputKey((value) => value + 1);
      const retained = result.missing_applicant + result.unmatched_applicant + result.ambiguous_applicant;
      await refreshAfterImport(
        `2级部门归组完成：导入 ${result.mapping_rows} 名员工，匹配 ${result.matched_requests} 条、移动 ${result.moved_requests} 条；${retained} 条未匹配请款保留原 Sheet`,
      );
    } catch (err) {
      setMessage((err as Error).message);
    } finally {
      setBusyAction(null);
    }
  }

  async function rollbackLatestImport() {
    if (!selectedBatch || busyAction !== null) return;
    const confirmed = window.confirm("只撤回当前批次最近一次普通导入的数据，原有记录会保留。确认撤回吗？");
    if (!confirmed) return;
    setBusyAction("rollback");
    try {
      const res = await api.rollbackLatestImport(selectedBatch.id);
      await reloadBatches();
      onImported();
      setMessage(
        `已撤回最近导入：删除 ${res.deleted_requests} 条请款、${res.deleted_payments} 笔付款、${res.deleted_attachments + res.deleted_payment_vouchers} 个附件/凭证`,
      );
    } catch (err) {
      setMessage((err as Error).message);
    } finally {
      setBusyAction(null);
    }
  }

  async function syncExternalMetadata(silent = false) {
    if (!selectedBatch || selectedBatch.status !== "draft") return;
    const runningForCurrentBatch = syncOperation?.status === "running" && syncOperation.batch_id === selectedBatch.id;
    if (runningForCurrentBatch) {
      if (!silent) setMessage(syncOperation.progress_message || "正在同步钉钉状态，可以继续使用当前页面");
      return;
    }
    if (hasUnsavedChanges || busyAction !== null) return;
    if (!silent) setMessage("");
    try {
      const result = await api.syncExternalExpenseMetadata(selectedBatch.id, silent ? 300 : 0, true);
      if ("operation" in result) {
        setSyncOperation(result.operation);
        if (!silent) {
          setMessage(result.reused
            ? "钉钉状态正在后台同步，可以继续使用当前页面"
            : "钉钉状态同步已开始，可以继续使用当前页面");
        }
        return;
      }
      if (result.status === "fresh") return;
      await reloadBatches();
      onImported();
      if (!silent) {
        const detail = result.auto_payment_mode === "preview"
          ? `发现 ${result.payment_candidates} 条自动付款候选、${result.review_required} 条待核对`
          : `新增 ${result.auto_payments} 笔自动付款、${result.review_required} 条待核对`;
        const attachmentDetail = `新增 ${result.attachment_synced || 0} 个附件${result.attachment_failed ? `、${result.attachment_failed} 个失败` : ""}`;
        setMessage(`钉钉状态同步完成：${detail}，${attachmentDetail}`);
        window.setTimeout(() => setMessage(""), 3000);
      }
    } catch (err) {
      if (!silent) setMessage((err as Error).message);
    }
  }

  function syncProgressLabel(operation: BatchOperation) {
    if (operation.progress_message) return operation.progress_message;
    return ({
      starting: "正在准备同步",
      metadata: "正在查询审批元数据",
      workflow: "正在查询流程状态和评论",
      status_commit: "正在更新流程状态和评论",
      status_committed: "流程状态已更新，正在检查附件",
      attachment_inventory: "正在查询附件清单",
      attachment_download: `正在同步 ${operation.progress_current}/${operation.progress_total} 个附件`,
      attachment_commit: "正在保存附件",
      completed: "钉钉状态同步完成",
      failed: "钉钉状态同步失败",
    } as Record<string, string>)[operation.stage] || "正在同步钉钉状态";
  }

  useEffect(() => {
    const operationId = syncOperation?.id;
    if (!operationId || syncOperation.status !== "running") return;
    let cancelled = false;
    let timer: number | undefined;

    const poll = async () => {
      try {
        const { operation } = await api.batchOperation(operationId);
        if (cancelled) return;
        setSyncOperation(operation);
        if (operation.partial_result?.status_committed && syncStatusRefreshedRef.current !== operation.id) {
          if (hasUnsavedChangesRef.current) {
            syncRefreshPendingRef.current = operation.id;
            setMessage("钉钉流程状态已更新；您当前的修改不会被覆盖，保存或放弃后列表会自动刷新");
          } else {
            syncStatusRefreshedRef.current = operation.id;
            await reloadBatches();
            onImported();
          }
        }
        if (operation.status === "succeeded") {
          if (syncFinishedRef.current === operation.id) return;
          syncFinishedRef.current = operation.id;
          if (syncStatusRefreshedRef.current !== operation.id && !hasUnsavedChangesRef.current) {
            await reloadBatches();
            onImported();
          } else if (syncStatusRefreshedRef.current !== operation.id) {
            syncRefreshPendingRef.current = operation.id;
          }
          const result = operation.result || {};
          const paymentDetail = result.auto_payment_mode === "preview"
            ? `发现 ${result.payment_candidates || 0} 条自动付款候选、${result.review_required || 0} 条待核对`
            : `新增 ${result.auto_payments || 0} 笔自动付款、${result.review_required || 0} 条待核对`;
          const attachmentDetail = `新增 ${result.attachment_synced || 0} 个附件${result.attachment_failed ? `、${result.attachment_failed} 个失败` : ""}`;
          setMessage(`钉钉状态同步完成：${paymentDetail}，${attachmentDetail}`);
          window.setTimeout(() => {
            setMessage("");
            setSyncOperation((current) => current?.id === operation.id ? null : current);
          }, 5000);
          return;
        }
        if (operation.status === "failed" || operation.status === "interrupted") {
          if (syncFinishedRef.current === operation.id) return;
          syncFinishedRef.current = operation.id;
          setMessage(operation.failure_reason || "钉钉状态同步失败，请重试");
          return;
        }
        timer = window.setTimeout(poll, 900);
      } catch (err) {
        if (!cancelled) timer = window.setTimeout(poll, 1800);
      }
    };
    void poll();
    return () => {
      cancelled = true;
      if (timer) window.clearTimeout(timer);
    };
  }, [syncOperation?.id]);

  useEffect(() => {
    if (
      !selectedBatch
      || selectedBatch.status !== "draft"
      || hasUnsavedChanges
      || busyAction !== null
      || silentSyncBatchRef.current === selectedBatch.id
    ) return;
    silentSyncBatchRef.current = selectedBatch.id;
    void syncExternalMetadata(true);
  }, [selectedBatch?.id, selectedBatch?.status, hasUnsavedChanges]);

  return (
    <>
      <section className={`import-toolbar-panel${importToolsOpen ? " expanded" : ""}${toolsCollapsed ? " mobile-import-tools-collapsed" : ""}`} aria-label="数据导入与同步">
        <div className="import-toolbar-summary">
          <div className="import-toolbar-title">
            <strong>数据导入与同步</strong>
            <small>导入钉钉请款或刷新已有请款的审批状态</small>
          </div>
          <div className="import-toolbar-quick-actions">
            <button
              className="ghost-button compact-import-button"
              type="button"
              onClick={() => setImportLookup("manual")}
              disabled={!selectedBatch || selectedBatch.status !== "draft" || hasUnsavedChanges || busyAction !== null}
              title={hasUnsavedChanges ? "请先保存或放弃未保存修改" : selectedBatch?.status === "archived" ? "只能向草稿批次导入" : "查找并导入钉钉请款"}
            >
              <Database size={15} />
              钉钉流程同步
            </button>
            <button
              className="ghost-button compact-import-button"
              type="button"
              onClick={() => void syncExternalMetadata(false)}
              disabled={!selectedBatch || selectedBatch.status !== "draft" || (hasUnsavedChanges && !(syncOperation?.status === "running" && syncOperation.batch_id === selectedBatch.id)) || busyAction !== null}
              title={hasUnsavedChanges ? "请先保存或放弃未保存修改" : selectedBatch?.status === "archived" ? "只能同步草稿批次" : "刷新审批状态、流程评论和可信付款证据"}
            >
              <RefreshCcw size={15} className={syncOperation?.status === "running" ? "sync-progress-spinner" : undefined} />
              {syncOperation?.status === "running" && syncOperation.batch_id === selectedBatch?.id ? syncProgressLabel(syncOperation) : "钉钉状态同步"}
            </button>
            <button
              className={importToolsOpen ? "ghost-button active-toggle compact-import-button" : "ghost-button compact-import-button"}
              type="button"
              aria-expanded={importToolsOpen}
              onClick={() => setImportToolsOpen((open) => !open)}
            >
              <FileSpreadsheet size={15} />
              {importToolsOpen ? "收起文件导入" : "文件导入与归组"}
            </button>
          </div>
        </div>
        {syncOperation?.status === "running" && syncOperation.batch_id === selectedBatch?.id && (
          <div className="sync-task-progress" role="status" aria-live="polite">
            <div className="sync-task-progress-copy">
              <strong>{syncProgressLabel(syncOperation)}</strong>
              <span>后台任务执行中，您可以继续浏览和编辑；流程状态会先更新，附件随后补齐。</span>
            </div>
            {syncOperation.progress_total > 0 && (
              <div className="sync-task-progress-meter" aria-label={`同步进度 ${syncOperation.progress_current}/${syncOperation.progress_total}`}>
                <span style={{ width: `${Math.min(100, Math.max(0, syncOperation.progress_current / syncOperation.progress_total * 100))}%` }} />
              </div>
            )}
          </div>
        )}
        {importToolsOpen && <div className="topbar-import">
          <div className="topbar-import-group weekly-import-group">
            <label className="compact-file-button">
              <FileSpreadsheet size={15} />
              周报 Excel
              <input
                key={weeklyInputKey}
                type="file"
                accept=".xlsx,.xls"
                onChange={(event) => setWeeklyFile(event.target.files?.[0] || null)}
              />
            </label>
            <span className="compact-file-name" title={weeklyFile?.name || ""}>{weeklyFile?.name || "未选择"}</span>
            <button className="primary-button compact-import-button" type="button" onClick={uploadWeekly} disabled={!weeklyFile || busyAction !== null}>
              <Upload size={15} />
              {busyAction === "weekly" ? "导入中" : "新增导入"}
            </button>
            <button
              className="ghost-button compact-import-button"
              type="button"
              onClick={previewWeeklyMerge}
              disabled={!weeklyFile || !selectedBatch || hasUnsavedChanges || busyAction !== null}
              title={hasUnsavedChanges ? "请先保存或放弃未保存修改" : "合并系统导出后人工维护的 Excel"}
            >
              <RefreshCcw size={15} />
              {busyAction === "weekly-merge" ? "解析中" : "合并更新"}
            </button>
            {selectedBatch && <label className="weekly-target-sheet">
              导入目标 Sheet
              <select value={importTargetGroup} onChange={(event) => setWeeklyTargetSheet(event.target.value)} disabled={busyAction !== null}>
                <option value="">保留 Excel 原 Sheet</option>
                {weeklyTargetOptions.map((sheet) => <option value={sheet} key={sheet}>{sheet}</option>)}
              </select>
            </label>}
          </div>
          <div className="topbar-import-group">
            <label className="compact-file-button">
              <FileSpreadsheet size={15} />
              钉钉导出表
              <input
                key={dingtalkInputKey}
                type="file"
                accept=".xlsx,.xls,.csv"
                disabled={busyAction !== null}
                onChange={(event) => {
                  setDingtalkFile(event.target.files?.[0] || null);
                  setMapping(null);
                  setHeaders([]);
                  setMappingGroupOptions([]);
                  setMappingGroup("");
                  setMappingError("");
                  setMappingOpen(false);
                }}
              />
            </label>
            <span className="compact-file-name" title={dingtalkFile?.name || ""}>{dingtalkFile?.name || "未选择"}</span>
            <button className="primary-button compact-import-button" type="button" onClick={() => uploadDingTalk(false)} disabled={!dingtalkFile || busyAction !== null}>
              <Upload size={15} />
              {busyAction === "dingtalk" ? "处理中" : "识别"}
            </button>
          </div>
          <div className="topbar-import-group employee-department-import-group">
            <label className="compact-file-button">
              <Users size={15} />
              员工部门表
              <input
                key={employeeInputKey}
                type="file"
                accept=".xls,.xlsx"
                onChange={(event) => setEmployeeFile(event.target.files?.[0] || null)}
              />
            </label>
            <span className="compact-file-name" title={employeeFile?.name || ""}>{employeeFile?.name || "未选择"}</span>
            <button
              className="ghost-button compact-import-button"
              type="button"
              onClick={importEmployeeDepartments}
              disabled={!employeeFile || !selectedBatch || selectedBatch.status !== "draft" || hasUnsavedChanges || busyAction !== null}
              title={hasUnsavedChanges ? "请先保存或放弃未保存修改" : selectedBatch?.status === "archived" ? "只能调整草稿批次" : "按员工表的2级部门重新归组当前批次"}
            >
              <Users size={15} />
              {busyAction === "employee-departments" ? "归组中" : "按2级部门归组"}
            </button>
          </div>
          <div className="topbar-import-group rollback-import-group">
            <button className="ghost-button danger-button compact-import-button" type="button" onClick={rollbackLatestImport} disabled={!selectedBatch || busyAction !== null}>
              <Undo2 size={15} />
              {busyAction === "rollback" ? "撤回中" : "撤回最近导入"}
            </button>
          </div>
        </div>}
      </section>
      {mappingOpen && mapping && (
        <Modal title="钉钉字段映射" onClose={() => { if (busyAction === null) setMappingOpen(false); }}>
          {mappingError && <div className="form-error" role="alert">{mappingError}</div>}
          {mappingGroupOptions.length > 0 && <label className="editor-field">
            未识别记录归入
            <select aria-label="未识别记录归入" value={mappingGroup} onChange={(event) => { setMappingGroup(event.target.value); setMappingError(""); }} disabled={busyAction !== null}>
              <option value="">仅自动识别</option>
              {mappingGroupOptions.map((group) => <option key={group} value={group}>{group}</option>)}
            </select>
            <small className="muted-text">可识别记录按原规则归组，仅未识别记录使用此分组。</small>
          </label>}
          <div className="mapping-table compact-mapping-table">
            {Object.keys(fieldLabels).map((field) => (
              <label key={field}>
                {fieldLabels[field]}
                <select value={mapping[field] || ""} onChange={(event) => setMapping({ ...mapping, [field]: event.target.value })} disabled={busyAction !== null}>
                  <option value="">不导入</option>
                  {headers.map((header) => (
                    <option key={header} value={header}>{header}</option>
                  ))}
                </select>
              </label>
            ))}
          </div>
          <div className="drawer-actions">
            <button className="primary-button" type="button" onClick={() => uploadDingTalk(true)} disabled={busyAction !== null}>
              <Upload size={16} />
              {busyAction === "dingtalk" ? "导入中" : "按映射导入"}
            </button>
          </div>
        </Modal>
      )}
      {selectedBatch && <DingtalkAutoImportPanel key={selectedBatch.id} batch={selectedBatch} {...autoImport}
        hasUnsavedChanges={hasUnsavedChanges} onRefresh={async () => {
          await reloadBatches();
          if (!hasUnsavedChangesRef.current) onImported();
        }}
        onLookup={setImportLookup} lookupEnabled={selectedBatch.status === "draft" && !hasUnsavedChanges && busyAction === null} />}
      {importLookup && selectedBatch && (
        <ExternalExpenseImportDialog
          key={`source-preview-${selectedBatch.id}`}
          batch={selectedBatch}
          issue={importLookup === "manual" ? undefined : importLookup}
          onClose={() => setImportLookup(null)}
          onImported={async () => {
            await reloadBatches();
            onImported();
          }}
          setMessage={setMessage}
        />
      )}
      {mergePreview && selectedBatch && (
        <WeeklyMergeDialog
          batch={selectedBatch}
          preview={mergePreview}
          onClose={() => setMergePreview(null)}
          onApplied={async (result) => {
            setMergePreview(null);
            setWeeklyFile(null);
            setWeeklyInputKey((value) => value + 1);
            await reloadBatches();
            onImported();
            setMessage(
              `合并完成：新增 ${result.summary.create} 条、更新 ${result.summary.update} 条、付款变化 ${result.summary.payment} 条`,
            );
          }}
        />
      )}
    </>
  );
}

type WeeklyMergeFilter = "all" | "create" | "update" | "payment" | "unchanged" | "conflict" | "warning";

function mergeActionLabel(action: WeeklyMergeRow["action"]) {
  return {
    create: "新增",
    update: "更新",
    unchanged: "无变化",
    conflict: "冲突",
    skip: "跳过",
  }[action];
}

function mergeDisplayValue(value: unknown) {
  if (value === null || value === undefined || value === "") return "空";
  if (typeof value === "number") return value.toLocaleString("zh-CN", { maximumFractionDigits: 2 });
  return String(value);
}

function WeeklyMergeChangeList({ changes }: { changes: WeeklyMergeRow["changes"] }) {
  const visibleChanges = changes.filter((change) => !(change.display_old !== undefined
    && change.display_new !== undefined && change.display_old === change.display_new));
  if (!visibleChanges.length) return <span className="muted">无字段变化</span>;
  return (
    <div className="merge-change-list">
      {visibleChanges.slice(0, 5).map((change) => {
        const oldValue = mergeDisplayValue(change.display_old ?? change.old);
        const newValue = mergeDisplayValue(change.display_new ?? change.new);
        return <span key={change.field} title={`${oldValue} → ${newValue}`}>{change.label}：{oldValue} → {newValue}</span>;
      })}
      {visibleChanges.length > 5 && <span>另有 {visibleChanges.length - 5} 项</span>}
    </div>
  );
}

function WeeklyMergeDialog({
  batch,
  preview,
  onClose,
  onApplied,
}: {
  batch: Batch;
  preview: WeeklyMergePreview;
  onClose: () => void;
  onApplied: (result: WeeklyMergeApplyResult) => Promise<void>;
}) {
  const [filter, setFilter] = useState<WeeklyMergeFilter>("all");
  const [resolutions, setResolutions] = useState<Record<string, WeeklyMergeResolution>>({});
  const [paymentDates, setPaymentDates] = useState<Record<string, string>>({});
  const [reason, setReason] = useState("");
  const [confirming, setConfirming] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");

  const filteredRows = useMemo(
    () =>
      preview.rows.filter((row) => {
        if (filter === "all") return true;
        if (filter === "payment") return row.payment_change;
        if (filter === "warning") return row.warnings.length > 0;
        if (filter === "unchanged") return row.action === "unchanged" || row.action === "skip";
        return row.action === filter;
      }),
    [filter, preview.rows],
  );
  const conflictRows = preview.rows.filter((row) => row.action === "conflict");
  const hardConflicts = conflictRows.filter((row) => row.candidates.length === 0);
  const unresolvedChoices = conflictRows.filter((row) => row.candidates.length > 0 && !resolutions[row.row_id]);
  const requiredDateKeys = Array.from(new Set(preview.rows.flatMap((row) => row.payment_date_keys)));
  const missingDateKeys = requiredDateKeys.filter((key) => !paymentDates[key]);
  const archivedReasonMissing = batch.status === "archived" && !reason.trim();
  const canContinue =
    hardConflicts.length === 0
    && unresolvedChoices.length === 0
    && missingDateKeys.length === 0
    && !archivedReasonMissing;

  function changeResolution(row: WeeklyMergeRow, value: string) {
    setConfirming(false);
    setResolutions((current) => {
      const next = { ...current };
      if (!value) {
        delete next[row.row_id];
      } else if (value === "create" || value === "skip") {
        next[row.row_id] = { row_id: row.row_id, action: value };
      } else {
        next[row.row_id] = { row_id: row.row_id, action: "update", request_id: Number(value) };
      }
      return next;
    });
  }

  async function applyMerge() {
    if (!canContinue || submitting) return;
    setSubmitting(true);
    setError("");
    try {
      const result = await api.applyWeeklyMerge(preview.job_id, {
        resolutions: Object.values(resolutions),
        payment_dates: paymentDates,
        reason: reason.trim() || undefined,
      });
      await onApplied(result);
    } catch (err) {
      setError((err as Error).message);
      setConfirming(false);
    } finally {
      setSubmitting(false);
    }
  }

  const filters: Array<{ key: WeeklyMergeFilter; label: string; count: number }> = [
    { key: "all", label: "全部", count: preview.rows.length },
    { key: "create", label: "新增", count: preview.summary.create },
    { key: "update", label: "更新", count: preview.summary.update },
    { key: "payment", label: "付款变化", count: preview.summary.payment },
    { key: "unchanged", label: "无变化", count: preview.summary.unchanged },
    { key: "conflict", label: "冲突", count: preview.summary.conflict },
    { key: "warning", label: "警告", count: preview.summary.warning },
  ];

  return (
    <Modal title="Excel 合并更新预览" onClose={() => { if (!submitting) onClose(); }} className="weekly-merge-modal">
      <div className="weekly-merge-intro">
        <span>批次：{batch.name}</span>
        <span>格式：{preview.format_version >= 2 ? "新版精确标识" : "旧版兼容匹配"}</span>
        <span>Excel 未出现的系统记录、附件和付款凭证会保留。</span>
      </div>
      <div className="weekly-merge-filters" role="group" aria-label="合并结果筛选">
        {filters.map((item) => (
          <button
            key={item.key}
            className={`external-preview-filter${filter === item.key ? " active" : ""}${item.key === "conflict" && item.count ? " danger" : ""}`}
            type="button"
            onClick={() => setFilter(item.key)}
          >
            {item.label} {item.count}
          </button>
        ))}
      </div>
      {error && <div className="form-error">{error}</div>}
      <div className="weekly-merge-table-wrap">
        <table className="weekly-merge-table">
          <thead>
            <tr>
              <th>处理</th>
              <th>请款标识 / 钉钉号</th>
              <th>申请人 / 来源 Sheet</th>
              <th>应付 / 已付变化</th>
              <th>字段差异</th>
              <th>校验与处理</th>
            </tr>
          </thead>
          <tbody>
            {filteredRows.map((row) => (
              <tr key={row.row_id} className={row.action === "conflict" ? "merge-conflict-row" : row.warnings.length ? "merge-warning-row" : ""}>
                <td>
                  <span className={`merge-action-badge ${row.action}`}>{mergeActionLabel(row.action)}</span>
                  {row.payment_change && <small>付款变化</small>}
                  {row.attachment_change && <small>新增附件</small>}
                </td>
                <td>
                  <strong>{row.incoming_request_id || row.request_id || "新增"}</strong>
                  <small>{row.dingding_id || "无钉钉号"}</small>
                </td>
                <td>
                  <strong>{row.applicant || "未填写"}</strong>
                  <small>{row.workbench_sheet || row.source_sheet || "未分 Sheet"}</small>
                </td>
                <td>
                  <span>应付 ¥{Number(row.amount || 0).toLocaleString("zh-CN", { minimumFractionDigits: 2 })}</span>
                  <small>
                    已付 ¥{row.old_paid_amount.toLocaleString("zh-CN", { minimumFractionDigits: 2 })}
                    {row.old_paid_amount !== row.new_paid_amount && ` → ¥${row.new_paid_amount.toLocaleString("zh-CN", { minimumFractionDigits: 2 })}`}
                  </small>
                </td>
                <td>
                  <WeeklyMergeChangeList changes={row.changes} />
                </td>
                <td>
                  {row.errors.map((message) => <div className="merge-error-text" key={message}>{message}</div>)}
                  {row.warnings.map((message) => <div className="merge-warning-text" key={message}>{message}</div>)}
                  {row.candidates.length > 0 && row.action === "conflict" && (
                    <select
                      value={resolutions[row.row_id]?.action === "update" ? String(resolutions[row.row_id]?.request_id) : resolutions[row.row_id]?.action || ""}
                      onChange={(event) => changeResolution(row, event.target.value)}
                    >
                      <option value="">请选择处理方式</option>
                      {row.candidates.map((candidate) => (
                        <option value={candidate.id} key={candidate.id}>
                          关联 #{candidate.id} · {candidate.applicant || candidate.dingding_id || "未命名"} · ¥{Number(candidate.amount || 0).toLocaleString()}
                        </option>
                      ))}
                      <option value="create">作为新增</option>
                      <option value="skip">跳过此行</option>
                    </select>
                  )}
                  {row.payment_date_keys.map((key) => (
                    <label className="merge-payment-date" key={key}>
                      补充付款日期
                      <input
                        type="date"
                        value={paymentDates[key] || ""}
                        onChange={(event) => {
                          setConfirming(false);
                          setPaymentDates((current) => ({ ...current, [key]: event.target.value }));
                        }}
                      />
                    </label>
                  ))}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {preview.sheet_order.changed && (
        <div className="merge-sheet-order-note">
          Sheet 顺序将按 Excel 更新；系统中独有的 Sheet 会保留并追加在末尾。
        </div>
      )}
      {batch.status === "archived" && (
        <label className="merge-archive-reason">
          归档更正原因
          <textarea value={reason} onChange={(event) => { setReason(event.target.value); setConfirming(false); }} placeholder="归档批次提交合并时必填" />
        </label>
      )}
      {confirming && (
        <div className="merge-confirm-summary">
          <strong>确认本次合并</strong>
          <span>
            将新增 {preview.summary.create} 条、更新 {preview.summary.update} 条、处理 {preview.summary.payment} 条付款变化；
            无变化及 Excel 缺失的系统记录均保留。
          </span>
        </div>
      )}
      <div className="drawer-actions weekly-merge-actions">
        <span className="muted">
          {hardConflicts.length > 0
            ? `仍有 ${hardConflicts.length} 个不可提交冲突`
            : unresolvedChoices.length > 0
              ? `仍有 ${unresolvedChoices.length} 项需要选择`
              : missingDateKeys.length > 0
                ? `仍缺 ${missingDateKeys.length} 个付款日期`
                : "校验已通过"}
        </span>
        <button className="ghost-button" type="button" onClick={onClose} disabled={submitting}>取消</button>
        {!confirming ? (
          <button className="primary-button" type="button" onClick={() => setConfirming(true)} disabled={!canContinue || submitting}>
            核对并继续
          </button>
        ) : (
          <button className="primary-button" type="button" onClick={applyMerge} disabled={!canContinue || submitting}>
            <Save size={16} />
            {submitting ? "合并中" : "确认合并"}
          </button>
        )}
      </div>
    </Modal>
  );
}

function ExternalExpenseImportDialog({
  batch,
  issue,
  onClose,
  onImported,
  setMessage,
}: {
  batch: Batch;
  issue?: DingtalkAutoImportIssue;
  onClose: () => void;
  onImported: () => Promise<void>;
  setMessage: (message: string) => void;
}) {
  const { t } = useLanguage();
  const defaultDates = externalImportDefaultDates(batch);
  const [dateFrom, setDateFrom] = useState(issue?.application_date || defaultDates.dateFrom);
  const [dateTo, setDateTo] = useState(issue?.application_date || defaultDates.dateTo);
  const [sourceTypes, setSourceTypes] = useState<ExternalExpenseSourceType[]>(issue ? [issue.source_type] : ["operation", "purchase", "monthly", "logistics"]);
  const [approvalNo, setApprovalNo] = useState(issue?.approval_no || "");
  const [applicantIds, setApplicantIds] = useState<string[]>([]);
  const [applicantQuery, setApplicantQuery] = useState("");
  const [preview, setPreview] = useState<ExternalExpensePreview | null>(null);
  const [resultFilter, setResultFilter] = useState<ExternalExpenseResultFilter>("importable");
  const [previewPage, setPreviewPage] = useState(1);
  const [selectedKeys, setSelectedKeys] = useState<Set<string>>(new Set());
  const [groupAssignments, setGroupAssignments] = useState<Record<string, string>>({});
  const [bulkGroup, setBulkGroup] = useState("");
  const previewQueryRef = useRef(0);
  const [loading, setLoading] = useState(false);
  const [importing, setImporting] = useState(false);
  const [error, setError] = useState("");
  const [result, setResult] = useState<ExternalExpenseImportResult | null>(null);
  const busy = loading || importing;

  useEffect(() => {
    void queryPreview(true);
  }, []);

  function rowKey(row: Pick<ExternalExpensePreviewRow, "source_type" | "source_id">) {
    return externalExpenseRowKey(row);
  }

  function validateFilters() {
    if (!sourceTypes.length) return "请至少选择一个支出来源";
    if (issue || approvalNo.trim()) return "";
    if (!dateFrom || !dateTo) return "请选择申请开始和结束日期";
    const start = new Date(`${dateFrom}T00:00:00`);
    const end = new Date(`${dateTo}T00:00:00`);
    if (Number.isNaN(start.getTime()) || Number.isNaN(end.getTime())) return "申请日期格式无效";
    if (end < start) return "申请结束日期不能早于开始日期";
    const days = Math.round((end.getTime() - start.getTime()) / 86400000) + 1;
    if (days > 31) return "单次查询的申请日期范围不能超过 31 天";
    return "";
  }

  async function queryPreview(resetSelection = false) {
    if (importing && resetSelection) return;
    const validationError = validateFilters();
    if (validationError) {
      setError(validationError);
      return;
    }
    const queryId = ++previewQueryRef.current;
    setLoading(true);
    setError("");
    if (resetSelection) {
      setResult(null);
      setSelectedKeys(new Set());
      setGroupAssignments({});
      setBulkGroup("");
    }
    try {
      const payload: ExternalExpensePreviewFilter = {
        batch_id: batch.id,
        date_from: dateFrom,
        date_to: dateTo,
        source_types: sourceTypes,
        ...(issue && { source_id: issue.source_id }),
        approval_no: approvalNo.trim(),
        applicant_ids: applicantIds,
        result_filter: resetSelection ? (issue || approvalNo.trim() ? "matched" : "importable") : resultFilter,
        page: 1,
        page_size: 50,
      };
      const response = await api.previewExternalExpenses(payload);
      if (queryId !== previewQueryRef.current) return;
      setPreview(response);
      setPreviewPage(1);
      if (resetSelection) {
        setResultFilter(payload.result_filter);
        setSelectedKeys(new Set());
      }
    } catch (err) {
      if (queryId === previewQueryRef.current) setError((err as Error).message);
    } finally {
      if (queryId === previewQueryRef.current) setLoading(false);
    }
  }

  function toggleSource(sourceType: ExternalExpenseSourceType) {
    if (busy) return;
    setSourceTypes((current) => current.includes(sourceType) ? current.filter((value) => value !== sourceType) : [...current, sourceType]);
  }

  function toggleApplicant(id: string) {
    if (busy) return;
    setApplicantIds((current) => current.includes(id) ? current.filter((value) => value !== id) : [...current, id]);
  }

  function toggleRow(row: ExternalExpensePreviewRow) {
    if (busy || !row.importable) return;
    const key = rowKey(row);
    setSelectedKeys((current) => toggleExternalExpenseKeys(current, [key]));
  }

  function toggleCurrentPage() {
    if (busy || !preview) return;
    const keys = pagePreviewRows.filter((row) => row.importable).map(rowKey);
    setSelectedKeys((current) => toggleExternalExpenseKeys(current, keys));
  }

  function assignRowGroup(row: ExternalExpensePreviewRow, group: string) {
    if (busy || !row.importable || !row.needs_workbench_sheet || (group && !groupOptions.includes(group))) return;
    setGroupAssignments((current) => ({ ...current, [rowKey(row)]: group }));
  }

  function assignSelectedGroups() {
    if (busy || !bulkGroup) return;
    try {
      setGroupAssignments(assignExternalExpenseGroup(allPreviewRows, selectedKeys, groupAssignments, bulkGroup, groupOptions));
      setError("");
    } catch (err) {
      setError((err as Error).message);
    }
  }

  async function importSelected() {
    if (busy || !selection.size || selection.size > 200) return;
    if (importPlan.unavailableKeys.length) {
      setError("已选记录已变化，请重新查询后选择");
      return;
    }
    if (importPlan.missingKeys.length) {
      setError(`请先为 ${importPlan.missingKeys.length} 条已选记录选择导入归组`);
      return;
    }
    if (issue && !window.confirm(t(
      `将把来源单 ${sourceRef} 导入「${batch.name}」。钉钉若已确认付款，将同时登记实付金额。确认导入？`,
      `La solicitud ${sourceRef} se añadirá al lote «${batch.name}». Si DingTalk confirma el pago, también se registrará el importe pagado. ¿Confirma la importación?`,
    ))) return;
    setImporting(true);
    setError("");
    setResult(null);
    try {
      const response = await api.importExternalExpenses(batch.id, importPlan.items);
      setResult(response);
      setSelectedKeys(new Set());
      setGroupAssignments({});
      setBulkGroup("");
      await onImported();
      if (issue && response.imported_rows > 0) {
        setMessage(t(`已将 ${sourceRef} 导入「${batch.name}」`, `Solicitud ${sourceRef} importada a «${batch.name}».`));
        onClose();
        return;
      }
      await queryPreview(false);
      const summaryMessage = `中间表导入完成：新增 ${response.imported_rows} 条，重复 ${response.duplicate_rows} 条，无效 ${response.invalid_rows} 条`;
      setMessage(summaryMessage);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setImporting(false);
    }
  }

  const filteredApplicantOptions = (preview?.applicant_options || []).filter((option) => {
    const query = applicantQuery.trim().toLowerCase();
    return option.name.toLowerCase().includes(query) || String(option.department || "").toLowerCase().includes(query);
  });
  const allPreviewRows = preview?.all_rows || preview?.rows || [];
  const source = issue && allPreviewRows.find((row) => rowKey(row) === rowKey(issue));
  const sourceRef = source ? source.approval_no || source.source_id : issue?.approval_no || issue?.source_id;
  const selection = issue ? new Set(source?.importable ? [rowKey(source)] : []) : selectedKeys;
  const groupOptions = preview?.workbench_sheet_options || [];
  const importPlan = externalExpenseImportPlan(allPreviewRows, selection, groupAssignments, groupOptions);
  const selectedNeedsGroupCount = allPreviewRows.filter((row) => row.importable && row.needs_workbench_sheet && selectedKeys.has(rowKey(row))).length;
  const filteredPreviewRows = allPreviewRows.filter((row) => {
    if (resultFilter === "importable") return row.importable;
    if (resultFilter === "duplicates") return row.duplicate != null;
    if (resultFilter === "warnings") return row.warnings.length > 0;
    if (resultFilter === "invalid") return row.errors.length > 0;
    return true;
  });
  const previewPageSize = 50;
  const previewTotalPages = Math.max(1, Math.ceil(filteredPreviewRows.length / previewPageSize));
  const currentPreviewPage = Math.min(previewPage, previewTotalPages);
  const pagePreviewRows = filteredPreviewRows.slice(
    (currentPreviewPage - 1) * previewPageSize,
    currentPreviewPage * previewPageSize,
  );
  const pageImportableKeys = pagePreviewRows.filter((row) => row.importable).map(rowKey);
  const allPageSelected = pageImportableKeys.length > 0 && pageImportableKeys.every((key) => selectedKeys.has(key));
  const resultFilterOptions: Array<{ value: ExternalExpenseResultFilter; label: string; count: number }> = preview ? [
    { value: "matched", label: "匹配", count: preview.summary.matched },
    { value: "importable", label: "可导入", count: preview.summary.importable },
    { value: "duplicates", label: "已存在", count: preview.summary.duplicates },
    { value: "warnings", label: "有警告", count: preview.summary.warnings },
    { value: "invalid", label: "不可导入", count: preview.summary.invalid },
  ] : [];

  function groupField(row: ExternalExpensePreviewRow) {
    if (!row.needs_workbench_sheet) return row.workbench_sheet && <small>{t("导入归组", "Grupo de destino")} · {row.workbench_sheet}</small>;
    return <label>
      <small>{t("导入归组", "Grupo de destino")}</small>
      <select aria-label={t(`导入归组 ${row.approval_no || row.source_id}`, `Grupo de destino ${row.approval_no || row.source_id}`)}
        value={groupAssignments[rowKey(row)] || ""} disabled={busy || !row.importable || !groupOptions.length}
        onChange={(event) => assignRowGroup(row, event.target.value)}>
        <option value="">{t("请选择现有分组", "Seleccione un grupo existente")}</option>
        {groupOptions.map((group) => <option key={group} value={group}>{group}</option>)}
      </select>
      {!groupOptions.length && <small>{t("请重新查询获取可选分组", "Actualice la consulta para cargar los grupos")}</small>}
    </label>;
  }

  return (
    <Modal title={issue ? t(`钉钉来源单 ${sourceRef}`, `Solicitud de DingTalk ${sourceRef}`) : t("钉钉流程同步")}
      onClose={onClose} closeDisabled={importing} className={issue ? "external-issue-modal" : "external-expense-modal"}>
      {!issue && <form className="external-expense-filters" onSubmit={(event) => { event.preventDefault(); void queryPreview(true); }}>
        <div className="external-source-selector">
          <span>支出来源</span>
          <label><input type="checkbox" disabled={busy} checked={sourceTypes.includes("operation")} onChange={() => toggleSource("operation")} />运营支出</label>
          <label><input type="checkbox" disabled={busy} checked={sourceTypes.includes("purchase")} onChange={() => toggleSource("purchase")} />采购支出</label>
          <label><input type="checkbox" disabled={busy} checked={sourceTypes.includes("monthly")} onChange={() => toggleSource("monthly")} />月结付款</label>
          <label><input type="checkbox" disabled={busy} checked={sourceTypes.includes("logistics")} onChange={() => toggleSource("logistics")} />物流费用支出</label>
        </div>
        <label title={approvalNo.trim() ? "已按钉钉单号精确查询，日期范围不参与筛选" : undefined}>申请开始日期<input type="date" value={dateFrom} disabled={busy || Boolean(approvalNo.trim())} onChange={(event) => setDateFrom(event.target.value)} /></label>
        <label title={approvalNo.trim() ? "已按钉钉单号精确查询，日期范围不参与筛选" : undefined}>申请结束日期<input type="date" value={dateTo} disabled={busy || Boolean(approvalNo.trim())} onChange={(event) => setDateTo(event.target.value)} /></label>
        <label>钉钉单号<input disabled={busy} value={approvalNo} onChange={(event) => { setApprovalNo(event.target.value); if (event.target.value.trim()) setError(""); }} placeholder="精确匹配，忽略日期" /></label>
        <div className="external-applicant-picker">
          <label>申请人<input disabled={busy} value={applicantQuery} onChange={(event) => setApplicantQuery(event.target.value)} placeholder="搜索并多选申请人" /></label>
          <div className="external-applicant-options">
            {filteredApplicantOptions.length === 0 && <span>查询后显示申请人选项</span>}
            {filteredApplicantOptions.map((option) => (
              <label key={option.id} title={`钉钉用户 ID：${option.id}`}>
                <input type="checkbox" disabled={busy} checked={applicantIds.includes(option.id)} onChange={() => toggleApplicant(option.id)} />
                <span className="external-applicant-option-text">
                  <strong>{option.name}</strong>
                  <small>{option.department || "部门未知"}</small>
                </span>
                <small>{option.count}</small>
              </label>
            ))}
          </div>
        </div>
        <button className="primary-button external-query-button" type="submit" disabled={loading || importing}>
          <Search size={16} />{loading ? "查询中" : "查询"}
        </button>
      </form>}

      {applicantIds.length > 0 && (
        <div className="external-selected-applicants">
          {applicantIds.map((id) => {
            const option = preview?.applicant_options.find((candidate) => candidate.id === id);
            return <button type="button" disabled={busy} key={id} onClick={() => toggleApplicant(id)} title={`钉钉用户 ID：${id}`}>{option?.name || "未识别人员"} ×</button>;
          })}
        </div>
      )}
      {issue && loading && <p role="status">{t("加载中", "Cargando")}</p>}
      {error && <p role="alert" className="error-text external-import-error">{error} {issue && <button type="button" className="text-button" disabled={busy} onClick={() => void queryPreview(true)}>{t("重试", "Reintentar")}</button>}</p>}
      {result && (
        <div className="external-import-result">
          {t(`已导入 ${result.imported_rows} 条，重复 ${result.duplicate_rows} 条，无效 ${result.invalid_rows} 条，含警告 ${result.warnings} 条。`,
            `Importadas: ${result.imported_rows}. Duplicadas: ${result.duplicate_rows}. No válidas: ${result.invalid_rows}. Con advertencias: ${result.warnings}.`)}
        </div>
      )}
      {issue && preview && (source ? <div className="external-issue-source">
        <div className="external-issue-title">
          <strong>{source.summary || t("无摘要", "Sin descripción")}</strong>
          {source.amount != null && <strong>{formatMoney(source.amount, source.currency)}</strong>}
        </div>
        <small>{t(source.source_label)}{source.application_date && ` · ${source.application_date}`}</small>
        <dl>
          {source.applicant && <div><dt>{t("申请人")}</dt><dd>{source.applicant}</dd></div>}
          {source.beneficiary && <div><dt>{t("收款信息", "Beneficiario")}</dt><dd>{source.beneficiary}</dd></div>}
        </dl>
        {(source.importable || source.workbench_sheet) && groupField(source)}
        <ExternalExpenseValidation row={source} issueReason={issue.reason} />
      </div> : <p>{t("未找到这条来源记录", "No se encontró este registro de origen.")}</p>)}
      {!issue && preview && (
        <>
          <div className="external-preview-summary">
            {resultFilterOptions.map((option) => (
              <button
                className={`external-preview-filter${resultFilter === option.value ? " active" : ""}`}
                type="button"
                key={option.value}
                aria-pressed={resultFilter === option.value}
                disabled={loading || importing}
                onClick={() => {
                  setResultFilter(option.value);
                  setPreviewPage(1);
                }}
              >
                {option.label} <strong>{option.count}</strong>
              </button>
            ))}
          </div>
          <div className="external-preview-table-wrap">
            <table className="data-table external-preview-table">
              <thead>
                <tr>
                  <th className="external-select-col"><input type="checkbox" aria-label="选择当前页可导入记录" disabled={busy || !pageImportableKeys.length} checked={allPageSelected} onChange={toggleCurrentPage} /></th>
                  <th>来源</th><th>申请日期</th><th>钉钉单号</th><th>申请人</th><th>状态</th><th>摘要</th><th>金额</th><th>收款信息</th><th>校验结果</th>
                </tr>
              </thead>
              <tbody>
                {pagePreviewRows.length === 0 && <tr><td colSpan={10} className="external-empty-row">没有符合条件的记录</td></tr>}
                {pagePreviewRows.map((row) => (
                  <tr key={rowKey(row)} className={!row.importable ? "external-row-disabled" : row.warnings.length ? "external-row-warning" : ""}>
                    <td className="external-select-col"><input type="checkbox" aria-label={`选择 ${row.approval_no}`} disabled={busy || !row.importable} checked={selectedKeys.has(rowKey(row))} onChange={() => toggleRow(row)} /></td>
                    <td>{row.source_label}</td>
                    <td>{row.application_date || "—"}</td>
                    <td className="mono">{row.approval_no || "—"}</td>
                    <td title={row.applicant_id ? `钉钉用户 ID：${row.applicant_id}` : undefined}>
                      <strong>{row.applicant || "—"}</strong>
                      <small>{row.original_applicant_department || row.applicant_department || ""}</small>
                      {groupField(row)}
                    </td>
                    <td><ExternalApprovalBadge status={row.approval_status} result={row.approval_result} /></td>
                    <td className="external-summary-cell" title={row.summary}>{row.summary || "—"}</td>
                    <td className="amount">{row.amount === undefined || row.amount === null ? "—" : formatMoney(row.amount, row.currency)}</td>
                    <td className="external-beneficiary-cell" title={row.beneficiary}>{row.beneficiary || "—"}</td>
                    <td><ExternalExpenseValidation row={row} /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="external-pagination">
            <span>第 {currentPreviewPage} / {previewTotalPages} 页，共 {filteredPreviewRows.length} 条</span>
            <div>
              <button className="ghost-button" type="button" disabled={busy || currentPreviewPage <= 1} onClick={() => setPreviewPage(currentPreviewPage - 1)}><ChevronLeft size={15} />上一页</button>
              <button className="ghost-button" type="button" disabled={busy || currentPreviewPage >= previewTotalPages} onClick={() => setPreviewPage(currentPreviewPage + 1)}>下一页<ChevronRight size={15} /></button>
            </div>
          </div>
        </>
      )}
      {selectedNeedsGroupCount > 1 && (
        <div className="external-import-actions">
          <label>统一导入归组
            <select aria-label="所选记录统一导入归组" value={bulkGroup} disabled={busy} onChange={(event) => setBulkGroup(event.target.value)}>
              <option value="">请选择现有分组</option>
              {groupOptions.map((group) => <option key={group} value={group}>{group}</option>)}
            </select>
          </label>
          <button className="ghost-button" type="button" disabled={busy || !bulkGroup} onClick={assignSelectedGroups}>应用到所选 {selectedNeedsGroupCount} 条需归组记录</button>
        </div>
      )}
      {(!issue || source?.importable) && <div className="external-import-actions">
        {!issue && <span>{selectedKeys.size > 200 ? "单次最多选择 200 条" : `已选择 ${selectedKeys.size} 条`}{importPlan.missingKeys.length > 0 && `，其中 ${importPlan.missingKeys.length} 条需选择导入归组`}{importPlan.unavailableKeys.length > 0 && "，已选记录已变化，请重新查询"}</span>}
        <button className="primary-button" type="button" onClick={importSelected} disabled={busy || selection.size === 0 || selection.size > 200 || importPlan.missingKeys.length > 0 || importPlan.unavailableKeys.length > 0}>
          <Download size={16} />{importing ? t("导入中") : issue ? t("导入本批次", "Importar a este lote") : `导入选中 ${selectedKeys.size} 条`}
        </button>
      </div>}
    </Modal>
  );
}

function ExternalExpenseValidation({ row, issueReason }: { row: ExternalExpensePreviewRow; issueReason?: string }) {
  const { t } = useLanguage();
  if (row.duplicate) return <span className="external-validation duplicate">{t("已存在", "Ya existe")} · {row.duplicate.batch_name} · {row.duplicate.workbench_sheet || row.duplicate.source_sheet || t("未分 Sheet", "Sin Sheet")}</span>;
  if (row.errors.length) return <span className="external-validation invalid">{row.errors.map((message) => t(message)).join(" · ")}</span>;
  const reasons = issueReason ? importIssueReasons(issueReason).filter((message) => message !== "无法确认公司归组") : [];
  const warnings = [...new Set([...row.warnings, ...reasons])];
  if (warnings.length) return <span className="external-validation warning"><AlertTriangle size={13} />{warnings.map((message) => t(message)).join(" · ")}</span>;
  return issueReason ? null : <span className="external-validation ready">可导入</span>;
}

function Workspace({
  user,
  batches,
  selectedBatch,
  setSelectedBatchId,
  reloadBatches,
  refreshToken,
  onImported,
  setMessage,
  onDirtyChange,
}: {
  user: User;
  batches: Batch[];
  selectedBatch: Batch | null;
  setSelectedBatchId: (id: number | null) => void;
  reloadBatches: () => Promise<void>;
  refreshToken: number;
  onImported: () => void;
  setMessage: (message: string) => void;
  onDirtyChange: (dirty: boolean) => void;
}) {
  const { language, t } = useLanguage();
  const isSmallScreen = useSmallScreen();
  const [gridRows, setGridRows] = useState<GridRow[]>([]);
  const importSummary = useDingtalkImportSummary(user.role === "business" || user.permission_preview ? undefined : selectedBatch?.id ?? null, refreshToken);
  const [importFilter, setImportFilter] = useState<{ batchId: number; filter: DingtalkImportFilter } | null>(null);
  const autoFilter = importFilter && importFilter.batchId === selectedBatch?.id ? importFilter.filter : "all";
  const latestImportDay = importSummary.summary?.latest_import_day;
  const [dirtyCells, setDirtyCells] = useState<Set<string>>(new Set());
  const [deletedLocalIds, setDeletedLocalIds] = useState<Set<string>>(new Set());
  const [deletedSheetNames, setDeletedSheetNames] = useState<Set<string>>(new Set());
  const [filters, setFilters] = useState({
    q: "",
    payment_account: "",
    invoice_status: "",
    pending_amount_min: "",
    pending_amount_max: "",
    finance_review: "",
    general_manager_approval: "",
    dingtalk_lifecycle: "active",
    execution_region: "",
  });
  const [activeSheet, setActiveSheet] = useState(ALL_SHEET);
  const [editingSheet, setEditingSheet] = useState<{ key: string; value: string } | null>(null);
  const [newSheetName, setNewSheetName] = useState<string | null>(null);
  const [sheetOrder, setSheetOrder] = useState<string[]>([]);
  const sheetStateBatchRef = useRef<number | null>(null);
  const [draggedSheet, setDraggedSheet] = useState<string | null>(null);
  const [sheetDropTarget, setSheetDropTarget] = useState<{ key: string; position: "before" | "after" } | null>(null);
  const [sheetOrderSaving, setSheetOrderSaving] = useState(false);
  const [wrapText, setWrapText] = useState(false);
  const gridHeaderLanguage: GridHeaderLanguage = language;
  const [batchCreation, setBatchCreation] = useState<"blank" | "rollover" | null>(null);
  const [editing, setEditing] = useState<Partial<PaymentRequest> | null>(null);
  const [editorDraft, setEditorDraft] = useState<Partial<PaymentRequest> | null>(null);
  const [editorDirty, setEditorDirty] = useState(false);
  const [attachmentCounts, setAttachmentCounts] = useState<Record<number, number>>({});
  const [selectedRows, setSelectedRows] = useState<number[]>([]);
  const [bulkMoveTargetSheet, setBulkMoveTargetSheet] = useState("");
  const [editorInitialTab, setEditorInitialTab] = useState<RequestEditorTab>("request");
  const [pendingEditorNavigation, setPendingEditorNavigation] = useState<PendingEditorNavigation | null>(null);
  const [editorNavigationBusy, setEditorNavigationBusy] = useState(false);
  const [batchMenuOpen, setBatchMenuOpen] = useState(false);
  const [mobileViewOverride, setMobileViewOverride] = useState<MobileViewOverride>(null);
  const [mobileFiltersOpen, setMobileFiltersOpen] = useState(false);
  const [mobileToolsOpen, setMobileToolsOpen] = useState(false);
  const [advancedFiltersOpen, setAdvancedFiltersOpen] = useState(false);
  const [currencyConversion, setCurrencyConversion] = useState<{ request: PaymentRequest; target: CurrencyCode } | null>(null);
  const [historicalCurrencyOpen, setHistoricalCurrencyOpen] = useState(false);
  const [columnSettingsOpen, setColumnSettingsOpen] = useState(false);
  const [gridPreference, setGridPreference] = useState<RequestGridPreference>(defaultGridPreference);
  const batchMenuRef = useRef<HTMLDivElement | null>(null);
  const [reason, setReason] = useState("");
  const hasUnsavedChanges = dirtyCells.size > 0 || deletedLocalIds.size > 0 || deletedSheetNames.size > 0;
  const showMobileCards = isSmallScreen && mobileViewOverride !== "table";

  useEffect(() => {
    api.requestGridPreference()
      .then((result) => setGridPreference(result.preference))
      .catch((err) => setMessage((err as Error).message));
  }, [user.id]);

  useEffect(() => {
    if (isSmallScreen) return;
    setMobileViewOverride(null);
    setMobileFiltersOpen(false);
    setMobileToolsOpen(false);
  }, [isSmallScreen]);

  useEffect(() => {
    setMobileFiltersOpen(false);
    setMobileToolsOpen(false);
  }, [selectedBatch?.id]);

  async function loadRequests() {
    if (!selectedBatch) return;
    const [requestsRes, attachmentsRes] = await Promise.all([
      api.requests(selectedBatch.id, { dingtalk_lifecycle: filters.dingtalk_lifecycle }),
      api.batchAttachments(selectedBatch.id),
    ]);
    const attachmentGroups = groupAttachmentsByRequest(attachmentsRes.attachments);
    setGridRows(toGridRows(requestsRes.requests));
    setAttachmentCounts(countAttachmentsByGroup(attachmentGroups));
    setDirtyCells(new Set());
    setDeletedLocalIds(new Set());
    setDeletedSheetNames(new Set());
    setSelectedRows([]);
    setBulkMoveTargetSheet("");
  }

  async function refreshAttachmentCounts() {
    if (!selectedBatch) {
      setAttachmentCounts({});
      return;
    }
    const res = await api.batchAttachments(selectedBatch.id);
    const attachmentGroups = groupAttachmentsByRequest(res.attachments);
    setAttachmentCounts(countAttachmentsByGroup(attachmentGroups));
  }

  useEffect(() => {
    loadRequests().catch((err) => setMessage((err as Error).message));
  }, [selectedBatch?.id, refreshToken, filters.dingtalk_lifecycle]);

  const serverSheetOrderKey = JSON.stringify(batchWorkbenchSheetOrder(selectedBatch));
  useEffect(() => {
    const batchId = selectedBatch?.id ?? null;
    if (!shouldResetWorkbenchSheets(sheetStateBatchRef.current, batchId, hasUnsavedChanges)) return;
    sheetStateBatchRef.current = batchId;
    setSheetOrder(JSON.parse(serverSheetOrderKey) as string[]);
    setDeletedSheetNames(new Set());
    setDraggedSheet(null);
    setSheetDropTarget(null);
  }, [selectedBatch?.id, serverSheetOrderKey, hasUnsavedChanges]);

  const sheetTabs = useMemo(
    () => getSheetTabs(gridRows, sheetOrder, deletedSheetNames),
    [gridRows, sheetOrder, deletedSheetNames],
  );
  const visibleRows = useMemo(() => gridRows.filter((row) => rowMatchesFilters(row, filters, activeSheet)
    && matchesDingtalkImportFilter(row, autoFilter, importSummary.summary)), [gridRows, filters, activeSheet, autoFilter, importSummary.summary]);
  const visibleGridColumns = useMemo(() => {
    const byKey = new Map(gridColumns.map((column) => [String(column.key), column]));
    const hidden = new Set(gridPreference.hidden);
    return workbenchGridColumnOrder(gridPreference.order)
      .map((key) => byKey.get(key))
      .filter((column): column is GridColumn => Boolean(column) && workbenchGridColumnVisible(String(column!.key), hidden));
  }, [gridPreference]);
  const visibleActiveRows = useMemo(() => visibleRows.filter((row) => !row.__deleted), [visibleRows]);
  const hasActiveExportFilter = autoFilter !== "all" || activeSheet !== ALL_SHEET || Object.entries(filters).some(([key, value]) => (
    key === "dingtalk_lifecycle" ? value !== "active" : value.trim()
  ));
  const activeSheetRows = useMemo(
    () => (activeSheet === ALL_SHEET ? [] : gridRows.filter((row) => requestWorkbenchSheet(row) === activeSheet)),
    [activeSheet, gridRows],
  );
  const visibleTotals = useMemo(
    () => ({
      count: visibleActiveRows.length,
      amount: visibleActiveRows.reduce((sum, row) => sum + requestAmountCny(row, "amount"), 0),
      paidAmount: visibleActiveRows.reduce((sum, row) => sum + requestAmountCny(row, "paid_amount"), 0),
      pendingAmount: visibleActiveRows.reduce((sum, row) => sum + requestAmountCny(row, "pending_amount"), 0),
    }),
    [visibleActiveRows],
  );
  const visibleCurrencyTotals = useMemo(() => currencySubtotals(visibleActiveRows), [visibleActiveRows]);
  const financeReviewCounts = useMemo(
    () => paymentStatusCounts(visibleActiveRows),
    [visibleActiveRows],
  );
  const recentPaymentCount = useMemo(() => gridRows.filter((row) => !row.__deleted && row.recent_payment_review_pending
    && rowMatchesFilters(row, { ...filters, finance_review: "近期付款", general_manager_approval: "" }, ALL_SHEET)).length,
  [gridRows, filters]);
  const batchCompletion = useMemo(() => paymentStatusCounts(gridRows.filter((row) => !row.__deleted)), [gridRows]);
  const showFilteredAmounts = hasActiveExportFilter;
  const mobileQuickFilter = filters.general_manager_approval === GENERAL_MANAGER_EMPTY_FILTER ? GENERAL_MANAGER_EMPTY_FILTER : filters.finance_review;
  const firstVisibleSheet = sheetTabs.find((tab) => tab.key !== ALL_SHEET)?.key || "";
  const defaultWorkbenchSheet = activeSheet === ALL_SHEET
    ? (user.role === "business" ? firstVisibleSheet : "手工录入")
    : activeSheet;
  const defaultSourceSheet = workbenchSheetTarget(defaultWorkbenchSheet, selectedBatch, gridRows);
  const canManageBatchOperations = !user.permission_preview && user.role !== "business";
  const canManageSheets = canManageBatchOperations;
  const canArchiveBatch = !user.permission_preview && ["finance", "general_manager", "admin"].includes(user.role);
  const canRestoreBatch = !user.permission_preview && isPrivilegedRole(user.role);
  const canManageDraftState = selectedBatch?.status === "draft" && canRestoreBatch;
  const canEditGrid = !user.permission_preview && (selectedBatch?.status !== "archived" || isPrivilegedRole(user.role));
  const canCreateRequests = canEditGrid && (user.role !== "business" || Boolean(firstVisibleSheet));
  const canReorderSheets = canManageSheets && canEditGrid && !hasUnsavedChanges && !sheetOrderSaving;
  const batchPayableAmount = Number(selectedBatch?.total_amount) || 0;
  const batchPaidAmount = Number(selectedBatch?.total_paid_amount) || 0;
  const paymentProgress = batchCompletion.total > 0
    ? (batchCompletion.completed / batchCompletion.total) * 100
    : 0;
  const activeSheetPendingDeleteCount = activeSheetRows.filter((row) => row.__deleted).length;
  const canDeleteActiveSheet = canEditGrid
    && activeSheet !== ALL_SHEET
    && sheetTabs.some((tab) => tab.key === activeSheet)
    && !deletedSheetNames.has(activeSheet);
  const canRestoreActiveSheetDelete = canEditGrid && activeSheet !== ALL_SHEET && deletedSheetNames.has(activeSheet);

  function handleSheetDragStart(event: DragEvent<HTMLButtonElement>, sheetKey: string) {
    if (!canReorderSheets || sheetKey === ALL_SHEET) {
      event.preventDefault();
      return;
    }
    setDraggedSheet(sheetKey);
    setActiveSheet(sheetKey);
    event.dataTransfer.effectAllowed = "move";
    event.dataTransfer.setData("text/plain", sheetKey);
  }

  function handleSheetDragOver(event: DragEvent<HTMLButtonElement>, sheetKey: string) {
    if (!draggedSheet || sheetKey === ALL_SHEET || sheetKey === draggedSheet) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = "move";
    const bounds = event.currentTarget.getBoundingClientRect();
    const position = event.clientX < bounds.left + bounds.width / 2 ? "before" : "after";
    setSheetDropTarget({ key: sheetKey, position });
  }

  async function handleSheetDrop(event: DragEvent<HTMLButtonElement>, targetKey: string) {
    event.preventDefault();
    const sourceKey = draggedSheet || event.dataTransfer.getData("text/plain");
    const position = sheetDropTarget?.key === targetKey ? sheetDropTarget.position : "before";
    setDraggedSheet(null);
    setSheetDropTarget(null);
    if (!selectedBatch || !sourceKey || sourceKey === targetKey || !canReorderSheets) return;

    const previousOrder = sheetTabs.filter((tab) => tab.key !== ALL_SHEET).map((tab) => tab.key);
    const nextOrder = previousOrder.filter((key) => key !== sourceKey);
    const targetIndex = nextOrder.indexOf(targetKey);
    if (targetIndex < 0) return;
    nextOrder.splice(targetIndex + (position === "after" ? 1 : 0), 0, sourceKey);
    if (nextOrder.every((key, index) => key === previousOrder[index])) return;

    setSheetOrder(nextOrder);
    setSheetOrderSaving(true);
    try {
      await api.updateSheetOrder(selectedBatch.id, nextOrder, selectedBatch.version, true);
      await reloadBatches();
      setMessage("Sheet 顺序已保存");
    } catch (error) {
      setSheetOrder(previousOrder);
      setMessage((error as Error).message);
    } finally {
      setSheetOrderSaving(false);
    }
  }

  function handleSheetDragEnd() {
    setDraggedSheet(null);
    setSheetDropTarget(null);
  }

  useEffect(() => {
    onDirtyChange(hasUnsavedChanges || editorDirty);
    const handler = (event: BeforeUnloadEvent) => {
      if (!hasUnsavedChanges && !editorDirty) return;
      event.preventDefault();
      event.returnValue = "";
    };
    window.addEventListener("beforeunload", handler);
    return () => {
      onDirtyChange(false);
      window.removeEventListener("beforeunload", handler);
    };
  }, [hasUnsavedChanges, editorDirty, onDirtyChange]);

  useEffect(() => {
    if (activeSheet === ALL_SHEET) return;
    if (!sheetTabs.some((tab) => tab.key === activeSheet)) setActiveSheet(ALL_SHEET);
  }, [activeSheet, sheetTabs]);

  useEffect(() => {
    if (!batchMenuOpen) return;
    const handlePointerDown = (event: PointerEvent) => {
      if (!batchMenuRef.current?.contains(event.target as Node)) setBatchMenuOpen(false);
    };
    const handleKeyDown = (event: globalThis.KeyboardEvent) => {
      if (event.key === "Escape") setBatchMenuOpen(false);
    };
    document.addEventListener("pointerdown", handlePointerDown);
    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("pointerdown", handlePointerDown);
      document.removeEventListener("keydown", handleKeyDown);
    };
  }, [batchMenuOpen]);

  function guardedSelectBatch(id: number) {
    if (hasUnsavedChanges && !window.confirm("当前表格有未保存更改，切换批次会丢失这些更改。继续切换吗？")) return;
    setSelectedBatchId(id);
  }

  async function finishBatchCreation(batch: Batch, message: string) {
    setBatchCreation(null);
    try {
      await reloadBatches();
      guardedSelectBatch(batch.id);
      setMessage(message);
    } catch {
      setMessage(`${message} · ${t("批次列表刷新失败，请刷新页面查看。", "No se pudo actualizar la lista de lotes. Recargue la página.")}`);
    }
  }

  async function saveRequest(payload: Partial<PaymentRequest>) {
    if (!selectedBatch) return;
    const writablePayload = withoutDerivedPaymentFields(payload);
    delete writablePayload.raw_extra;
    let savedRequest: PaymentRequest;
    if (payload.id) {
      const group = requestWorkbenchSheet(payload);
      const movedToFixedGroup = editing && requestWorkbenchSheet(editing) !== group
        && selectedBatch.workbench_sheet_options?.includes(group);
      const result = await api.updateRequest(selectedBatch.id, payload.id, {
        ...writablePayload,
        ...(movedToFixedGroup ? { workbench_sheet_target: group } : {}),
        expected_version: Number(payload.version || 1),
        reason,
      });
      savedRequest = result.request;
    } else {
      const result = await api.createRequest(selectedBatch.id, writablePayload);
      savedRequest = result.request;
    }
    setEditing(savedRequest);
    setEditorDraft(null);
    setEditorDirty(false);
    setReason("");
    await loadRequests();
    await reloadBatches();
    setMessage("已保存");
    return savedRequest;
  }

  async function reloadEditingRequest(requestId: number) {
    if (!selectedBatch) return undefined;
    const result = await api.requests(selectedBatch.id, { dingtalk_lifecycle: "all" });
    const latest = result.requests.find((item) => item.id === requestId);
    if (!latest) {
      setMessage("该请款已不存在，可能已被其他用户删除");
      return undefined;
    }
    setEditing(latest);
    setEditorDraft(null);
    setEditorDirty(false);
    await loadRequests();
    await reloadBatches();
    return latest;
  }

  async function refreshReviewedRequest(id: number, reviewedAt?: string) {
    if (!selectedBatch) return;
    const { requests } = await api.requests(selectedBatch.id, { dingtalk_lifecycle: "all" });
    const latest = requests.find((record) => record.id === id);
    if (latest) setGridRows((rows) => rows.map((row) => row.id === id ? withReviewedPaymentFields(row, latest) : row));
    await reloadBatches();
    if (reviewedAt && latest && !latest.dingtalk_review_pending) setMessage(t("财务核对已保存", "Revisión financiera guardada"));
  }

  function requestCurrencyConversion(request: Partial<PaymentRequest>, target: string) {
    if (!request.id || !["CNY", "USD", "MXN"].includes(target)) return;
    if (hasUnsavedChanges || editorDirty) {
      setMessage("当前有未保存修改，请先保存或放弃后再切换币种");
      return;
    }
    const currentCurrency = String(request.currency || "CNY").toUpperCase();
    if (currentCurrency === target) return;
    setCurrencyConversion({ request: request as PaymentRequest, target: target as CurrencyCode });
  }

  async function currencyConversionApplied(updatedRequest: PaymentRequest) {
    setCurrencyConversion(null);
    if (editing?.id === updatedRequest.id) setEditing(updatedRequest);
    setEditorDraft(null);
    setEditorDirty(false);
    await loadRequests();
    await reloadBatches();
    setMessage(`币种已切换为 ${currencyLabel(updatedRequest.currency)}`);
  }

  function activateRequestEditor(request: Partial<PaymentRequest>, initialTab: RequestEditorTab) {
    setEditing(request);
    setEditorInitialTab(initialTab);
    setEditorDraft(null);
    setEditorDirty(false);
    setReason("");
  }

  function resetRequestEditor() {
    setEditing(null);
    setEditorInitialTab("request");
    setEditorDraft(null);
    setEditorDirty(false);
    setPendingEditorNavigation(null);
    setReason("");
  }

  function openRequestEditor(request: Partial<PaymentRequest>, initialTab: RequestEditorTab = "request") {
    if (editing?.id && request.id && editing.id === request.id) {
      setEditorInitialTab(initialTab);
      return;
    }
    if (editing && editorDirty) {
      setPendingEditorNavigation({ kind: "switch", request, initialTab });
      return;
    }
    activateRequestEditor(request, initialTab);
  }

  function applyQuickFilter(filter: string) {
    if (filter === "近期付款") {
      setActiveSheet(ALL_SHEET);
      setImportFilter(null);
    }
    setFilters((current) => ({
      ...current,
      finance_review: filter === GENERAL_MANAGER_EMPTY_FILTER ? "" : filter,
      general_manager_approval: filter === GENERAL_MANAGER_EMPTY_FILTER ? GENERAL_MANAGER_EMPTY_FILTER : "",
    }));
  }

  function closeRequestEditor() {
    if (editorDirty) {
      setPendingEditorNavigation({ kind: "close" });
      return;
    }
    resetRequestEditor();
  }

  async function saveBeforeEditorNavigation() {
    if (!pendingEditorNavigation || !editing) return;
    const navigation = pendingEditorNavigation;
    setEditorNavigationBusy(true);
    try {
      await saveRequest(editorDraft || editing);
      setPendingEditorNavigation(null);
      if (navigation.kind === "close") resetRequestEditor();
      else activateRequestEditor(navigation.request, navigation.initialTab);
    } catch (err) {
      setMessage((err as Error).message);
    } finally {
      setEditorNavigationBusy(false);
    }
  }

  function discardBeforeEditorNavigation() {
    if (!pendingEditorNavigation) return;
    const navigation = pendingEditorNavigation;
    setPendingEditorNavigation(null);
    if (navigation.kind === "close") resetRequestEditor();
    else activateRequestEditor(navigation.request, navigation.initialTab);
  }

  async function saveGridChanges() {
    if (!selectedBatch || !hasUnsavedChanges) return;
    const creates = gridRows
      .filter((row) => row.__isNew && !row.__deleted && rowHasContent(row))
      .map(stripGridRow);
    const updates = gridRows
      .filter((row) => row.id && dirtyRowIds(dirtyCells).has(row.__localId) && !row.__deleted)
      .map((row) => ({
        id: row.id!,
        expected_version: Number(row.version || 1),
        ...buildDirtyGridPayload(
          row as unknown as Record<string, unknown>,
          dirtyCells,
          calculatedRequestFields as unknown as ReadonlySet<string>,
        ),
        ...(dirtyCells.has(`${row.__localId}:source_sheet`)
          && selectedBatch.workbench_sheet_options?.includes(requestWorkbenchSheet(row))
          ? { workbench_sheet_target: requestWorkbenchSheet(row) }
          : {}),
      }));
    const deletes = Array.from(deletedLocalIds)
      .map((localId) => gridRows.find((row) => row.__localId === localId))
      .filter((row): row is GridRow & { id: number } => Boolean(row?.id))
      .map((row) => ({ id: row.id, expected_version: Number(row.version || 1) }));
    try {
      let batchVersion = selectedBatch.version;
      if (creates.length || updates.length || deletes.length) {
        await api.bulkSaveRequests(selectedBatch.id, { creates, updates, deletes, reason });
        batchVersion = (await api.batch(selectedBatch.id)).batch.version;
      }
      const savedSheetOrder = getSheetTabs(gridRows, sheetOrder, deletedSheetNames)
        .filter((tab) => tab.key !== ALL_SHEET && !deletedSheetNames.has(tab.key))
        .map((tab) => tab.key);
      const sheetOrderChanged = !sameSheetOrder(savedSheetOrder, batchWorkbenchSheetOrder(selectedBatch));
      if (canManageSheets && sheetOrderChanged) {
        await api.updateSheetOrder(selectedBatch.id, savedSheetOrder, batchVersion, true);
      }
      setSheetOrder(savedSheetOrder);
      setReason("");
      setDeletedSheetNames(new Set());
      await loadRequests();
      await reloadBatches();
      setMessage("表格更改已保存");
    } catch (error) {
      if (isApiError(error, "VERSION_CONFLICT")) {
        await loadRequests();
        await reloadBatches();
        setMessage(`${writeErrorMessage(error)}，服务端最新数据已重新加载`);
        return;
      }
      setMessage(writeErrorMessage(error));
    }
  }

  async function discardUnsavedChanges() {
    if (!hasUnsavedChanges && !editorDirty) return;
    if (!window.confirm("确定放弃当前页面尚未保存的修改吗？已保存的数据不会变化。")) return;
    setEditingSheet(null);
    setNewSheetName(null);
    setEditing(null);
    setEditorDraft(null);
    setEditorDirty(false);
    setReason("");
    setDeletedSheetNames(new Set());
    setSheetOrder(batchWorkbenchSheetOrder(selectedBatch));
    await loadRequests();
    setMessage("未保存修改已放弃");
  }

  function exportCurrentResults() {
    if (!selectedBatch) return;
    if (hasUnsavedChanges || editorDirty) {
      setMessage("请先保存或放弃未保存修改，再导出");
      return;
    }
    if (visibleActiveRows.length === 0) {
      setMessage("当前筛选没有可导出的记录");
      return;
    }
    if (!hasActiveExportFilter) {
      window.open(scopedApiUrl(`/api/batches/${selectedBatch.id}/export.xlsx`), "_blank", "noopener");
      return;
    }
    const params = new URLSearchParams({ filtered: "true" });
    const exportFilters = {
      q: filters.q.trim(),
      payment_account: filters.payment_account.trim(),
      invoice_status: filters.invoice_status.trim(),
      pending_amount_min: filters.pending_amount_min.trim(),
      pending_amount_max: filters.pending_amount_max.trim(),
      finance_review: filters.finance_review.trim(),
      general_manager_approval: filters.general_manager_approval.trim(),
      dingtalk_lifecycle: filters.dingtalk_lifecycle,
      execution_region: filters.execution_region,
    };
    Object.entries(exportFilters).forEach(([key, value]) => {
      if (value) params.set(key, value);
    });
    if (activeSheet !== ALL_SHEET) params.set("workbench_sheet", activeSheet);
    if (autoFilter === "latest" && latestImportDay) params.set("dingtalk_auto_import_day", latestImportDay);
    if (autoFilter === "pending") params.set("dingtalk_review_pending", "true");
    window.open(scopedApiUrl(`/api/batches/${selectedBatch.id}/export.xlsx?${params.toString()}`), "_blank", "noopener");
  }

  async function restoreInitialDraftState() {
    if (!selectedBatch || !canManageDraftState) return;
    if (
      !window.confirm(
        `确定将草稿“${selectedBatch.name}”还原到初始状态吗？\n\n当前已经保存的新增、修改、删除、付款和附件变更都会被撤回；页面上未保存的修改也会被放弃。系统会先保留一份还原前快照。`,
      )
    ) return;
    await api.restoreBatchBaseline(selectedBatch.id, selectedBatch.version);
    setEditingSheet(null);
    setNewSheetName(null);
    setEditing(null);
    setEditorDraft(null);
    setEditorDirty(false);
    setReason("");
    await loadRequests();
    await reloadBatches();
    setMessage("草稿已还原到初始状态");
  }

  async function setCurrentBaseline() {
    if (!selectedBatch || !canManageDraftState) return;
    if (hasUnsavedChanges || editorDirty) {
      setMessage("请先保存或放弃未保存修改，再设置还原点");
      return;
    }
    if (!window.confirm(`确定把草稿“${selectedBatch.name}”当前状态设为新的还原点吗？之后一键还原会回到现在。`)) return;
    await api.setBatchBaseline(selectedBatch.id, selectedBatch.version);
    await reloadBatches();
    setMessage("当前草稿状态已设为还原点");
  }

  async function deleteCurrentDraft() {
    if (!selectedBatch || !canManageDraftState) return;
    if (!window.confirm(`确定删除草稿批次“${selectedBatch.name}”吗？删除后该批次下的请款、付款明细和附件凭证也会删除。`)) return;
    await api.deleteBatch(selectedBatch.id, selectedBatch.version);
    setEditing(null);
    setEditorDraft(null);
    setEditorDirty(false);
    setSelectedRows([]);
    setActiveSheet(ALL_SHEET);
    setSelectedBatchId(null);
    await reloadBatches();
    setMessage("草稿批次已删除");
  }

  async function archiveCurrentBatch() {
    if (!selectedBatch) return;
    if (hasUnsavedChanges) {
      setMessage("请先保存表格更改，再修改批次状态");
      return;
    }
    await api.archive(selectedBatch.id, selectedBatch.version);
    await reloadBatches();
    setMessage("批次已归档");
  }

  async function restoreCurrentBatchDraft() {
    if (!selectedBatch) return;
    if (hasUnsavedChanges) {
      setMessage("请先保存表格更改，再修改批次状态");
      return;
    }
    await api.unarchive(selectedBatch.id, selectedBatch.version);
    await reloadBatches();
    setMessage("批次已恢复为草稿");
  }

  function mergeVisibleRows(nextVisibleRows: GridRow[]) {
    setGridRows((previousRows) => {
      const nextByLocalId = new Map(nextVisibleRows.map((row) => [row.__localId, row]));
      const seen = new Set<string>();
      const mergedRows = previousRows.map((row) => {
        const next = nextByLocalId.get(row.__localId);
        if (!next) return row;
        seen.add(row.__localId);
        return next;
      });
      const appendedRows = nextVisibleRows.filter((row) => !seen.has(row.__localId) && !previousRows.some((previous) => previous.__localId === row.__localId));
      return [...mergedRows, ...appendedRows];
    });
  }

  function addBlankRow() {
    const row = { ...emptyRequest, __localId: newLocalId(), __isNew: true, source_sheet: defaultSourceSheet, workbench_sheet: defaultWorkbenchSheet };
    setGridRows([...gridRows, row]);
    const nextDirty = new Set(dirtyCells);
    nextDirty.add(`${row.__localId}:source_sheet`);
    setDirtyCells(nextDirty);
  }

  function beginCreateSheet() {
    if (!canManageSheets || !canEditGrid) return;
    setEditingSheet(null);
    setNewSheetName(nextSheetName(sheetTabs));
  }

  async function commitCreateSheet() {
    if (newSheetName === null) return;
    const rawName = newSheetName.trim();
    if (!rawName) {
      setNewSheetName(null);
      setMessage("Sheet 名称不能为空，已取消新增");
      return;
    }
    const name = normalizeSheetName(rawName);
    if (name === "全部") {
      setNewSheetName(null);
      setMessage("Sheet 名称不能叫“全部”，已取消新增");
      return;
    }
    if (sheetTabs.some((tab) => tab.key !== ALL_SHEET && tab.key === name)) {
      setNewSheetName(null);
      setMessage("Sheet 名称已存在，已取消新增");
      return;
    }
    setNewSheetName(null);
    if (!selectedBatch) return;
    const nextOrder = [...sheetTabs.filter((tab) => tab.key !== ALL_SHEET).map((tab) => tab.key), name];
    setSheetOrderSaving(true);
    try {
      await api.updateSheetOrder(selectedBatch.id, nextOrder, selectedBatch.version, true);
      setSheetOrder(nextOrder);
      setImportFilter(null);
      setFilters({
        q: "",
        payment_account: "",
        invoice_status: "",
        pending_amount_min: "",
        pending_amount_max: "",
        finance_review: "",
        general_manager_approval: "",
        dingtalk_lifecycle: "active",
        execution_region: "",
      });
      setActiveSheet(name);
      await reloadBatches();
      setMessage(`已新增 Sheet：${name}`);
    } catch (error) {
      setMessage((error as Error).message);
    } finally {
      setSheetOrderSaving(false);
    }
  }

  function handleCreateSheetKeyDown(event: KeyboardEvent<HTMLInputElement>) {
    event.stopPropagation();
    if (event.key === "Enter") {
      event.preventDefault();
      void commitCreateSheet();
    }
    if (event.key === "Escape") {
      event.preventDefault();
      setNewSheetName(null);
    }
  }

  function beginRenameSheet(sheetKey: string) {
    if (!canManageSheets || sheetKey === ALL_SHEET) return;
    if (!canRenameWorkbenchSheet(sheetKey, selectedBatch, gridRows)) {
      setMessage("该组织分组由归组规则管理，不能通过重命名修改原始部门");
      return;
    }
    const rowsInSheet = gridRows.filter((row) => requestWorkbenchSheet(row) === sheetKey);
    if (rowsInSheet.length > 0 && rowsInSheet.every((row) => row.__deleted)) return;
    setNewSheetName(null);
    setActiveSheet(sheetKey);
    setEditingSheet({ key: sheetKey, value: sheetKey });
  }

  async function commitRenameSheet() {
    if (!editingSheet) return;
    const oldName = editingSheet.key;
    if (!canRenameWorkbenchSheet(oldName, selectedBatch, gridRows)) {
      setEditingSheet(null);
      setMessage("该组织分组由归组规则管理，不能通过重命名修改原始部门");
      return;
    }
    const rawNewName = editingSheet.value.trim();
    if (!rawNewName) {
      setMessage("Sheet 名称不能为空，已取消重命名");
      setEditingSheet(null);
      return;
    }
    const newName = normalizeSheetName(rawNewName);
    if (newName === oldName) {
      setEditingSheet(null);
      return;
    }
    if (sheetTabs.some((tab) => tab.key !== ALL_SHEET && tab.key !== oldName && tab.key === newName)) {
      setMessage("Sheet 名称已存在，已取消重命名");
      setEditingSheet(null);
      return;
    }
    const affectedRows = gridRows.filter((row) => requestWorkbenchSheet(row) === oldName);
    if (affectedRows.length === 0) {
      setEditingSheet(null);
      if (!selectedBatch) return;
      const nextOrder = sheetOrder.map((name) => name === oldName ? newName : name);
      setSheetOrderSaving(true);
      try {
        await api.updateSheetOrder(selectedBatch.id, nextOrder, selectedBatch.version, true);
        setSheetOrder(nextOrder);
        setActiveSheet(newName);
        await reloadBatches();
        setMessage(`Sheet 已重命名为 ${newName}`);
      } catch (error) {
        setMessage((error as Error).message);
      } finally {
        setSheetOrderSaving(false);
      }
      return;
    }
    const nextDirty = new Set(dirtyCells);
    affectedRows.forEach((row) => nextDirty.add(`${row.__localId}:source_sheet`));
    const rawTarget = workbenchSheetTarget(newName, selectedBatch, gridRows);
    setGridRows(gridRows.map((row) => (requestWorkbenchSheet(row) === oldName ? moveToWorkbenchSheet(row, newName, rawTarget) : row)));
    setDirtyCells(nextDirty);
    setSheetOrder((current) => {
      const next = current.map((name) => name === oldName ? newName : name);
      return next.includes(newName) ? next : [...next, newName];
    });
    setActiveSheet(newName);
    setEditingSheet(null);
    setMessage(`Sheet 已重命名为 ${newName}，请保存更改`);
  }

  function handleSheetRenameKeyDown(event: KeyboardEvent<HTMLInputElement>) {
    event.stopPropagation();
    if (event.key === "Enter") {
      event.preventDefault();
      void commitRenameSheet();
    }
    if (event.key === "Escape") {
      event.preventDefault();
      setEditingSheet(null);
    }
  }

  function markDeleteSelected() {
    if (!canEditGrid) return;
    const selected = new Set(selectedRows);
    const nextDeleted = new Set(deletedLocalIds);
    const nextRows = gridRows.map((row) => {
      if (row.id && selected.has(row.id)) {
        nextDeleted.add(row.__localId);
        return { ...row, __deleted: true };
      }
      return row;
    });
    setGridRows(nextRows);
    setDeletedLocalIds(nextDeleted);
    setSelectedRows([]);
  }

  function markMoveSelected() {
    if (!canManageSheets || !canEditGrid || !bulkMoveTargetSheet) return;
    const targetSheet = normalizeSheetName(bulkMoveTargetSheet);
    const rawTarget = workbenchSheetTarget(targetSheet, selectedBatch, gridRows);
    const selected = new Set(selectedRows);
    const nextDirty = new Set(dirtyCells);
    let changedCount = 0;
    const nextRows = gridRows.map((row) => {
      if (!row.id || !selected.has(row.id) || row.__deleted || requestWorkbenchSheet(row) === targetSheet) {
        return row;
      }
      nextDirty.add(`${row.__localId}:source_sheet`);
      changedCount += 1;
      return moveToWorkbenchSheet(row, targetSheet, rawTarget);
    });
    if (changedCount === 0) {
      setMessage(`所选记录已经位于 Sheet“${targetSheet}”`);
      return;
    }
    setGridRows(nextRows);
    setDirtyCells(nextDirty);
    setSelectedRows([]);
    setBulkMoveTargetSheet("");
    setMessage(`已将 ${changedCount} 条记录标记移动到 Sheet“${targetSheet}”，请点击“保存更改”`);
  }

  function markDeleteActiveSheet() {
    if (!canDeleteActiveSheet) return;
    const targetRows = activeSheetRows.filter((row) => !row.__deleted);
    const detail = targetRows.length
      ? `将把 ${targetRows.length} 行标记为待删除，并移除该 Sheet。`
      : "该 Sheet 当前没有请款记录，将直接移除 Sheet。";
    const confirmed = window.confirm(`确定删除 Sheet“${activeSheet}”吗？\n\n${detail}\n点击“保存更改”后生效。`);
    if (!confirmed) return;
    const targetLocalIds = new Set(targetRows.map((row) => row.__localId));
    const nextDeleted = new Set(deletedLocalIds);
    targetLocalIds.forEach((localId) => nextDeleted.add(localId));
    setGridRows(gridRows.map((row) => (targetLocalIds.has(row.__localId) ? { ...row, __deleted: true } : row)));
    setDeletedLocalIds(nextDeleted);
    setDeletedSheetNames(new Set([...deletedSheetNames, activeSheet]));
    setSelectedRows([]);
    setEditingSheet(null);
    setNewSheetName(null);
    setMessage(`Sheet“${activeSheet}”已标记删除，可撤回或保存更改`);
  }

  function restoreActiveSheetDelete() {
    if (!canRestoreActiveSheetDelete) return;
    const targetLocalIds = new Set(activeSheetRows.filter((row) => row.__deleted).map((row) => row.__localId));
    const nextDeleted = new Set(deletedLocalIds);
    targetLocalIds.forEach((localId) => nextDeleted.delete(localId));
    setGridRows(gridRows.map((row) => (targetLocalIds.has(row.__localId) ? { ...row, __deleted: false } : row)));
    setDeletedLocalIds(nextDeleted);
    const nextDeletedSheets = new Set(deletedSheetNames);
    nextDeletedSheets.delete(activeSheet);
    setDeletedSheetNames(nextDeletedSheets);
    setMessage(`已撤回 Sheet“${activeSheet}”的删除标记`);
  }

  if (!selectedBatch) {
    return (
      <div className="workspace-grid empty-workspace">
        <section className="content-panel empty-state">
          <h2>还没有批次</h2>
          <p>{canManageBatchOperations ? "先创建一个本周草稿，再开始录入或从 Excel 导入。" : "当前还没有可查看的批次，请联系管理员。"}</p>
          {canManageBatchOperations && (
            <>
              <button className="primary-button" type="button" onClick={() => setBatchCreation("blank")}>
                <Plus size={16} />
                新建批次
              </button>
              <DingtalkUnassignedButton count={importSummary.summary?.unassigned_count} />
            </>
          )}
        </section>
        {batchCreation === "blank" && (
          <BatchCreationDialog onClose={() => setBatchCreation(null)} onCreated={finishBatchCreation} />
        )}
      </div>
    );
  }

  return (
    <div className="workspace-grid">
      <section className="batch-overview-panel">
        <div className="batch-overview-head">
          <div className="batch-context">
            <div className="batch-picker">
              <label>
                当前批次
                <select value={selectedBatch.id} onChange={(event) => guardedSelectBatch(Number(event.target.value))}>
                  {batches.map((batch) => (
                    <option key={batch.id} value={batch.id}>{batch.name}</option>
                  ))}
                </select>
              </label>
            </div>
            {canManageBatchOperations && (
              <button className="ghost-button batch-create-button" type="button" onClick={() => setBatchCreation("blank")}>
                <Plus size={16} />
                新建批次
              </button>
            )}
            <div className="batch-context-meta">
              <div className="batch-context-item">
                <span>状态</span>
                <StatusPill value={selectedBatch.status === "archived" ? "已归档" : "草稿"} />
              </div>
              <div className="batch-context-item batch-period">
                <span>期间</span>
                <strong>{formatDateRange(selectedBatch.start_date, selectedBatch.end_date)}</strong>
              </div>
            </div>
          </div>
          <div className={`batch-primary-actions${isSmallScreen && !mobileToolsOpen ? " mobile-tools-collapsed" : ""}`}>
            {canManageBatchOperations && (
              <button className="primary-button" type="button" onClick={() => setBatchCreation("rollover")}>
                <Archive size={16} />
                {t("归档并新建申请单")}
              </button>
            )}
            {selectedBatch.status === "draft" && canArchiveBatch && (
              <button className="ghost-button" onClick={archiveCurrentBatch} type="button">
                <Archive size={16} />
                归档
              </button>
            )}
            {selectedBatch.status === "archived" && canRestoreBatch && (
              <button className="ghost-button" onClick={restoreCurrentBatchDraft} type="button">
                <RefreshCcw size={16} />
                恢复草稿
              </button>
            )}
            {(canManageDraftState || user.role === "admin") && (
              <div className="batch-more" ref={batchMenuRef}>
                <button
                  className="ghost-button"
                  type="button"
                  aria-haspopup="menu"
                  aria-expanded={batchMenuOpen}
                  onClick={() => setBatchMenuOpen((open) => !open)}
                >
                  <MoreHorizontal size={16} />
                  更多
                </button>
                {batchMenuOpen && (
                  <div className="batch-more-menu" role="menu">
                    {canManageDraftState && (
                      <>
                        <button type="button" role="menuitem" onClick={() => { setBatchMenuOpen(false); void setCurrentBaseline(); }}>
                          <Save size={16} />
                          设为还原点
                        </button>
                        <button type="button" role="menuitem" onClick={() => { setBatchMenuOpen(false); void restoreInitialDraftState(); }}>
                          <Undo2 size={16} />
                          还原到初始状态
                        </button>
                      </>
                    )}
                    {user.role === "admin" && (
                      <button type="button" role="menuitem" onClick={() => { setBatchMenuOpen(false); setHistoricalCurrencyOpen(true); }}>
                        <RefreshCcw size={16} />
                        历史币种恢复
                      </button>
                    )}
                    {canManageDraftState && (
                      <>
                        <div className="batch-more-separator" role="separator" />
                        <button className="danger-menu-item" type="button" role="menuitem" onClick={() => { setBatchMenuOpen(false); void deleteCurrentDraft(); }}>
                          <Trash2 size={16} />
                          删除当前草稿
                        </button>
                      </>
                    )}
                  </div>
                )}
              </div>
            )}
          </div>
        </div>
        <div className="batch-metric-grid">
          <div className="batch-metric-card">
            <span>批次记录</span>
            <strong>{language === "es" ? `${selectedBatch.request_count || 0} registro(s)` : `${selectedBatch.request_count || 0} 条`}</strong>
          </div>
          <div className="batch-metric-card">
            <span>批次应付（折合人民币）</span>
            <strong>{formatMoney(batchPayableAmount)}</strong>
          </div>
          <div className="batch-metric-card">
            <span>累计已支付（折合人民币）</span>
            <strong>{formatMoney(batchPaidAmount)}</strong>
          </div>
          <div className="batch-metric-card">
            <span>待付款（折合人民币）</span>
            <strong>{formatMoney(selectedBatch.total_pending_amount || 0)}</strong>
          </div>
        </div>
        <div className="payment-progress">
          <div className="payment-progress-label">
            <span>处理进度</span>
            <strong>{language === "es" ? `Completadas ${batchCompletion.completed}/${batchCompletion.total}` : `已完成 ${batchCompletion.completed}/${batchCompletion.total} 单`} · {paymentProgress.toFixed(1)}%</strong>
          </div>
          <div className="payment-progress-track" role="progressbar" aria-label="批次处理进度" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Number(paymentProgress.toFixed(1))}>
            <div className="payment-progress-fill" style={{ width: `${paymentProgress}%` }} />
          </div>
        </div>
        {!!selectedBatch.currency_totals?.length && (
          <details className="batch-currency-details">
            <summary>{language === "es" ? "Ver desglose por moneda" : "查看各币种明细"}</summary>
            <div className="batch-currency-subtotals" aria-label="批次各币种小计">
              {selectedBatch.currency_totals.map((subtotal) => (
                <div
                  className={`currency-detail-row currency-${subtotal.currency.toLowerCase()}`}
                  key={subtotal.currency}
                >
                  <strong className="currency-code">{subtotal.currency}</strong>
                  <span>
                    {language === "es"
                      ? `A pagar ${formatMoney(subtotal.amount, subtotal.currency)} · Pagado ${formatMoney(subtotal.paid_amount, subtotal.currency)} · Pendiente ${formatMoney(subtotal.pending_amount, subtotal.currency)}`
                      : `应付 ${formatMoney(subtotal.amount, subtotal.currency)} · 已付 ${formatMoney(subtotal.paid_amount, subtotal.currency)} · 待付 ${formatMoney(subtotal.pending_amount, subtotal.currency)}`}
                  </span>
                </div>
              ))}
            </div>
          </details>
        )}
      </section>
      {isSmallScreen && canManageBatchOperations && (
        <button
          className={mobileToolsOpen ? "ghost-button mobile-tools-toggle active-toggle" : "ghost-button mobile-tools-toggle"}
          type="button"
          aria-expanded={mobileToolsOpen}
          onClick={() => setMobileToolsOpen((open) => !open)}
        >
          <MoreHorizontal size={16} />
          {mobileToolsOpen ? "收起工具" : "更多工具"}
        </button>
      )}
      {canManageBatchOperations && (
          <TopbarImportActions
            selectedBatch={selectedBatch}
            toolsCollapsed={isSmallScreen && !mobileToolsOpen}
            autoImport={{
              data: importSummary,
              filter: autoFilter,
              onFilter: (filter) => {
                setImportFilter({ batchId: selectedBatch.id, filter });
                setSelectedRows([]);
              },
              pendingCount: gridRows.filter((row) => !row.__deleted && row.dingtalk_review_pending).length,
            }}
            hasUnsavedChanges={hasUnsavedChanges || editorDirty}
            reloadBatches={reloadBatches}
            onImported={onImported}
            setMessage={setMessage}
          />
      )}
      <section className="content-panel">
        {isSmallScreen && (
          <div className="mobile-workspace-controls">
            <div className="mobile-search-row">
              <div className="search-box">
                <Search size={16} />
                <input
                  value={filters.q}
                  onChange={(event) => setFilters({ ...filters, q: event.target.value })}
                  placeholder={gridHeaderLanguage === "es" ? "Buscar solicitud, solicitante o resumen" : "搜索单号、申请人或摘要"}
                />
              </div>
              <button
                className={mobileFiltersOpen ? "ghost-button active-toggle" : "ghost-button"}
                type="button"
                aria-expanded={mobileFiltersOpen}
                onClick={() => setMobileFiltersOpen(true)}
              >
                <SlidersHorizontal size={16} />
                筛选
              </button>
            </div>
            <div className="mobile-view-actions" aria-label="手机显示模式">
              <div className="mobile-view-switcher">
                <button
                  className={showMobileCards ? "active" : ""}
                  type="button"
                  aria-pressed={showMobileCards}
                  onClick={() => setMobileViewOverride("cards")}
                >
                  <LayoutList size={15} />卡片
                </button>
                <button
                  className={!showMobileCards ? "active" : ""}
                  type="button"
                  aria-pressed={!showMobileCards}
                  onClick={() => setMobileViewOverride("table")}
                >
                  <Table2 size={15} />完整表格
                </button>
              </div>
            </div>
            <div className="mobile-quick-filters" aria-label="快捷筛选">
              {[
                ["", t("全部")],
                [GENERAL_MANAGER_EMPTY_FILTER, t("待我审批")],
                ...(canManageBatchOperations ? [["近期付款", t("近期付款", "Pagos recientes")]] : []),
                ...financeStatusFilters.map((status) => [status, status === "已完成" ? t(status, "Completadas") : t(status)]),
              ].map(([value, label]) => (
                <button
                  key={value}
                  className={mobileQuickFilter === value ? "active" : ""}
                  type="button"
                  aria-pressed={mobileQuickFilter === value}
                  onClick={() => applyQuickFilter(value)}
                >
                  {label}
                </button>
              ))}
            </div>
          </div>
        )}
        {showMobileCards && mobileFiltersOpen && (
          <button className="mobile-filter-backdrop" type="button" aria-label="关闭筛选" onClick={() => setMobileFiltersOpen(false)} />
        )}
        <div className={`toolbar workspace-toolbar${showMobileCards ? " mobile-card-filter-panel" : ""}${mobileFiltersOpen ? " open" : ""}`}>
          {showMobileCards && (
            <div className="mobile-filter-panel-head">
              <div><strong>筛选与操作</strong><span>调整完整筛选条件或执行其他操作</span></div>
              <button className="ghost-button" type="button" onClick={() => setMobileFiltersOpen(false)}>关闭</button>
            </div>
          )}
          <div className="workspace-filter-row">
            <div className="search-box desktop-toolbar-search">
              <Search size={16} />
              <input value={filters.q} onChange={(event) => setFilters({ ...filters, q: event.target.value })} placeholder="搜索单号、申请人、摘要、收款方、项目" />
            </div>
            <div className="pending-amount-filter" aria-label="待付金额（折合人民币）区间">
              <span>待付金额</span>
              <input type="number" min="0" step="0.01" value={filters.pending_amount_min} onChange={(event) => setFilters({ ...filters, pending_amount_min: event.target.value })} placeholder="最低" aria-label="最低待付金额" />
              <span>—</span>
              <input type="number" min="0" step="0.01" value={filters.pending_amount_max} onChange={(event) => setFilters({ ...filters, pending_amount_max: event.target.value })} placeholder="最高" aria-label="最高待付金额" />
            </div>
            <select value={filters.finance_review} onChange={(event) => event.target.value === "近期付款"
              ? applyQuickFilter(event.target.value) : setFilters({ ...filters, finance_review: event.target.value })} aria-label="财务审批">
              <option value="">全部财务审批</option>
              {canManageBatchOperations && <option value="近期付款">{t("近期付款", "Pagos recientes")}</option>}
              {financeStatusFilters.map((option) => <option key={option} value={option}>{option}</option>)}
            </select>
            <select value={filters.general_manager_approval} onChange={(event) => setFilters({ ...filters, general_manager_approval: event.target.value })} aria-label="总经理审批">
              <option value="">全部总经理审批</option>
              <option value={GENERAL_MANAGER_EMPTY_FILTER}>未选择</option>
              {generalManagerApprovalFilterOptions.map((option) => <option key={option} value={option}>{option}</option>)}
            </select>
            {!showMobileCards && (
              <button className={advancedFiltersOpen ? "ghost-button active-toggle" : "ghost-button"} type="button" aria-expanded={advancedFiltersOpen} onClick={() => setAdvancedFiltersOpen((open) => !open)}>
                <SlidersHorizontal size={16} />
                更多筛选
              </button>
            )}
          </div>
          {(advancedFiltersOpen || showMobileCards) && (
            <div className="workspace-advanced-filter-row">
              <input value={filters.payment_account} onChange={(event) => setFilters({ ...filters, payment_account: event.target.value })} placeholder="付款账户" />
              <input value={filters.invoice_status} onChange={(event) => setFilters({ ...filters, invoice_status: event.target.value })} placeholder="开票情况" />
              <select value={filters.execution_region} onChange={(event) => setFilters({ ...filters, execution_region: event.target.value })} aria-label={gridHeaderLanguage === "es" ? "Región de ejecución" : "执行地区"}>
                <option value="">{gridHeaderLanguage === "es" ? "Todas las regiones" : "全部地区"}</option>
                <option value="china">{gridHeaderLanguage === "es" ? "China" : "中国"}</option>
                <option value="mexico">{gridHeaderLanguage === "es" ? "México" : "墨西哥"}</option>
              </select>
              {user.role !== "business" && (
                <select value={filters.dingtalk_lifecycle} onChange={(event) => setFilters({ ...filters, dingtalk_lifecycle: event.target.value })} aria-label="钉钉流程范围" disabled={hasUnsavedChanges || editorDirty} title={hasUnsavedChanges || editorDirty ? "请先保存或放弃未保存修改" : "当前流程包含拒绝付款，也可单独查看已终止或已拒绝的流程"}>
                  <option value="active">当前流程（含拒绝付款）</option>
                  <option value="inactive">已终止/已拒绝</option>
                  <option value="all">全部流程</option>
                </select>
              )}
              <button className="ghost-button" onClick={() => { setMessage("筛选已应用"); setMobileFiltersOpen(false); }} onKeyDown={(event) => activateButtonByKeyboard(event, () => { setMessage("筛选已应用"); setMobileFiltersOpen(false); })}>
                <Filter size={16} />应用筛选
              </button>
            </div>
          )}
          <div className="workspace-action-row">
            <button className="ghost-button" type="button" onClick={exportCurrentResults} onKeyDown={(event) => activateButtonByKeyboard(event, exportCurrentResults)} disabled={hasUnsavedChanges || editorDirty || visibleActiveRows.length === 0} title={hasUnsavedChanges || editorDirty ? "请先保存或放弃未保存修改" : hasActiveExportFilter ? `导出当前筛选的 ${visibleActiveRows.length} 条记录` : `导出全部 ${visibleActiveRows.length} 条记录`}>
              <Download size={16} />{hasActiveExportFilter ? "导出筛选结果" : "导出全部"}
            </button>
            <button className="ghost-button" type="button" onClick={() => setColumnSettingsOpen(true)}>
              <SlidersHorizontal size={16} />列设置
            </button>
            {canCreateRequests && (
              <button className="ghost-button" type="button" onClick={addBlankRow} onKeyDown={(event) => activateButtonByKeyboard(event, addBlankRow)}>
                <Plus size={16} />插入空行
              </button>
            )}
            <button
              className={wrapText ? "ghost-button active-toggle" : "ghost-button"}
              type="button"
              onClick={() => setWrapText(!wrapText)}
              onKeyDown={(event) => activateButtonByKeyboard(event, () => setWrapText(!wrapText))}
              aria-pressed={wrapText}
            >
              <AlignLeft size={16} />{wrapText ? "取消换行" : "换行"}
            </button>
            {canCreateRequests && (
              <button className="primary-button" onClick={() => openRequestEditor({ ...emptyRequest, source_sheet: defaultSourceSheet, workbench_sheet: defaultWorkbenchSheet })} onKeyDown={(event) => activateButtonByKeyboard(event, () => openRequestEditor({ ...emptyRequest, source_sheet: defaultSourceSheet, workbench_sheet: defaultWorkbenchSheet }))}>
                <Plus size={16} />新增请款
              </button>
            )}
            {hasUnsavedChanges && (
              <button className="primary-button" onClick={saveGridChanges} onKeyDown={(event) => activateButtonByKeyboard(event, saveGridChanges)}>
                <Save size={16} />保存更改
              </button>
            )}
            {(hasUnsavedChanges || editorDirty) && (
              <button className="ghost-button" onClick={discardUnsavedChanges} onKeyDown={(event) => activateButtonByKeyboard(event, discardUnsavedChanges)}>
                <Undo2 size={16} />放弃修改
              </button>
            )}
          </div>
        </div>
        <div className="filtered-summary-bar" aria-label="当前筛选结果">
          <div className="filtered-summary-count">
            <span>当前筛选</span>
            <strong>{language === "es" ? `${visibleTotals.count} registro(s)` : `${visibleTotals.count} 条`}</strong>
          </div>
          {showFilteredAmounts && <div className="filtered-summary-amounts">
            <span>折合人民币应付 <strong>{formatMoney(visibleTotals.amount)}</strong></span>
            <span>已付 <strong>{formatMoney(visibleTotals.paidAmount)}</strong></span>
            <span>待付 <strong>{formatMoney(visibleTotals.pendingAmount)}</strong></span>
          </div>}
          {showFilteredAmounts && <div className="currency-subtotals" aria-label="各币种小计">
            {visibleCurrencyTotals.map((subtotal) => (
              <div className={`currency-detail-row currency-${subtotal.currency.toLowerCase()}`} key={subtotal.currency}>
                <strong className="currency-code">{subtotal.currency}</strong>
                <span>{language === "es" ? `A pagar ${formatMoney(subtotal.amount, subtotal.currency)} / Pendiente ${formatMoney(subtotal.pending_amount, subtotal.currency)}` : `应付 ${formatMoney(subtotal.amount, subtotal.currency)} / 待付 ${formatMoney(subtotal.pending_amount, subtotal.currency)}`}</span>
              </div>
            ))}
          </div>}
          <div className="filtered-summary-statuses">
            {canManageBatchOperations && <button className={`summary-status${filters.finance_review === "近期付款" ? " active" : ""}`}
              type="button" aria-pressed={filters.finance_review === "近期付款"}
              title={t("近 7 天登记、还没核对的付款", "Pagos registrados en los últimos 7 días pendientes de revisión")}
              onClick={() => applyQuickFilter(filters.finance_review === "近期付款" ? "" : "近期付款")}>
              {t(`近期付款 ${recentPaymentCount} 单`, `Pagos recientes ${recentPaymentCount}`)}
            </button>}
            <button className={`summary-status paid${filters.finance_review === "已付款" ? " active" : ""}`} type="button" onClick={() => setFilters({ ...filters, finance_review: filters.finance_review === "已付款" ? "" : "已付款" })}>{language === "es" ? `Pagado ${financeReviewCounts.paid}` : `已付款 ${financeReviewCounts.paid} 单`}</button>
            <button className={`summary-status partial${filters.finance_review === "部分付款" ? " active" : ""}`} type="button" onClick={() => setFilters({ ...filters, finance_review: filters.finance_review === "部分付款" ? "" : "部分付款" })}>{language === "es" ? `Pago parcial ${financeReviewCounts.partial}` : `部分付款 ${financeReviewCounts.partial} 单`}</button>
            <button className={`summary-status unpaid${filters.finance_review === "未付款" ? " active" : ""}`} type="button" onClick={() => setFilters({ ...filters, finance_review: filters.finance_review === "未付款" ? "" : "未付款" })}>{language === "es" ? `No pagado ${financeReviewCounts.unpaid}` : `未付款 ${financeReviewCounts.unpaid} 单`}</button>
            <button className={`summary-status review${filters.finance_review === "付款待核对" ? " active" : ""}`} type="button" onClick={() => setFilters({ ...filters, finance_review: filters.finance_review === "付款待核对" ? "" : "付款待核对" })}>{language === "es" ? `Pago pendiente de revisión ${financeReviewCounts.review}` : `付款待核对 ${financeReviewCounts.review} 单`}</button>
            <button className={`summary-status refused${filters.finance_review === "拒绝付款" ? " active" : ""}`} type="button" onClick={() => setFilters({ ...filters, finance_review: filters.finance_review === "拒绝付款" ? "" : "拒绝付款" })}>{language === "es" ? `Pago rechazado ${financeReviewCounts.refused}` : `拒绝付款 ${financeReviewCounts.refused} 单`}</button>
            <button className={`summary-status paid${filters.finance_review === "已完成" ? " active" : ""}`} type="button" onClick={() => setFilters({ ...filters, finance_review: filters.finance_review === "已完成" ? "" : "已完成" })}>{language === "es" ? `Completadas ${financeReviewCounts.completed}` : `已完成 ${financeReviewCounts.completed} 单`}</button>
          </div>
        </div>
        <div className="sheet-tabs" role="tablist" aria-label="Sheet 分页">
          {sheetTabs.map((tab) => (
            editingSheet?.key === tab.key ? (
              <div key={tab.key} className="sheet-tab active editing" role="tab" aria-selected="true">
                <input
                  autoFocus
                  value={editingSheet.value}
                  onChange={(event) => setEditingSheet({ ...editingSheet, value: event.target.value })}
                  onBlur={() => void commitRenameSheet()}
                  onKeyDown={handleSheetRenameKeyDown}
                  aria-label="Sheet 名称"
                />
                <small>{tab.count}</small>
                {tab.pendingDelete && <em>待删</em>}
              </div>
            ) : (
              <button
                key={tab.key}
                className={[
                  activeSheet === tab.key ? "sheet-tab active" : "sheet-tab",
                  tab.pendingDelete ? "pending-delete" : "",
                  draggedSheet === tab.key ? "dragging" : "",
                  sheetDropTarget?.key === tab.key ? `drag-over-${sheetDropTarget.position}` : "",
                ].filter(Boolean).join(" ")}
                onPointerDown={() => setActiveSheet(tab.key)}
                onClick={() => setActiveSheet(tab.key)}
                onFocus={() => setActiveSheet(tab.key)}
                onDoubleClick={() => canManageSheets && beginRenameSheet(tab.key)}
                onKeyDown={(event) => activateButtonByKeyboard(event, () => setActiveSheet(tab.key))}
                draggable={canReorderSheets && tab.key !== ALL_SHEET}
                onDragStart={(event) => handleSheetDragStart(event, tab.key)}
                onDragOver={(event) => handleSheetDragOver(event, tab.key)}
                onDrop={(event) => handleSheetDrop(event, tab.key)}
                onDragEnd={handleSheetDragEnd}
                role="tab"
                aria-selected={activeSheet === tab.key}
                aria-grabbed={draggedSheet === tab.key}
                type="button"
                title={tab.key === ALL_SHEET ? "全部 Sheet" : canReorderSheets ? "拖拽调整顺序，双击重命名" : hasUnsavedChanges ? "请先保存当前修改，再调整顺序" : "双击重命名"}
              >
                <span>{tab.label}</span>
                <small>{tab.count}</small>
                {tab.pendingDelete && <em>待删</em>}
              </button>
            )
          ))}
          {newSheetName !== null ? (
            <div className="sheet-tab active editing sheet-create" role="tab" aria-selected="true">
              <input
                autoFocus
                value={newSheetName}
                onChange={(event) => setNewSheetName(event.target.value)}
                onBlur={() => void commitCreateSheet()}
                onKeyDown={handleCreateSheetKeyDown}
                aria-label="新增 Sheet 名称"
              />
              <small>0</small>
            </div>
          ) : (
            canManageSheets && canEditGrid && (
              <button
                className="sheet-tab add-sheet-tab"
                onClick={beginCreateSheet}
                onKeyDown={(event) => activateButtonByKeyboard(event, beginCreateSheet)}
                type="button"
                title="新增 Sheet"
              >
                <Plus size={15} />
                <span>Sheet</span>
              </button>
            )
          )}
        </div>
        {activeSheet !== ALL_SHEET && canManageSheets && canEditGrid && (
          <div className="sheet-actionbar">
            <span>
              当前 Sheet：{activeSheet}
              {activeSheetPendingDeleteCount > 0 && `，${activeSheetPendingDeleteCount} 行待删除`}
            </span>
            <button className="ghost-button danger-button" type="button" onClick={markDeleteActiveSheet} disabled={!canDeleteActiveSheet}>
              <Trash2 size={16} />
              删除当前 Sheet
            </button>
            <button className="ghost-button" type="button" onClick={restoreActiveSheetDelete} disabled={!canRestoreActiveSheetDelete}>
              <RefreshCcw size={16} />
              撤回删除
            </button>
          </div>
        )}
        {hasUnsavedChanges && (
          <div className="dirty-banner">
            有 {dirtyCells.size} 个修改待保存单元格、{deletedLocalIds.size} 行待删除
            {deletedSheetNames.size > 0 && `、${deletedSheetNames.size} 个 Sheet 待删除`}
            {selectedBatch.status === "archived" && <input value={reason} onChange={(event) => setReason(event.target.value)} placeholder="归档更正原因" />}
          </div>
        )}
        {selectedRows.length > 0 && (
          <div className="bulk-bar">
            <span>已选 {selectedRows.length} 条</span>
            {canManageSheets && canEditGrid && (
              <div className="bulk-move-controls">
                <select
                  value={bulkMoveTargetSheet}
                  onChange={(event) => setBulkMoveTargetSheet(event.target.value)}
                  aria-label="选择目标 Sheet"
                >
                  <option value="">选择目标 Sheet</option>
                  {sheetTabs
                    .filter((tab) => tab.key !== ALL_SHEET && !tab.pendingDelete)
                    .map((tab) => (
                      <option key={tab.key} value={tab.key}>
                        {tab.label}（{tab.count} 条）
                      </option>
                    ))}
                </select>
                <button className="ghost-button" type="button" onClick={markMoveSelected} disabled={!bulkMoveTargetSheet}>
                  <ArrowRight size={16} />
                  移动所选行
                </button>
              </div>
            )}
            <button className="ghost-button" onClick={markDeleteSelected} disabled={!canEditGrid}>
              <Trash2 size={16} />
              删除所选行
            </button>
          </div>
        )}
        {showMobileCards ? (
          <MobileRequestCardList
            rows={visibleActiveRows}
            user={user}
            headerLanguage={gridHeaderLanguage}
            attachmentCounts={attachmentCounts}
            onOpen={(request, tab) => openRequestEditor(request, tab)}
          />
        ) : (
          <EditablePaymentGrid
            rows={visibleRows}
            onRowsChange={mergeVisibleRows}
            dirtyCells={dirtyCells}
            setDirtyCells={setDirtyCells}
            deletedLocalIds={deletedLocalIds}
            selectedRows={selectedRows}
            setSelectedRows={setSelectedRows}
            readOnly={!canEditGrid}
            permissionPreview={Boolean(user.permission_preview)}
            canEditField={(field) => canEditGrid && canEditRequestField(user.role, field) && (user.role !== "business" || field !== "source_sheet")}
            onEdit={openRequestEditor}
            onSave={saveGridChanges}
            defaultSourceSheet={defaultSourceSheet}
            defaultWorkbenchSheet={defaultWorkbenchSheet}
            wrapText={wrapText}
            headerLanguage={gridHeaderLanguage}
            onCurrencyChange={requestCurrencyConversion}
            columns={visibleGridColumns}
            attachmentCounts={attachmentCounts}
          />
        )}
      </section>
      {batchCreation && (
        <BatchCreationDialog
          sourceBatches={batchCreation === "rollover" ? batches : undefined}
          selectedBatch={selectedBatch}
          onArchive={batchCreation === "rollover" && canArchiveBatch && selectedBatch.status === "draft" ? archiveCurrentBatch : undefined}
          archiveDisabled={hasUnsavedChanges || editorDirty}
          onClose={() => setBatchCreation(null)}
          onCreated={finishBatchCreation}
        />
      )}
      {editing && (
        <RequestEditor
          key={editing.id ? `request-${editing.id}` : "request-new"}
          batch={selectedBatch}
          user={user}
          request={editing}
          reviewRecord={gridRows.find((row) => row.id === editing.id) || editing}
          onReviewChanged={user.permission_preview || user.role === "business" ? undefined : refreshReviewedRequest}
          onRecentPaymentReviewed={canManageBatchOperations ? (id) => {
            setGridRows((rows) => rows.map((row) => row.id === id ? { ...row, recent_payment_review_pending: false } : row));
            setMessage(t("付款核对已确认", "Revisión del pago confirmada"));
          } : undefined}
          initialTab={editorInitialTab}
          confirmationOpen={Boolean(pendingEditorNavigation)}
          reason={reason}
          setReason={setReason}
          onCancel={closeRequestEditor}
          onSave={saveRequest}
          onReloadRequest={reloadEditingRequest}
          onDraftChange={setEditorDraft}
          onDirtyChange={setEditorDirty}
          onAttachmentsChanged={refreshAttachmentCounts}
          onPaymentsChanged={async (updatedRequest) => {
            setEditing(updatedRequest);
            await loadRequests();
            await reloadBatches();
          }}
          canEditAttachments={canEditGrid}
          canEditField={(field) => canEditGrid && canEditRequestField(user.role, field) && (user.role !== "business" || field !== "source_sheet")}
          onCurrencyChange={requestCurrencyConversion}
        />
      )}
      {currencyConversion && selectedBatch && (
        <CurrencyConversionDialog
          batch={selectedBatch}
          request={currencyConversion.request}
          targetCurrency={currencyConversion.target}
          reason={reason}
          language={gridHeaderLanguage}
          onClose={() => setCurrencyConversion(null)}
          onApplied={currencyConversionApplied}
          onConflict={async () => {
            const latest = await reloadEditingRequest(currencyConversion.request.id);
            if (latest) {
              setCurrencyConversion((current) => current ? { ...current, request: latest } : current);
            }
            return latest;
          }}
        />
      )}
      {columnSettingsOpen && (
        <ColumnSettingsDialog
          preference={gridPreference}
          language={gridHeaderLanguage}
          onClose={() => setColumnSettingsOpen(false)}
          onSaved={(preference) => {
            setGridPreference(preference);
            setColumnSettingsOpen(false);
            setMessage(gridHeaderLanguage === "es" ? "Configuración de columnas guardada" : "列设置已保存");
          }}
        />
      )}
      {historicalCurrencyOpen && selectedBatch && (
        <HistoricalCurrencyRestoreDialog
          batch={selectedBatch}
          onClose={() => setHistoricalCurrencyOpen(false)}
          onApplied={async (count) => {
            setHistoricalCurrencyOpen(false);
            await loadRequests();
            await reloadBatches();
            setMessage(`已恢复 ${count} 条历史币种记录`);
          }}
        />
      )}
      {pendingEditorNavigation && (
        <Modal
          title={pendingEditorNavigation.kind === "close" ? "关闭编辑请款" : "切换请款记录"}
          onClose={() => setPendingEditorNavigation(null)}
        >
          <p className="editor-navigation-message">
            当前请款有未保存修改，请选择如何处理。
          </p>
          <div className="editor-navigation-actions">
            <button className="ghost-button" type="button" onClick={() => setPendingEditorNavigation(null)} disabled={editorNavigationBusy}>
              返回编辑
            </button>
            <button className="danger-button" type="button" onClick={discardBeforeEditorNavigation} disabled={editorNavigationBusy}>
              {pendingEditorNavigation.kind === "close" ? "放弃并关闭" : "放弃并切换"}
            </button>
            <button className="primary-button" type="button" onClick={saveBeforeEditorNavigation} disabled={editorNavigationBusy}>
              <Save size={16} />
              {editorNavigationBusy
                ? "保存中"
                : pendingEditorNavigation.kind === "close" ? "保存并关闭" : "保存并切换"}
            </button>
          </div>
        </Modal>
      )}
    </div>
  );
}

function BatchCreationDialog({
  sourceBatches,
  selectedBatch,
  onArchive,
  archiveDisabled = false,
  onClose,
  onCreated,
}: {
  sourceBatches?: Batch[];
  selectedBatch?: Batch;
  onArchive?: () => Promise<void>;
  archiveDisabled?: boolean;
  onClose: () => void;
  onCreated: (batch: Batch, message: string) => Promise<void>;
}) {
  const { t } = useLanguage();
  const [fromPrevious, setFromPrevious] = useState(Boolean(sourceBatches));
  const [sourceBatchId, setSourceBatchId] = useState(selectedBatch?.id ?? sourceBatches?.[0]?.id ?? "");
  const [startDate, setStartDate] = useState("");
  const [endDate, setEndDate] = useState("");
  const [customName, setCustomName] = useState<string | null>(null);
  const [pending, setPending] = useState<RolloverCopyMode | "blank" | "archive" | null>(null);
  const [error, setError] = useState("");
  const sourceBatch = sourceBatches?.find((batch) => batch.id === sourceBatchId);
  const generatedName = formatBatchName(startDate, endDate);
  const name = customName ?? generatedName;
  const invalidDateRange = isInvalidDateRange(startDate, endDate);
  const busy = pending !== null;
  const canCreate = Boolean(startDate && endDate && name.trim() && !invalidDateRange && !busy && (!fromPrevious || sourceBatch));

  async function create(copyMode?: RolloverCopyMode) {
    if (!canCreate) return;
    setPending(copyMode ?? "blank");
    setError("");
    const payload = { name, start_date: startDate, end_date: endDate };
    try {
      if (!copyMode) {
        const { batch } = await api.createBatch(payload);
        await onCreated(batch, t("批次已创建", "Lote creado"));
        return;
      }
      if (!sourceBatch) throw new Error(t("请选择来源批次", "Seleccione el lote de origen"));
      const result = await api.rolloverBatch(sourceBatch.id, {
        ...payload,
        copy_mode: copyMode,
        expected_batch_version: sourceBatch.version,
      });
      let message = copyMode === "all"
        ? t(`已生成本周草稿，复制 ${result.copied_count} 条记录`, `Borrador semanal creado con ${result.copied_count} registros`)
        : t(`已生成本周草稿，复制 ${result.copied_count} 条未完成记录`, `Borrador semanal creado con ${result.copied_count} registros pendientes`);
      const heldCount = result.skipped_payment_review_rows ?? 0;
      if (heldCount > 0) message += t(`。另有 ${heldCount} 条付款待核对，保留在原批次`, `. Se conservaron en el lote original ${heldCount} solicitudes con pagos pendientes de revisión`);
      const localStatusNote = t("。钉钉暂时无法连接，已按本地审批状态结转。", ". DingTalk no está disponible. Se usaron los estados de aprobación locales.");
      await onCreated(result.batch, result.workflow_check_unavailable ? message + localStatusNote : message);
    } catch (cause) {
      setError((cause as Error).message);
    } finally {
      setPending(null);
    }
  }

  async function archive() {
    if (!onArchive || !selectedBatch || archiveDisabled || busy) return;
    if (!window.confirm(t(`确认归档批次「${selectedBatch.name}」？`, `¿Archivar el lote «${selectedBatch.name}»?`))) return;
    setPending("archive");
    setError("");
    try {
      await onArchive();
    } catch (cause) {
      setError((cause as Error).message);
    } finally {
      setPending(null);
    }
  }

  function selectCreationMode(copyFromSource: boolean) {
    setFromPrevious(copyFromSource);
    setError("");
  }

  return (
    <Modal title={sourceBatches ? t("归档并新建申请单") : t("新建批次")} onClose={onClose} closeDisabled={busy}>
      {onArchive && selectedBatch && (
        <div className="batch-creation-archive">
          <small>{t("当前批次", "Lote actual")} <strong>{selectedBatch.name}</strong></small>
          <button
            className="ghost-button"
            type="button"
            onClick={archive}
            disabled={archiveDisabled || busy}
            title={archiveDisabled ? t("请先保存表格更改，再修改批次状态", "Guarde los cambios del lote antes de archivarlo") : undefined}
          >
            <Archive size={15} />
            {pending === "archive" ? t("归档中", "Archivando") : t("归档当前批次", "Archivar lote actual")}
          </button>
        </div>
      )}
      <form className="create-box batch-creation-form" onSubmit={(event) => {
        event.preventDefault();
        void create(fromPrevious ? "unfinished" : undefined);
      }}>
        {sourceBatches && (
          <fieldset className="batch-creation-options" disabled={busy}>
            <legend>{t("新建方式", "Modo de creación")}</legend>
            <label className="batch-creation-option">
              <input type="radio" name="batch-creation-mode" checked={fromPrevious} onChange={() => selectCreationMode(true)} autoFocus />
              <span>
                <strong>{t("从上周生成本周", "Generar desde la semana anterior")}</strong>
                <small>{t("选取来源批次，复制未完成项或全部可结转记录。", "Elija un lote de origen y copie las solicitudes pendientes o todas las que se puedan trasladar.")}</small>
              </span>
            </label>
            <label className="batch-creation-option">
              <input type="radio" name="batch-creation-mode" checked={!fromPrevious} onChange={() => selectCreationMode(false)} />
              <span>
                <strong>{t("新建空白申请单", "Crear un lote en blanco")}</strong>
                <small>{t("从空白批次开始，可手动录入或导入。", "Empiece con un lote vacío para capturar o importar nuevas solicitudes.")}</small>
              </span>
            </label>
          </fieldset>
        )}
        {fromPrevious && sourceBatches && (
          <label>
            {t("来源批次", "Lote de origen")}
            <select value={sourceBatch?.id ?? ""} onChange={(event) => setSourceBatchId(Number(event.target.value))} disabled={busy}>
              <option value="" disabled>{t("请选择来源批次", "Seleccione el lote de origen")}</option>
              {sourceBatches.map((batch) => (
                <option key={batch.id} value={batch.id}>
                  {batch.name}{batch.id === selectedBatch?.id ? t("（当前）", " (actual)") : ""} · {batch.status === "archived" ? t("已归档", "Archivado") : t("草稿", "Borrador")} · {t(`${batch.request_count || 0} 条`, `${batch.request_count || 0} registros`)}
                </option>
              ))}
            </select>
          </label>
        )}
        <div className="date-row">
          <label>
            {t("开始日期", "Fecha inicial")}
            <input type="date" value={startDate} onChange={(event) => setStartDate(event.currentTarget.value)} disabled={busy} autoFocus={!sourceBatches} />
          </label>
          <label>
            {t("结束日期", "Fecha final")}
            <input type="date" value={endDate} onChange={(event) => setEndDate(event.currentTarget.value)} disabled={busy} />
          </label>
        </div>
        {invalidDateRange && <p className="error-text">{t("结束日期不能早于开始日期", "La fecha final no puede ser anterior a la inicial")}</p>}
        <label>
          {t("批次名称", "Nombre del lote")}
          <input
            value={name}
            onChange={(event) => setCustomName(event.target.value)}
            placeholder={t("选择日期后自动生成批次名称", "El nombre se genera al elegir las fechas")}
            disabled={busy}
          />
        </label>
        {customName !== null && generatedName && (
          <button className="ghost-button" onClick={() => setCustomName(null)} type="button" disabled={busy}>
            <RefreshCcw size={16} />
            {t("按日期重新生成", "Restablecer nombre por fechas")}
          </button>
        )}
        {error && <p className="error-text" role="alert">{error}</p>}
        {fromPrevious ? (
          <>
            <div className="rollover-actions">
              <button className="primary-button" type="submit" disabled={!canCreate}>
                <Archive size={16} />
                {pending === "unfinished" ? t("复制中", "Copiando") : t("复制未完成项", "Copiar pendientes")}
              </button>
              <button className="ghost-button" type="button" onClick={() => void create("all")} disabled={!canCreate}>
                <Archive size={16} />
                {pending === "all" ? t("复制中", "Copiando") : t("复制全部", "Copiar todo")}
              </button>
            </div>
            <p className="form-hint">{t("拒绝付款已完成处理，两种复制方式均不结转到下一周。")}</p>
          </>
        ) : (
          <button className="primary-button" type="submit" disabled={!canCreate}>
            <Plus size={16} />
            {pending === "blank" ? t("创建中", "Creando") : sourceBatches ? t("创建空白批次", "Crear lote en blanco") : t("创建", "Crear")}
          </button>
        )}
      </form>
    </Modal>
  );
}

function ColumnSettingsDialog({
  preference,
  language,
  onClose,
  onSaved,
}: {
  preference: RequestGridPreference;
  language: GridHeaderLanguage;
  onClose: () => void;
  onSaved: (preference: RequestGridPreference) => void;
}) {
  const [order, setOrder] = useState<string[]>(workbenchGridColumnOrder(preference.order));
  const [hidden, setHidden] = useState<Set<string>>(new Set(preference.hidden.filter((key) => key !== "expected_payment_account")));
  const [dragged, setDragged] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const columnByKey = useMemo(() => new Map(gridColumns.map((column) => [String(column.key), column])), []);

  function move(key: string, offset: number) {
    if (key === "expected_payment_account") return;
    const index = order.indexOf(key);
    const target = index + offset;
    if (index < 0 || target < 0 || target >= order.length) return;
    const next = [...order];
    [next[index], next[target]] = [next[target], next[index]];
    setOrder(workbenchGridColumnOrder(next));
  }

  function dropBefore(target: string) {
    if (!dragged || dragged === target) return;
    const next = order.filter((key) => key !== dragged);
    next.splice(next.indexOf(target), 0, dragged);
    setOrder(workbenchGridColumnOrder(next));
    setDragged(null);
  }

  function toggle(key: string, visible: boolean) {
    if (key === "expected_payment_account") return;
    const next = new Set(hidden);
    if (visible) next.delete(key);
    else if (order.length - next.size > 1) next.add(key);
    setHidden(next);
  }

  function reset() {
    const next = defaultGridPreference();
    setOrder(workbenchGridColumnOrder(next.order));
    setHidden(new Set(next.hidden));
  }

  async function save() {
    if (saving) return;
    setSaving(true);
    setError("");
    try {
      const result = await api.updateRequestGridPreference({ order, hidden: order.filter((key) => hidden.has(key)) });
      onSaved(result.preference);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setSaving(false);
    }
  }

  const es = language === "es";
  return (
    <Modal title={es ? "Configurar columnas" : "列设置"} onClose={saving ? () => undefined : onClose} className="column-settings-modal">
      <p className="form-hint">
        {es
          ? "El estado de pago y la cuenta de pago prevista se mantienen a la izquierda; los adjuntos a la derecha. Arrastre las demás columnas para ordenarlas."
          : "付款状态和预计支付账户保持在左侧，附件固定在右侧；其余列可拖拽排序或隐藏。"}
      </p>
      <div className="column-settings-fixed">
        <span>{es ? "Fija: Estado de pago" : "固定：付款状态"}</span>
        <span>{es ? "Fija: Adjuntos" : "固定：附件"}</span>
      </div>
      <div className="column-settings-list">
        {order.map((key, index) => {
          const column = columnByKey.get(key);
          if (!column) return null;
          const visible = workbenchGridColumnVisible(key, hidden);
          const fixed = key === "expected_payment_account";
          return (
            <div
              className={`column-setting-row${dragged === key ? " dragging" : ""}`}
              key={key}
              draggable={!fixed}
              onDragStart={() => setDragged(key)}
              onDragOver={(event) => event.preventDefault()}
              onDrop={() => dropBefore(key)}
              onDragEnd={() => setDragged(null)}
            >
              <span className="column-drag-handle" aria-hidden="true">⋮⋮</span>
              <label>
                <input type="checkbox" checked={visible} disabled={fixed} onChange={(event) => toggle(key, event.target.checked)} />
                <span>{es ? column.labelEs : column.labelZh}</span>
              </label>
              <div className="column-order-buttons">
                <button type="button" className="icon-button" disabled={fixed || index === 0} onClick={() => move(key, -1)} aria-label={es ? "Subir" : "上移"}>↑</button>
                <button type="button" className="icon-button" disabled={fixed || index === order.length - 1} onClick={() => move(key, 1)} aria-label={es ? "Bajar" : "下移"}>↓</button>
              </div>
            </div>
          );
        })}
      </div>
      {error && <p className="error-text" role="alert">{error}</p>}
      <div className="modal-actions">
        <button className="ghost-button" type="button" onClick={reset} disabled={saving}>{es ? "Restablecer" : "恢复默认"}</button>
        <button className="ghost-button" type="button" onClick={onClose} disabled={saving}>{es ? "Cancelar" : "取消"}</button>
        <button className="primary-button" type="button" onClick={save} disabled={saving}><Save size={16} />{saving ? (es ? "Guardando" : "保存中") : (es ? "Guardar" : "保存")}</button>
      </div>
    </Modal>
  );
}

function CurrencyConversionDialog({
  batch,
  request,
  targetCurrency,
  reason,
  language,
  onClose,
  onApplied,
  onConflict,
}: {
  batch: Batch;
  request: PaymentRequest;
  targetCurrency: CurrencyCode;
  reason: string;
  language: GridHeaderLanguage;
  onClose: () => void;
  onApplied: (request: PaymentRequest) => Promise<void> | void;
  onConflict?: () => Promise<PaymentRequest | undefined>;
}) {
  const [mode, setMode] = useState<"convert" | "correct">("convert");
  const [rateDate, setRateDate] = useState(localIsoDate(new Date()));
  const [preview, setPreview] = useState<CurrencyConversionPreview | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const [applying, setApplying] = useState(false);
  const maxDate = localIsoDate(new Date());

  useEffect(() => {
    let active = true;
    setLoading(true);
    setError("");
    setPreview(null);
    api.previewCurrencyConversion(batch.id, request.id, {
      target_currency: targetCurrency,
      rate_date: rateDate,
      mode,
      reason,
      expected_version: request.version,
      expected_updated_at: request.updated_at,
    })
      .then((result) => active && setPreview(result.preview))
      .catch((err) => active && setError(writeErrorMessage(err)))
      .finally(() => active && setLoading(false));
    return () => { active = false; };
  }, [batch.id, mode, rateDate, reason, request.id, request.updated_at, request.version, targetCurrency]);

  async function applyConversion() {
    if (!preview || applying) return;
    setApplying(true);
    setError("");
    try {
      const result = await api.applyCurrencyConversion(batch.id, request.id, {
        target_currency: targetCurrency,
        rate_date: rateDate,
        mode,
        reason,
        expected_version: preview.request_version || request.version,
        expected_updated_at: request.updated_at,
      });
      await onApplied(result.request);
    } catch (err) {
      if (isApiError(err, "VERSION_CONFLICT")) {
        const latest = await onConflict?.();
        setPreview(null);
        setError(`${writeErrorMessage(err)}${latest ? "；已刷新最新金额和版本，请重新确认" : ""}`);
      } else {
        setError(writeErrorMessage(err));
      }
    } finally {
      setApplying(false);
    }
  }

  const es = language === "es";
  return (
    <Modal title={es ? "Confirmar cambio de moneda" : "确认币种处理"} onClose={applying ? () => undefined : onClose} className="currency-conversion-modal">
      <div className="currency-conversion-route">
        <strong>{currencyLabel(request.currency)}</strong><ArrowRight size={18} /><strong>{currencyLabel(targetCurrency)}</strong>
      </div>
      <div className="currency-mode-options" role="radiogroup" aria-label={es ? "Modo de cambio" : "币种处理方式"}>
        <label className={mode === "convert" ? "selected" : ""}>
          <input type="radio" name="currency-mode" value="convert" checked={mode === "convert"} onChange={() => setMode("convert")} disabled={applying} />
          <span><strong>{es ? "Convertir por tipo de cambio" : "按汇率换算"}</strong><small>{es ? "El valor equivalente en CNY no cambia." : "人民币基准价值不变，金额按汇率换算。"}</small></span>
        </label>
        <label className={mode === "correct" ? "selected" : ""}>
          <input type="radio" name="currency-mode" value="correct" checked={mode === "correct"} onChange={() => setMode("correct")} disabled={applying} />
          <span><strong>{es ? "Corregir moneda sin cambiar el importe" : "金额不变，仅更正币种"}</strong><small>{es ? "25.000 CNY pasa a 25.000 USD; cambia el equivalente en CNY." : "例如 25,000 CNY 更正为 25,000 USD，人民币折算值随之变化。"}</small></span>
        </label>
      </div>
      <label className="currency-rate-date">
        {es ? "Fecha del tipo de cambio" : "汇率日期"}
        <input type="date" value={rateDate} max={maxDate} onChange={(event) => setRateDate(event.target.value)} disabled={applying} />
      </label>
      {loading && <div className="editor-info-banner">{es ? "Consultando el tipo de cambio…" : "正在读取汇率…"}</div>}
      {error && <p className="error-text" role="alert">{error}</p>}
      {preview && (
        <>
          <div className="currency-rate-summary">
            <div><span>{es ? "Tipo de cambio original" : "原币汇率"}</span><strong>1 {preview.source_currency} = ¥{Number(preview.source_rate || 1).toFixed(6)}</strong></div>
            <div><span>{es ? "Tipo de cambio destino" : "目标币汇率"}</span><strong>1 {preview.target_currency} = ¥{Number(preview.target_rate).toFixed(6)}</strong></div>
            <div><span>{es ? "Fecha seleccionada" : "选择日期"}</span><strong>{preview.requested_rate_date}</strong></div>
            <div><span>{es ? "Fecha aplicada" : "实际命中日期"}</span><strong>{preview.actual_rate_date}{preview.used_previous_rate ? (es ? " (fecha anterior más cercana)" : "（使用此前最近汇率）") : ""}</strong></div>
          </div>
          <div className="currency-amount-comparison">
            <div className="currency-comparison-head"><span>{es ? "Concepto" : "项目"}</span><span>{es ? "Antes" : "处理前"}</span><span>{es ? "Después" : "处理后"}</span></div>
            {(["amount", "paid_amount", "pending_amount"] as const).map((field) => (
              <div key={field}>
                <span>{es ? { amount: "A pagar", paid_amount: "Pagado", pending_amount: "Pendiente" }[field] : { amount: "应付", paid_amount: "已付", pending_amount: "待付" }[field]}</span>
                <strong>{formatMoney(preview.before[field], preview.source_currency)}</strong>
                <strong>{formatMoney(preview.after[field], preview.target_currency)}</strong>
              </div>
            ))}
          </div>
          <p className="currency-anchor-note">
            {mode === "convert"
              ? (es ? `El equivalente base se mantiene en ${formatMoney(preview.base_amount_cny)}; se convertirán ${preview.payment_count} pagos.` : `人民币基准金额保持为 ${formatMoney(preview.base_amount_cny)}；将同步换算 ${preview.payment_count} 笔付款明细。`)
              : (es ? `El importe numérico no cambia; el equivalente base pasa de ${formatMoney(preview.before_base_amount_cny)} a ${formatMoney(preview.base_amount_cny)}. Se corregirán ${preview.payment_count} pagos.` : `金额数值不变；人民币折算值将从 ${formatMoney(preview.before_base_amount_cny)} 更新为 ${formatMoney(preview.base_amount_cny)}，并同步更正 ${preview.payment_count} 笔付款明细。`)}
          </p>
        </>
      )}
      <div className="modal-actions">
        <button className="ghost-button" type="button" onClick={onClose} disabled={applying}>{es ? "Cancelar" : "取消"}</button>
        <button className="primary-button" type="button" onClick={applyConversion} disabled={!preview || loading || applying}>
          {applying ? (es ? "Guardando" : "处理中") : (es ? "Confirmar y guardar" : "确认处理并保存")}
        </button>
      </div>
    </Modal>
  );
}

function ForeignAmountCorrectionDialog({
  batch,
  request,
  amount,
  reason,
  language,
  onClose,
  onApplied,
  onConflict,
}: {
  batch: Batch;
  request: PaymentRequest;
  amount: number;
  reason: string;
  language: GridHeaderLanguage;
  onClose: () => void;
  onApplied: (request: PaymentRequest) => Promise<void> | void;
  onConflict?: () => Promise<PaymentRequest | undefined>;
}) {
  const [rateDate, setRateDate] = useState(localIsoDate(new Date()));
  const [preview, setPreview] = useState<ForeignAmountCorrectionPreview | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const [applying, setApplying] = useState(false);
  const maxDate = localIsoDate(new Date());
  const es = language === "es";

  useEffect(() => {
    let active = true;
    setLoading(true);
    setError("");
    setPreview(null);
    api.previewForeignAmountCorrection(batch.id, request.id, {
      amount,
      rate_date: rateDate,
      reason,
      expected_version: request.version,
      expected_updated_at: request.updated_at,
    })
      .then((result) => active && setPreview(result.preview))
      .catch((err) => active && setError(writeErrorMessage(err)))
      .finally(() => active && setLoading(false));
    return () => { active = false; };
  }, [amount, batch.id, rateDate, reason, request.id, request.updated_at, request.version]);

  async function applyCorrection() {
    if (!preview || applying) return;
    setApplying(true);
    setError("");
    try {
      const result = await api.applyForeignAmountCorrection(batch.id, request.id, {
        amount,
        rate_date: rateDate,
        reason,
        expected_version: preview.request_version || request.version,
        expected_updated_at: request.updated_at,
      });
      await onApplied(result.request);
    } catch (err) {
      if (isApiError(err, "VERSION_CONFLICT")) {
        const latest = await onConflict?.();
        setPreview(null);
        setError(`${writeErrorMessage(err)}${latest ? "；已刷新最新金额和版本，请重新确认" : ""}`);
      } else {
        setError(writeErrorMessage(err));
      }
    } finally {
      setApplying(false);
    }
  }

  return (
    <Modal title={es ? "Confirmar corrección del importe" : "确认外币应付金额"} onClose={applying ? () => undefined : onClose} className="currency-conversion-modal">
      <div className="currency-conversion-route">
        <strong>{formatMoney(Number(request.amount || 0), request.currency)}</strong>
        <ArrowRight size={18} />
        <strong>{formatMoney(amount, request.currency)}</strong>
      </div>
      <label className="currency-rate-date">
        {es ? "Fecha del tipo de cambio" : "汇率日期"}
        <input type="date" value={rateDate} max={maxDate} onChange={(event) => setRateDate(event.target.value)} disabled={applying} />
      </label>
      {loading && <div className="editor-info-banner">{es ? "Consultando el tipo de cambio…" : "正在读取汇率…"}</div>}
      {error && <p className="error-text" role="alert">{error}</p>}
      {preview && (
        <>
          <div className="currency-rate-summary">
            <div><span>{es ? "Tipo de cambio" : "采用汇率"}</span><strong>1 {preview.currency} = ¥{Number(preview.rate).toFixed(6)}</strong></div>
            <div><span>{es ? "Fecha seleccionada" : "选择日期"}</span><strong>{preview.requested_rate_date}</strong></div>
            <div><span>{es ? "Fecha aplicada" : "实际命中日期"}</span><strong>{preview.actual_rate_date}{preview.used_previous_rate ? (es ? " (fecha anterior más cercana)" : "（使用此前最近汇率）") : ""}</strong></div>
          </div>
          <div className="currency-amount-comparison">
            <div className="currency-comparison-head"><span>{es ? "Concepto" : "项目"}</span><span>{es ? "Antes" : "修改前"}</span><span>{es ? "Después" : "修改后"}</span></div>
            {(["amount", "paid_amount", "pending_amount"] as const).map((field) => (
              <div key={field}>
                <span>{es ? { amount: "A pagar", paid_amount: "Pagado", pending_amount: "Pendiente" }[field] : { amount: "应付", paid_amount: "已付", pending_amount: "待付" }[field]}</span>
                <strong>{formatMoney(preview.before[field], preview.currency)}</strong>
                <strong>{formatMoney(preview.after[field], preview.currency)}</strong>
              </div>
            ))}
          </div>
          <p className="currency-anchor-note">
            {es
              ? `El equivalente en CNY se actualizará de ${formatMoney(preview.before_base_amount_cny)} a ${formatMoney(preview.base_amount_cny)}. Los ${preview.payment_count} pagos existentes no cambiarán.`
              : `人民币折算值将从 ${formatMoney(preview.before_base_amount_cny)} 更新为 ${formatMoney(preview.base_amount_cny)}；已有 ${preview.payment_count} 笔付款金额保持不变。`}
          </p>
        </>
      )}
      <div className="modal-actions">
        <button className="ghost-button" type="button" onClick={onClose} disabled={applying}>{es ? "Cancelar" : "取消"}</button>
        <button className="primary-button" type="button" onClick={applyCorrection} disabled={!preview || loading || applying}>
          {applying ? (es ? "Guardando" : "处理中") : (es ? "Confirmar y guardar" : "确认并保存")}
        </button>
      </div>
    </Modal>
  );
}

function HistoricalCurrencyRestoreDialog({ batch, onClose, onApplied }: { batch: Batch; onClose: () => void; onApplied: (count: number) => Promise<void> | void }) {
  const [preview, setPreview] = useState<HistoricalCurrencyRestorePreview | null>(null);
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [reason, setReason] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api.previewHistoricalCurrencyRestore(batch.id)
      .then((result) => {
        setPreview(result);
        setSelected(new Set(result.rows.filter((row) => row.status === "recoverable").map((row) => row.request_id)));
      })
      .catch((err) => setError((err as Error).message));
  }, [batch.id]);

  async function applyRestore() {
    if (!selected.size || busy) return;
    setBusy(true);
    setError("");
    try {
      const result = await api.applyHistoricalCurrencyRestore(batch.id, {
        request_ids: Array.from(selected),
        reason,
        expected_batch_version: batch.version,
      });
      await onApplied(result.count);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <Modal title="历史币种恢复" onClose={busy ? () => undefined : onClose} className="historical-currency-modal">
      <p className="muted-text">只恢复能够从可靠钉钉来源同时确认原币、原币金额和人民币基准金额的记录。</p>
      {preview && <div className="history-currency-summary">可恢复 {preview.summary.recoverable || 0} · 无法判断 {preview.summary.undetermined || 0} · 金额异常 {preview.summary.amount_error || 0}</div>}
      {error && <p className="error-text" role="alert">{error}</p>}
      <div className="history-currency-list">
        {!preview && !error && <div className="editor-info-banner">正在分析历史记录…</div>}
        {preview?.rows.map((row) => (
          <label className={row.status === "recoverable" ? "history-currency-row" : "history-currency-row disabled"} key={row.request_id}>
            <input
              type="checkbox"
              disabled={row.status !== "recoverable" || busy}
              checked={selected.has(row.request_id)}
              onChange={(event) => {
                const next = new Set(selected);
                event.target.checked ? next.add(row.request_id) : next.delete(row.request_id);
                setSelected(next);
              }}
            />
            <span><strong>{row.dingding_id || `请款 ${row.request_id}`}</strong><small>{row.workbench_sheet || row.source_sheet || "未分 Sheet"} · {row.applicant || "申请人未知"}</small></span>
            <span>{row.status === "recoverable" ? `${formatMoney(Number(row.base_amount_cny || 0))} → ${formatMoney(Number(row.source_amount || 0), row.source_currency)}` : (row.reasons || []).join("；")}</span>
          </label>
        ))}
      </div>
      {batch.status === "archived" && <input value={reason} onChange={(event) => setReason(event.target.value)} placeholder="归档更正原因（必填）" disabled={busy} />}
      <div className="modal-actions">
        <button className="ghost-button" type="button" onClick={onClose} disabled={busy}>取消</button>
        <button className="primary-button" type="button" onClick={applyRestore} disabled={!selected.size || busy || (batch.status === "archived" && !reason.trim())}>{busy ? "恢复中" : `恢复选中 ${selected.size} 条`}</button>
      </div>
    </Modal>
  );
}

const paymentStatusStyles: Record<string, string> = {
  "已付款": "paid", "部分付款": "partial", "付款待核对": "review", "拒绝付款": "refused",
};

function RequestPaymentButton({ row, onOpen }: {
  row: GridRow;
  onOpen: (request: PaymentRequest, tab: RequestEditorTab) => void;
}) {
  const { t } = useLanguage();
  const status = requestPaymentStatus(row);
  const recent = recentPaymentKind(row);
  const label = recent === "paid" ? t("近期已付款", "Pago reciente")
    : recent === "partial" ? t("近期部分付款", "Pago parcial reciente") : t(status);
  const title = row.erp_payment_owner === "deeplinkerp" ? t("付款由 ERP 管理", "Pago gestionado en el ERP")
    : recent ? t("近 7 天有付款登记，点击查看明细", "Hay pagos registrados en los últimos 7 días. Ver detalles") : undefined;
  return <button type="button" className={`payment-detail-chip ${paymentStatusStyles[status] || ""}${recent ? " recent" : ""}`.trim()} disabled={!row.id}
    title={title}
    onClick={(event) => {
      event.stopPropagation();
      if (row.id) onOpen(row as PaymentRequest, "payments");
    }}>{label}</button>;
}

function MobileRequestCardList({
  rows,
  user,
  headerLanguage,
  attachmentCounts,
  onOpen,
}: {
  rows: GridRow[];
  user: User;
  headerLanguage: GridHeaderLanguage;
  attachmentCounts: Record<number, number>;
  onOpen: (request: PaymentRequest, tab: RequestEditorTab) => void;
}) {
  const { t } = useLanguage();
  const isSpanish = headerLanguage === "es";
  const labels = isSpanish ? {
    empty: "No hay solicitudes que coincidan con los filtros.",
    company: "Empresa a pagar",
    applicant: "Solicitante",
    businessUnit: "Unidad de negocio del solicitante",
    accountNature: "Tipo de cuenta",
    expectedPaymentAccount: "Cuenta de pago prevista",
    payable: "Monto a pagar",
    paid: "Monto pagado",
    pending: "Monto pendiente",
    neededDate: "Fecha requerida",
    managerApproval: "Aprobación del director general",
    pendingApproval: "Pendiente",
    attachments: "Adjuntos",
    payments: "Pagos",
    details: "Ver detalles",
    approve: "Ver / Aprobar",
    unsaved: "Solicitud sin guardar",
  } : {
    empty: "没有符合当前筛选条件的请款。",
    company: "应付款公司",
    applicant: "申请人",
    businessUnit: "业务单元",
    accountNature: "账户性质",
    expectedPaymentAccount: "预计支付账户",
    payable: "应付金额",
    paid: "已支付",
    pending: "待付款",
    neededDate: "需求付款日期",
    managerApproval: "总经理审批",
    pendingApproval: "待审批",
    attachments: "附件",
    payments: "付款",
    details: "查看详情",
    approve: "查看 / 审批",
    unsaved: "尚未保存的请款",
  };

  if (rows.length === 0) return <div className="mobile-request-empty">{labels.empty}</div>;

  return (
    <div className="mobile-request-list" aria-label={isSpanish ? "Lista de solicitudes" : "请款卡片列表"}>
      {rows.map((row) => {
        const source = row.raw_extra?.external_source;
        const applicant = requestApplicantName(row) || (isSpanish ? "Sin completar" : "未填写");
        const attachmentCount = row.id ? Number(attachmentCounts[row.id] || 0) : 0;
        const canApprove = user.role === "general_manager" && Boolean(row.id) && !requestDingTalkTerminated(row) && !requestIsPaymentRefused(row);
        return (
          <article className="mobile-request-card" key={row.__localId}>
            <header className="mobile-request-card-head">
              <RequestPaymentButton row={row} onOpen={onOpen} />
              {source && <ExternalApprovalBadge source={source} snapshot />}
            </header>
            <div className="mobile-request-card-title">
              <strong>{row.summary || labels.unsaved}</strong>
              {row.dingding_id && <small className="mono">{row.dingding_id}</small>}
            </div>
            <dl className="mobile-request-context">
              <div><dt>{labels.applicant}</dt><dd>{applicant}</dd></div>
              <div><dt>{labels.businessUnit}</dt><dd>{row.business_unit || "—"}</dd></div>
              <div><dt>{labels.accountNature}</dt><dd>{row.payment_account || "—"}</dd></div>
              <div><dt>{labels.expectedPaymentAccount}</dt><dd>{row.expected_payment_account || "—"}</dd></div>
            </dl>
            <div className="mobile-request-amounts">
              <div><span>{labels.payable}</span><strong>{formatMoney(Number(row.amount || 0), row.currency)}</strong></div>
              <div><span>{labels.paid}</span><strong>{formatMoney(Number(row.paid_amount || 0), row.currency)}</strong></div>
              <div className="pending"><span>{row.dingtalk_payment_review_reason ? t("账面未付余额") : labels.pending}</span><strong>{formatMoney(requestOutstandingAmount(row), row.currency)}</strong></div>
            </div>
            <dl className="mobile-request-meta">
              <div><dt>{labels.neededDate}</dt><dd>{row.needed_payment_date || "—"}</dd></div>
              <div><dt>{labels.managerApproval}</dt><dd>{row.general_manager_approval || labels.pendingApproval}</dd></div>
            </dl>
            <footer className="mobile-request-card-actions">
              <div className="mobile-request-counts">
                {Number(row.payment_count) > 0 && <span>{labels.payments} {row.payment_count}</span>}
                {attachmentCount > 0 && <span>{labels.attachments} {attachmentCount}</span>}
              </div>
              {row.id && (
                <button
                  className={canApprove ? "primary-button" : "ghost-button"}
                  type="button"
                  onClick={() => onOpen(row as PaymentRequest, canApprove ? "approval" : "request")}
                >
                  {canApprove ? labels.approve : labels.details}
                </button>
              )}
            </footer>
          </article>
        );
      })}
    </div>
  );
}

function EditablePaymentGrid({
  rows,
  onRowsChange,
  dirtyCells,
  setDirtyCells,
  deletedLocalIds,
  selectedRows,
  setSelectedRows,
  readOnly,
  permissionPreview,
  onEdit,
  onSave,
  defaultSourceSheet,
  defaultWorkbenchSheet,
  wrapText,
  headerLanguage,
  canEditField,
  onCurrencyChange,
  columns,
  attachmentCounts,
}: {
  rows: GridRow[];
  onRowsChange: (rows: GridRow[]) => void;
  dirtyCells: Set<string>;
  setDirtyCells: (cells: Set<string>) => void;
  deletedLocalIds: Set<string>;
  selectedRows: number[];
  setSelectedRows: (ids: number[]) => void;
  onEdit: (request: PaymentRequest, tab?: RequestEditorTab) => void;
  readOnly: boolean;
  permissionPreview: boolean;
  onSave: () => void;
  defaultSourceSheet: string;
  defaultWorkbenchSheet: string;
  wrapText: boolean;
  headerLanguage: GridHeaderLanguage;
  canEditField: (field: keyof PaymentRequest) => boolean;
  onCurrencyChange: (request: Partial<PaymentRequest>, target: string) => void;
  columns: GridColumn[];
  attachmentCounts: Record<number, number>;
}) {
  const [activeCell, setActiveCell] = useState<{ row: number; col: number }>({ row: 0, col: 0 });
  const tableWrapRef = useRef<HTMLDivElement | null>(null);
  const topScrollbarRef = useRef<HTMLDivElement | null>(null);
  const [tableScrollWidth, setTableScrollWidth] = useState(0);
  const [pasteError, setPasteError] = useState("");

  useEffect(() => {
    const tableWrap = tableWrapRef.current;
    const topScrollbar = topScrollbarRef.current;
    if (!tableWrap || !topScrollbar) return;

    let syncing = false;
    const updateScrollWidth = () => setTableScrollWidth(tableWrap.scrollWidth);
    const syncScroll = (source: HTMLDivElement, target: HTMLDivElement) => {
      if (syncing) return;
      syncing = true;
      target.scrollLeft = source.scrollLeft;
      requestAnimationFrame(() => {
        syncing = false;
      });
    };
    const syncFromTable = () => syncScroll(tableWrap, topScrollbar);
    const syncFromTop = () => syncScroll(topScrollbar, tableWrap);

    updateScrollWidth();
    tableWrap.addEventListener("scroll", syncFromTable);
    topScrollbar.addEventListener("scroll", syncFromTop);
    const resizeObserver = new ResizeObserver(updateScrollWidth);
    resizeObserver.observe(tableWrap);
    const table = tableWrap.querySelector("table");
    if (table) resizeObserver.observe(table);

    return () => {
      tableWrap.removeEventListener("scroll", syncFromTable);
      topScrollbar.removeEventListener("scroll", syncFromTop);
      resizeObserver.disconnect();
    };
  }, [rows.length, columns]);

  function scrollTableBy(delta: number) {
    tableWrapRef.current?.scrollBy({ left: delta, behavior: "smooth" });
  }

  function toggle(id: number) {
    setSelectedRows(selectedRows.includes(id) ? selectedRows.filter((item) => item !== id) : [...selectedRows, id]);
  }

  function updateCell(rowIndex: number, column: GridColumn, value: string) {
    if (readOnly || !canEditField(column.key) || !canDirectlyEditGridField(rows[rowIndex], column.key)) return;
    const nextRows = [...rows];
    const row = withPaymentAmountChange(
      { ...nextRows[rowIndex] },
      column.key,
      normalizeCellValue(column, value),
    );
    nextRows[rowIndex] = row;
    const nextDirty = new Set(dirtyCells);
    nextDirty.add(`${row.__localId}:${column.key}`);
    onRowsChange(nextRows);
    setDirtyCells(nextDirty);
  }

  function focusCell(rowIndex: number, colIndex: number) {
    const boundedRow = Math.max(0, Math.min(rowIndex, rows.length - 1));
    const boundedCol = Math.max(0, Math.min(colIndex, columns.length - 1));
    setActiveCell({ row: boundedRow, col: boundedCol });
    requestAnimationFrame(() => {
      const target = document.querySelector<HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement>(`[data-cell="${boundedRow}-${boundedCol}"]`);
      target?.focus();
      if (target && "select" in target) target.select();
    });
  }

  function handleKeyDown(event: KeyboardEvent<HTMLInputElement | HTMLTextAreaElement>, rowIndex: number, colIndex: number) {
    if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "s") {
      event.preventDefault();
      onSave();
      return;
    }
    if (event.key === "Escape") {
      event.currentTarget.blur();
      return;
    }
    const movement: Record<string, [number, number]> = {
      Enter: [1, 0],
      ArrowDown: [1, 0],
      ArrowUp: [-1, 0],
      ArrowLeft: [0, -1],
      ArrowRight: [0, 1],
    };
    if (event.key === "Tab") {
      event.preventDefault();
      focusCell(rowIndex, colIndex + (event.shiftKey ? -1 : 1));
      return;
    }
    if (movement[event.key]) {
      event.preventDefault();
      const [rowDelta, colDelta] = movement[event.key];
      focusCell(rowIndex + rowDelta, colIndex + colDelta);
    }
  }

  function handleSelectKeyDown(event: KeyboardEvent<HTMLSelectElement>, rowIndex: number, colIndex: number) {
    if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "s") {
      event.preventDefault();
      onSave();
      return;
    }
    if (event.key === "Escape") {
      event.currentTarget.blur();
      return;
    }
    if (event.key === "Tab") {
      event.preventDefault();
      focusCell(rowIndex, colIndex + (event.shiftKey ? -1 : 1));
    }
  }

  function handlePaste(event: ClipboardEvent<HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement>) {
    if (readOnly) return;
    const text = event.clipboardData.getData("text/plain");
    setPasteError("");
    try {
      const matrix = parseClipboardTable(text);
      const firstColumn = columns[activeCell.col];
      if (matrix.length <= 1 && (matrix[0]?.length || 0) <= 1
        && !firstColumn?.type && firstColumn?.key !== "currency" && matrix[0]?.[0] === text) return;
      event.preventDefault();
      const nextRows = [...rows];
      const nextDirty = new Set(dirtyCells);
      matrix.forEach((sourceRow, rowOffset) => {
        const targetRowIndex = activeCell.row + rowOffset;
        while (targetRowIndex >= nextRows.length) {
          nextRows.push({ ...emptyRequest, __localId: newLocalId(), __isNew: true, source_sheet: defaultSourceSheet, workbench_sheet: defaultWorkbenchSheet });
        }
        let targetRow = { ...nextRows[targetRowIndex] };
        sourceRow.forEach((cellValue, colOffset) => {
          const column = columns[activeCell.col + colOffset];
          if (!column || !canEditField(column.key) || targetRow.__deleted
            || (requestDingTalkTerminated(targetRow) && generalManagerControlledFields.has(column.key))) return;
          const value = normalizeCellValue(column, cellValue);
          if (!canDirectlyEditGridField(targetRow, column.key)) {
            if (normalizeFormValue(targetRow[column.key]) !== normalizeFormValue(value)) {
              throw new Error("已保存记录的币种或外币金额，请在请款详情中通过汇率确认或金额更正修改");
            }
            return;
          }
          targetRow = withPaymentAmountChange(targetRow, column.key, value);
          nextDirty.add(`${targetRow.__localId}:${column.key}`);
        });
        nextRows[targetRowIndex] = targetRow;
      });
      onRowsChange(nextRows);
      setDirtyCells(nextDirty);
    } catch (error) {
      event.preventDefault();
      setPasteError(`本次粘贴未应用：${(error as Error).message}`);
    }
  }

  return (
    <div className="grid-scroller">
      {pasteError && <p className="form-error" role="alert">{pasteError}</p>}
      <div className="table-scroll-control">
        <button className="grid-scroll-button" type="button" onClick={() => scrollTableBy(-520)} aria-label="向左滚动列" title="向左滚动列">
          <ChevronLeft size={16} />
        </button>
        <div className="table-scrollbar" ref={topScrollbarRef} aria-hidden="true">
          <div style={{ width: tableScrollWidth || "100%" }} />
        </div>
        <button className="grid-scroll-button" type="button" onClick={() => scrollTableBy(520)} aria-label="向右滚动列" title="向右滚动列">
          <ChevronRight size={16} />
        </button>
      </div>
      <div className="table-wrap" ref={tableWrapRef}>
        <table className={wrapText ? "data-table editable-grid wrap-text" : "data-table editable-grid"}>
          <thead>
            <tr>
              <th className="checkbox-col" style={{ width: 52, minWidth: 52 }}></th>
              <th className="payment-detail-col fixed-grid-column">{headerLanguage === "es" ? "Estado de pago" : "付款状态"}</th>
              {columns.map((column) => (
                <th key={column.key} style={{ width: column.width, minWidth: column.width }}>
                  {headerLanguage === "es" ? column.labelEs : column.labelZh}
                </th>
              ))}
              <th className="attachment-col fixed-grid-column">{headerLanguage === "es" ? "Adjuntos" : "附件"}</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((row, rowIndex) => (
              <tr key={row.__localId} className={deletedLocalIds.has(row.__localId) ? "row-deleted" : ""} onDoubleClick={() => row.id && onEdit(row as PaymentRequest)}>
                <td className="checkbox-col">
                  {row.id && <input type="checkbox" checked={selectedRows.includes(row.id)} disabled={row.erp_payment_owner === "deeplinkerp"} onChange={() => toggle(row.id!)} />}
                </td>
                <td className="payment-detail-col fixed-grid-column">
                  <RequestPaymentButton row={row} onOpen={onEdit} />
                </td>
	                {columns.map((column, colIndex) => {
	                  const dirty = dirtyCells.has(`${row.__localId}:${column.key}`);
	                  const cellValue = cellDisplayValue(row, column);
	                  const selectOptions = selectOptionsForField(column.key, cellValue);
	                  const shouldWrap = wrapText && wrappableColumnKeys.has(column.key) && column.type !== "number" && column.type !== "date";
	                  const terminatedManagerField = (requestDingTalkTerminated(row) || requestIsPaymentRefused(row)) && generalManagerControlledFields.has(column.key);
	                  const cellReadOnly = readOnly || row.__deleted || !canEditField(column.key) || terminatedManagerField
	                    || isErpLockedRequestField(row, column.key)
	                    || (column.key !== "currency" && !canDirectlyEditGridField(row, column.key));
	                  const fieldClass = [
	                    column.key === "dingding_id" ? "mono" : "",
	                    moneyFields.has(column.key) ? "amount-input" : "",
	                    shouldWrap ? "wrap-field" : "",
	                    cellReadOnly ? "readonly-field" : "",
	                  ].filter(Boolean).join(" ");
                  return (
                    <td key={column.key} className={`${dirty ? "dirty-cell " : ""}${column.key === "applicant" ? "applicant-edit-cell" : ""}`.trim()} style={{ width: column.width, minWidth: column.width, maxWidth: column.width }}>
                        {column.key === "applicant" ? (
                          <div className="applicant-editor-cell">
                            <input
                              data-cell={`${rowIndex}-${colIndex}`}
                              className={fieldClass}
                              type="text"
                              value={cellValue}
                              title={requestApplicantTitle(row)}
                              readOnly={cellReadOnly}
                              placeholder="请输入申请人"
                              onFocus={() => setActiveCell({ row: rowIndex, col: colIndex })}
                              onPaste={handlePaste}
                              onKeyDown={(event) => handleKeyDown(event, rowIndex, colIndex)}
                              onChange={(event) => updateCell(rowIndex, column, event.target.value)}
                            />
                            <small>{requestApplicantMeta(row)}</small>
                          </div>
                        ) : selectOptions ? (
                          <select
                            data-cell={`${rowIndex}-${colIndex}`}
                            className={fieldClass}
                            value={cellValue}
	                            disabled={cellReadOnly}
                            onFocus={() => setActiveCell({ row: rowIndex, col: colIndex })}
                            onKeyDown={(event) => handleSelectKeyDown(event, rowIndex, colIndex)}
                            onPaste={handlePaste}
                            onChange={(event) => {
                              if (column.key === "currency" && row.id) {
                                onCurrencyChange(row, event.target.value);
                                return;
                              }
                              updateCell(rowIndex, column, event.target.value);
                            }}
                          >
                            {selectOptions.map((option) => (
                              <option key={option} value={option}>{option || "未选择"}</option>
                            ))}
                          </select>
                        ) : shouldWrap ? (
                          <textarea
                            data-cell={`${rowIndex}-${colIndex}`}
                            className={fieldClass}
                            rows={wrappedTextRows(cellValue, column)}
                            value={cellValue}
                            title={cellValue}
	                            readOnly={cellReadOnly}
                            onFocus={() => setActiveCell({ row: rowIndex, col: colIndex })}
                            onPaste={handlePaste}
                            onKeyDown={(event) => handleKeyDown(event, rowIndex, colIndex)}
                            onChange={(event) => updateCell(rowIndex, column, event.target.value)}
                          />
                        ) : (
                          <input
                            data-cell={`${rowIndex}-${colIndex}`}
                            className={fieldClass}
                            type={column.type === "number" ? "number" : column.type === "date" ? "date" : "text"}
                            min={column.key === "paid_amount" ? 0 : undefined}
                            step={column.type === "number" ? "0.01" : undefined}
                            value={cellValue}
                            title={cellValue}
	                            readOnly={cellReadOnly}
                            onFocus={() => setActiveCell({ row: rowIndex, col: colIndex })}
                            onPaste={handlePaste}
                            onKeyDown={(event) => handleKeyDown(event, rowIndex, colIndex)}
                            onChange={(event) => updateCell(rowIndex, column, event.target.value)}
                          />
                        )}
                      </td>
	                  );
	                })}
                <td className="attachment-col fixed-grid-column">
                  <button
                    className={`attachment-chip${row.id && Number(attachmentCounts[row.id] || 0) > 0 ? " has-attachments" : ""}`}
                    type="button"
                    disabled={!row.id}
                    onClick={(event) => {
                      event.stopPropagation();
                      if (row.id) onEdit(row as PaymentRequest, "attachments");
                    }}
                  >
                    <Paperclip size={14} />
                    {row.id && Number(attachmentCounts[row.id] || 0) > 0
                      ? (headerLanguage === "es" ? `${Number(attachmentCounts[row.id] || 0)} archivo(s)` : `附件 ${Number(attachmentCounts[row.id] || 0)}`)
                      : permissionPreview
                        ? (headerLanguage === "es" ? "Archivos" : "附件")
                        : (headerLanguage === "es" ? "Subir" : "上传")}
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function RequestEditor({
  batch,
  user,
  request,
  reviewRecord,
  onReviewChanged,
  onRecentPaymentReviewed,
  initialTab,
  confirmationOpen,
  reason,
  setReason,
  onCancel,
  onSave,
  onReloadRequest,
  onDraftChange,
  onDirtyChange,
  onAttachmentsChanged,
  onPaymentsChanged,
  canEditAttachments,
  canEditField,
  onCurrencyChange,
}: {
  batch: Batch;
  user: User;
  request: Partial<PaymentRequest>;
  reviewRecord: Partial<PaymentRequest>;
  onReviewChanged?: (id: number, reviewedAt?: string) => Promise<void>;
  onRecentPaymentReviewed?: (id: number) => void;
  initialTab: RequestEditorTab;
  confirmationOpen: boolean;
  reason: string;
  setReason: (value: string) => void;
  onCancel: () => void;
  onSave: (request: Partial<PaymentRequest>) => Promise<PaymentRequest | undefined>;
  onReloadRequest: (requestId: number) => Promise<PaymentRequest | undefined>;
  onDraftChange?: (request: Partial<PaymentRequest> | null) => void;
  onDirtyChange?: (dirty: boolean) => void;
  onAttachmentsChanged?: () => Promise<void> | void;
  onPaymentsChanged?: (request: PaymentRequest) => Promise<void> | void;
  canEditAttachments: boolean;
  canEditField: (field: keyof PaymentRequest) => boolean;
  onCurrencyChange: (request: Partial<PaymentRequest>, target: string) => void;
}) {
  const { language, t } = useLanguage();
  const [form, setForm] = useState<Partial<PaymentRequest>>(request);
  const [activeTab, setActiveTab] = useState<RequestEditorTab>(initialTab);
  const [attachments, setAttachments] = useState<AttachmentLink[]>([]);
  const [workflow, setWorkflow] = useState<DingtalkWorkflow | null>(null);
  const [workflowLoading, setWorkflowLoading] = useState(false);
  const [workflowError, setWorkflowError] = useState("");
  const [originalApproval, setOriginalApproval] = useState<{ id: number; number: string; value: DingtalkOriginalApproval } | null>(null);
  const [attachmentForm, setAttachmentForm] = useState({ label: "", url_path: "" });
  const [imageLabel, setImageLabel] = useState("");
  const [imageFile, setImageFile] = useState<File | null>(null);
  const [attachmentMode, setAttachmentMode] = useState<"image" | "link" | null>(null);
  const [uploadingImage, setUploadingImage] = useState(false);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState("");
  const [saveConflict, setSaveConflict] = useState(false);
  const [previewImages, setPreviewImages] = useState<{ images: AttachmentLink[]; index: number } | null>(null);
  const [foreignAmountCorrection, setForeignAmountCorrection] = useState<number | null>(null);
  useEffect(() => {
    const id = request.id;
    const number = request.dingding_id?.trim();
    if (!id || !number) return;
    const controller = new AbortController();
    api.dingtalkOriginalApproval(batch.id, id, controller.signal).then((value) => {
      if (!controller.signal.aborted) setOriginalApproval({ id, number, value });
    }).catch(() => {
      if (!controller.signal.aborted) setOriginalApproval({ id, number, value: { status: "unavailable" } });
    });
    return () => controller.abort();
  }, [batch.id, request.id, request.dingding_id]);
  const original = originalApproval?.id === form.id && originalApproval?.number === form.dingding_id?.trim()
    ? originalApproval?.value : undefined;
  const fields: Array<keyof PaymentRequest> = [
    "dingding_id",
    "applicant",
    "payment_account",
    "expected_payment_account",
    "expense_type",
    "summary",
    "amount",
    "currency",
    "paid_amount",
    "pending_amount",
    "project",
    "payee_account",
    "payee_name",
    "bank_name",
    "invoice_status",
    "needed_payment_date",
    "finance_review",
    "actual_payment_date",
    "general_manager_approval",
    "general_manager_approval_date",
    "general_manager_opinion",
    "remark",
    "source_sheet",
    "workbench_sheet",
  ];
  const isDirty = requestFormDirty(request, form, fields);
  const paymentView = withReviewedPaymentFields(form, reviewRecord, request);
  const erpOwned = form.erp_payment_owner === "deeplinkerp";
  const attachmentsEditable = canEditAttachments && !erpOwned;
  const canManagePayments = !user.permission_preview && !erpOwned && ["finance", "general_manager", "admin"].includes(user.role)
    && (batch.status === "draft" || isPrivilegedRole(user.role));
  const canCorrectArchived = !user.permission_preview && batch.status === "archived" && isPrivilegedRole(user.role);
  const payableAmount = Number(form.amount || 0);
  const paidAmount = Number(paymentView.paid_amount || 0);
  const pendingAmount = requestOutstandingAmount({ ...paymentView, pending_amount: paymentView.pending_amount ?? Math.max(0, payableAmount - paidAmount) });

  useEffect(() => {
    setForm(request);
    setSaveConflict(false);
    setAttachments([]);
    setWorkflow(null);
    setWorkflowError("");
    setAttachmentForm({ label: "", url_path: "" });
    setImageLabel("");
    setImageFile(null);
    setAttachmentMode(null);
    setSaveError("");
    setPreviewImages(null);
    setForeignAmountCorrection(null);
  }, [request]);

  useEffect(() => {
    setActiveTab(!request.id && (initialTab === "payments" || initialTab === "workflow" || initialTab === "attachments") ? "request" : initialTab);
  }, [initialTab, request.id]);

  useEffect(() => {
    onDraftChange?.(form);
  }, [form, onDraftChange]);

  useEffect(() => {
    onDirtyChange?.(isDirty);
  }, [isDirty, onDirtyChange]);

  useEffect(
    () => () => {
      onDraftChange?.(null);
      onDirtyChange?.(false);
    },
    [],
  );

  useEffect(() => {
    if (!request.id) {
      setAttachments([]);
      return;
    }
    api.attachments(batch.id, request.id).then((res) => setAttachments(res.attachments)).catch(() => setAttachments([]));
  }, [batch.id, request.id]);

  useEffect(() => {
    if (!request.id || activeTab !== "workflow") return;
    setWorkflowLoading(true);
    setWorkflowError("");
    api.dingtalkWorkflow(batch.id, request.id)
      .then(setWorkflow)
      .catch((error) => {
        setWorkflow(null);
        setWorkflowError((error as Error).message);
      })
      .finally(() => setWorkflowLoading(false));
  }, [activeTab, batch.id, request.id]);

  useEffect(() => {
    const handleKeyDown = (event: globalThis.KeyboardEvent) => {
      if (event.key === "Escape" && !previewImages && foreignAmountCorrection === null && !confirmationOpen) onCancel();
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [confirmationOpen, foreignAmountCorrection, onCancel, previewImages]);

  async function addAttachment() {
    if (!form.id || !attachmentsEditable || !attachmentForm.url_path.trim()) return;
    const res = await api.createAttachment(batch.id, form.id, attachmentForm);
    setAttachments([...attachments, res.attachment]);
    setAttachmentForm({ label: "", url_path: "" });
    setAttachmentMode(null);
    await onAttachmentsChanged?.();
  }

  async function uploadImageAttachment() {
    if (!form.id || !attachmentsEditable || !imageFile) return;
    setUploadingImage(true);
    try {
      const res = await api.uploadImageAttachment(batch.id, form.id, imageFile, imageLabel, reason);
      setAttachments([...attachments, res.attachment]);
      setImageLabel("");
      setImageFile(null);
      setAttachmentMode(null);
      await onAttachmentsChanged?.();
    } finally {
      setUploadingImage(false);
    }
  }

  async function removeAttachment(id: number) {
    if (!form.id || !attachmentsEditable) return;
    await api.deleteAttachment(batch.id, form.id, id, reason);
    setAttachments(attachments.filter((item) => item.id !== id));
    setPreviewImages(null);
    await onAttachmentsChanged?.();
  }

  function previewAttachment(item: AttachmentLink) {
    const images = attachments.filter(isImageAttachment);
    const index = Math.max(0, images.findIndex((image) => image.id === item.id));
    setPreviewImages({ images, index });
  }

  function renderField(field: keyof PaymentRequest, options: { span?: boolean } = {}) {
    const fieldEditable = canEditField(field)
      && !(field === "source_sheet" && user.role === "business")
      && !isErpLockedRequestField(form, field)
      && !((requestDingTalkTerminated(form) || requestIsPaymentRefused(form)) && generalManagerControlledFields.has(field))
      && !(field === "amount" && currencyCode(form.currency) !== "CNY" && !["finance", "general_manager", "admin"].includes(user.role));
    const className = options.span ? "editor-field span-2" : "editor-field";
    const label = fieldLabels[field] || field;
    const value = field === "source_sheet" ? requestWorkbenchSheet(form)
      : field === "applicant" ? requestApplicantName(form)
      : field === "finance_review" && !fieldEditable ? requestPaymentStatus(paymentView)
        : field === "pending_amount" ? requestOutstandingAmount(paymentView) : fieldEditable ? form[field] : paymentView[field];
    if (!fieldEditable) {
      return (
        <div className={`${className} editor-readonly-field`} key={field}>
          <span>{label}</span>
          {field === "finance_review" ? (
            <StatusPill value={String(value || "未付款")} />
          ) : (
            <strong>{moneyFields.has(field) ? formatMoney(Number(value || 0), form.currency) : String(value || "未填写")}</strong>
          )}
        </div>
      );
    }
    if (field === "source_sheet") {
      const choices = requestEditorSheetChoices(batch);
      const current = String(value);
      const options = choices.includes(current) ? choices : [current, ...choices];
      return (
        <label className={className} key={field}>
          {label}
          <select
            value={current}
            onChange={(event) => setForm(selectRequestEditorSheet(request, form, event.target.value, batch, fieldEditable))}
          >
            {options.map((group) => <option key={group} value={group} disabled={!choices.includes(group)}>{group}</option>)}
          </select>
        </label>
      );
    }
    return (
      <label className={className} key={field}>
        {label}
        {selectOptionsForField(field, String(value || "")) ? (
          <select
            value={String(value || "")}
            onChange={(event) => {
              if (field === "currency" && form.id) {
                onCurrencyChange(form, event.target.value);
                return;
              }
              setForm(withPaymentAmountChange(form, field, event.target.value));
            }}
          >
            {selectOptionsForField(field, String(value || ""))!.map((option) => (
              <option key={option} value={option}>{option || "未选择"}</option>
            ))}
          </select>
        ) : field === "summary" || field === "remark" || field === "general_manager_opinion" ? (
          <textarea className={field === "summary" ? "summary-textarea" : ""} value={String(value || "")} onChange={(event) => setForm({ ...form, [field]: event.target.value })} />
        ) : (
          <input
            type={moneyFields.has(field) ? "number" : field.includes("date") ? "date" : "text"}
            step={moneyFields.has(field) ? "0.01" : undefined}
            value={String(value ?? "")}
            onChange={(event) => {
              const nextValue = moneyFields.has(field)
                ? (event.target.value === "" ? undefined : Number(event.target.value))
                : event.target.value;
              setForm(withPaymentAmountChange(form, field, nextValue));
            }}
          />
        )}
      </label>
    );
  }

  async function saveRequestForm() {
    if (!isDirty || saving) return;
    const amountChanged = Boolean(form.id)
      && currencyCode(form.currency) !== "CNY"
      && Math.abs(Number(form.amount || 0) - Number(request.amount || 0)) > 0.000001;
    if (amountChanged) {
      if (Number(form.amount || 0) <= 0) {
        setSaveError("应付金额必须大于 0");
        return;
      }
      if (Number(form.amount || 0) + 0.000001 < Number(form.paid_amount || 0)) {
        setSaveError(`应付金额不能低于累计已支付金额 ${formatMoney(Number(form.paid_amount || 0), form.currency)}`);
        return;
      }
      setSaveError("");
      setForeignAmountCorrection(Number(form.amount));
      return;
    }
    setSaving(true);
    setSaveError("");
    setSaveConflict(false);
    try {
      const savedRequest = await onSave(form);
      if (savedRequest) setForm(savedRequest);
    } catch (err) {
      setSaveConflict(isApiError(err, "VERSION_CONFLICT"));
      setSaveError(writeErrorMessage(err));
    } finally {
      setSaving(false);
    }
  }

  function discardRequestChanges() {
    setForm(request);
    setSaveError("");
    setSaveConflict(false);
  }

  async function copyConflictDraft() {
    try {
      await navigator.clipboard.writeText(JSON.stringify(withoutDerivedPaymentFields(form), null, 2));
      setSaveError("当前修改已复制，可刷新最新数据后重新填写");
    } catch {
      setSaveError("浏览器未允许复制，请先不要关闭抽屉，手工保留当前修改");
    }
  }

  async function refreshAfterConflict() {
    if (!form.id || saving) return;
    setSaving(true);
    try {
      const latest = await onReloadRequest(form.id);
      if (latest) {
        setForm(latest);
        setSaveConflict(false);
        setSaveError("");
      }
    } catch (err) {
      setSaveError(writeErrorMessage(err));
    } finally {
      setSaving(false);
    }
  }

  const editorTabs: Array<{ key: RequestEditorTab; label: string; disabled?: boolean }> = [
    { key: "request", label: "请款信息" },
    { key: "approval", label: "审批信息" },
    { key: "payments", label: `付款明细 ${Number(paymentView.payment_count || 0)}`, disabled: !form.id },
    { key: "workflow", label: `钉钉流程 ${workflow?.summary.total ?? 0}`, disabled: !form.id },
    { key: "attachments", label: `附件 ${attachments.length}`, disabled: !form.id },
  ];
  const originalAction = original && <>
    {original.status === "matched" && <DingtalkOriginalLink workflowUrl={original.workflow_url}
      desktopUrl={original.workflow_desktop_url} className="primary-button request-original-link"
      label={t("打开查看钉钉流程", "Abrir flujo en DingTalk")} />}
    {original.status === "deleted" && <span>{t("钉钉原单已删除", "El original se eliminó de DingTalk")}</span>}
    {original.status === "conflict" && <span>{t("原单对应关系待核对", "Original pendiente de verificación")}</span>}
    {original.status === "unmatched" && <span>{t("暂无匹配的钉钉原单", "No se encontró el original en DingTalk")}</span>}
    {original.status === "unavailable" && <span>{t("暂时无法查询原单", "Original temporalmente no disponible")}</span>}
  </>;

  return (
    <div className="drawer">
      <header className="request-editor-header">
        <div className="request-editor-title-row">
          <div className="request-editor-title">
            <div>
              <h2>{form.id ? "编辑请款" : "新增请款"}</h2>
              <StatusPill value={requestPaymentStatus(paymentView)} />
              {form.raw_extra?.external_source && (
                <ExternalApprovalBadge source={form.raw_extra.external_source} snapshot />
              )}
            </div>
            <span title={String(form.summary || "")}>{form.summary || "尚未填写摘要"}</span>
            <small className="request-editor-approval-reference">
              {form.dingding_id ? `钉钉单号：${form.dingding_id}` : "钉钉单号未填写"}
            </small>
          </div>
          <button className="ghost-button" onClick={onCancel} type="button">关闭</button>
        </div>
        <div className="request-editor-overview">
          <div><span>应付金额</span><strong>{formatMoney(payableAmount, form.currency)}</strong></div>
          <div><span>累计已付</span><strong>{formatMoney(paidAmount, form.currency)}</strong></div>
          <div><span>{paymentView.dingtalk_payment_review_reason ? "账面未付余额" : "待付款"}</span><strong>{formatMoney(pendingAmount, form.currency)}</strong></div>
        </div>
        <nav className="request-editor-tabs" aria-label="请款编辑区域">
          {editorTabs.map((tab) => (
            <button
              key={tab.key}
              className={activeTab === tab.key ? "active" : ""}
              type="button"
              disabled={tab.disabled}
              title={tab.disabled ? "请先保存请款" : undefined}
              aria-current={activeTab === tab.key ? "page" : undefined}
              onClick={() => setActiveTab(tab.key)}
            >
              {tab.label}
            </button>
          ))}
        </nav>
      </header>
      <div className="request-editor-toolbar">
        <DingtalkReviewControl batch={batch} record={reviewRecord} onReviewChanged={onReviewChanged}
          showReview={user.role !== "business" || Boolean(reviewRecord.dingtalk_payment_review_reason)}
          originalAction={originalAction} />
      </div>
      <div className="request-editor-content">
        {erpOwned && <div className="editor-info-banner">付款由ERP管理，请在ERP维护付款及凭证。此处可查看历史和审批信息。</div>}
        {activeTab === "request" && (
          <div className="editor-tab-panel">
            {!form.id && <div className="editor-info-banner">首次保存后即可录入付款和上传附件。</div>}
            <section className="editor-form-section">
              <div className="editor-section-head">
                <div><h3>基本信息</h3><p>请款来源、归属和用途说明</p></div>
              </div>
              <div className="editor-form-grid">
                {renderField("dingding_id")}
                <div className="editor-applicant-field">
                  {renderField("applicant")}
                  <div className="editor-applicant-meta">
                    <span>{requestApplicantMeta(form)}</span>
                    {!erpOwned && form.raw_extra?.external_source?.applicant && form.applicant != null && (
                      <button type="button" className="text-button" onClick={() => setForm({ ...form, applicant: null })}>
                        恢复为钉钉姓名
                      </button>
                    )}
                  </div>
                </div>
                {renderField("payment_account")}
                {renderField("expected_payment_account")}
                {renderField("expense_type")}
                {renderField("project")}
                {renderField("source_sheet")}
                {renderField("summary", { span: true })}
              </div>
            </section>
            <section className="editor-form-section">
              <div className="editor-section-head">
                <div><h3>金额与收款</h3><p>{form.id ? "应付金额、收款资料和开票信息" : "按所选币种填写原币金额；保存时自动采用当天汇率折算人民币，原币金额保持不变。"}</p></div>
              </div>
              <div className="editor-form-grid">
                {renderField("amount")}
                {renderField("currency")}
                {renderField("needed_payment_date")}
                {renderField("payee_account")}
                {renderField("payee_name")}
                {renderField("bank_name")}
                {renderField("invoice_status")}
                {renderField("remark", { span: true })}
              </div>
            </section>
          </div>
        )}
        {activeTab === "approval" && (
          <div className="editor-tab-panel">
            <section className="editor-form-section">
              <div className="editor-section-head">
                <div><h3>审批信息</h3><p>付款状态由付款明细自动计算，审批字段继续按角色维护</p></div>
              </div>
              <div className="editor-form-grid">
                {renderField("finance_review")}
                {renderField("actual_payment_date")}
                {renderField("general_manager_approval")}
                {renderField("general_manager_approval_date")}
                {renderField("general_manager_opinion", { span: true })}
              </div>
            </section>
          </div>
        )}
        {activeTab === "payments" && form.id && (
          <div className="editor-tab-panel">
            <PaymentDetailsPanel
              batch={batch}
              request={paymentView as PaymentRequest}
              reason={reason}
              canManage={canManagePayments}
              onRecentPaymentReviewed={erpOwned ? undefined : onRecentPaymentReviewed}
              onRequestChanged={async (updatedRequest) => {
                setForm((current) => ({ ...current, ...updatedRequest }));
                await onPaymentsChanged?.(updatedRequest);
              }}
              onRefreshRequest={async () => {
                const latest = await onReloadRequest(form.id!);
                if (latest) setForm(latest);
                return latest;
              }}
            />
          </div>
        )}
        {activeTab === "workflow" && form.id && (
          <div className="editor-tab-panel">
            <section className="editor-form-section dingtalk-workflow-panel">
              <div className="editor-section-head workflow-section-head">
                <div>
                  <h3>钉钉审批流程</h3>
                  <p>展示最近一次同步缓存；普通搜索、筛选和切换 Sheet 不会访问钉钉数据库</p>
                </div>
                {workflow?.last_synced_at && <small>同步于 {formatDateTime(workflow.last_synced_at)}</small>}
              </div>
              {workflowLoading && <div className="workflow-empty-state">正在读取本地流程缓存…</div>}
              {!workflowLoading && workflowError && <div className="error-text">{workflowError}</div>}
              {!workflowLoading && !workflowError && !form.dingding_id && (
                <div className="workflow-empty-state">该请款尚未填写钉钉申请单号。</div>
              )}
              {!workflowLoading && !workflowError && form.dingding_id && workflow?.lookup_status === "conflict" && (
                <div className="workflow-empty-state warning">同一钉钉单号存在多个来源，暂不展示错误的流程信息。</div>
              )}
              {!workflowLoading && !workflowError && form.dingding_id && workflow?.lookup_status === "unmatched" && workflow.events.length === 0 && (
                <div className="workflow-empty-state">未在钉钉中间库匹配到该申请单号。</div>
              )}
              {!workflowLoading && !workflowError && form.dingding_id && workflow && workflow.events.length === 0 && workflow.lookup_status !== "unmatched" && workflow.lookup_status !== "conflict" && (
                <div className="workflow-empty-state">尚无已缓存的流程记录，请点击「钉钉状态同步」。</div>
              )}
              {!!workflow?.events.length && (
                <div className="workflow-timeline">
                  {workflow.events.map((event) => {
                    const mediaCount = event.images.length + event.attachments.length;
                    const paymentApplied = Boolean(event.payment_record_id);
                    const needsReview = event.classification === "review_required" || event.classification === "source_missing";
                    const previewCandidate = event.classification === "preview_candidate";
                    return (
                      <article className={`workflow-event ${event.current ? "current" : ""} ${!event.active ? "inactive" : ""}`} key={event.id}>
                        <div className="workflow-event-marker" aria-hidden="true" />
                        <div className="workflow-event-card">
                          <header>
                            <div>
                              <strong>{event.stage_name || "流程操作"}</strong>
                              {event.current && <span className="workflow-state-badge current">当前节点</span>}
                              {event.result && <span className={`workflow-state-badge ${event.result.toLowerCase()}`}>{workflowResultLabel(event.result)}</span>}
                            </div>
                            <time>{event.event_time ? formatDateTime(event.event_time) : "时间未知"}</time>
                          </header>
                          <div className="workflow-operator">
                            <span>{event.operator_name || "未识别人员"}</span>
                            {event.trusted_finance && <span className="workflow-finance-badge">可信财务节点</span>}
                          </div>
                          {event.comment && <p className="workflow-comment"><MessageSquareText size={15} />{event.comment}</p>}
                          {mediaCount > 0 && <p className="workflow-media-note">包含 {event.images.length} 张图片、{event.attachments.length} 个附件</p>}
                          {(paymentApplied || needsReview || previewCandidate) && (
                            <div className={`workflow-decision ${paymentApplied ? "applied" : needsReview ? "review" : "preview"}`}>
                              <div>
                                <strong>
                                  {paymentApplied
                                    ? <>{t("已登记付款", "Pago registrado")}{event.payment_amount != null && ` ${formatMoney(event.payment_amount, request.currency)}`}</>
                                    : needsReview
                                      ? "付款待核对"
                                      : "自动付款候选"}
                                </strong>
                                {event.classification_reason && <span>{t(event.classification_reason)}</span>}
                              </div>
                              {needsReview && (
                                <button className="ghost-button" type="button" onClick={() => setActiveTab("payments")}>
                                  去付款明细
                                </button>
                              )}
                            </div>
                          )}
                        </div>
                      </article>
                    );
                  })}
                </div>
              )}
            </section>
          </div>
        )}
        {activeTab === "attachments" && form.id && (
          <div className="editor-tab-panel">
            <section className="editor-form-section attachment-manager">
              <div className="editor-section-head attachment-section-head">
                <div><h3>请款附件</h3><p>合同、发票等资料；付款凭证请在对应付款记录中维护</p></div>
                {attachmentsEditable && (
                  <div className="attachment-mode-actions">
                    <button className={attachmentMode === "image" ? "ghost-button active-toggle" : "ghost-button"} type="button" onClick={() => setAttachmentMode(attachmentMode === "image" ? null : "image")}>
                      <ImageIcon size={16} />上传图片
                    </button>
                    <button className={attachmentMode === "link" ? "ghost-button active-toggle" : "ghost-button"} type="button" onClick={() => setAttachmentMode(attachmentMode === "link" ? null : "link")}>
                      <Paperclip size={16} />添加链接
                    </button>
                  </div>
                )}
              </div>
              {attachmentMode === "image" && (
                <div className="attachment-create-panel">
                  <input placeholder="图片名称，可选" value={imageLabel} onChange={(event) => setImageLabel(event.target.value)} />
                  <input type="file" accept="image/png,image/jpeg,image/webp,image/gif,image/bmp" onChange={(event) => setImageFile(event.target.files?.[0] || null)} />
                  <button className="primary-button" onClick={uploadImageAttachment} type="button" disabled={!imageFile || uploadingImage}>
                    <Upload size={16} />{uploadingImage ? "上传中" : "上传图片"}
                  </button>
                </div>
              )}
              {attachmentMode === "link" && (
                <div className="attachment-create-panel">
                  <input placeholder="名称" value={attachmentForm.label} onChange={(event) => setAttachmentForm({ ...attachmentForm, label: event.target.value })} />
                  <input placeholder="流程链接或本地路径" value={attachmentForm.url_path} onChange={(event) => setAttachmentForm({ ...attachmentForm, url_path: event.target.value })} />
                  <button className="primary-button" onClick={addAttachment} type="button" disabled={!attachmentForm.url_path.trim()}>添加链接</button>
                </div>
              )}
              <div className="attachment-list">
                {attachments.length === 0 && <div className="empty-attachment-state">尚无请款附件</div>}
                {attachments.map((item) => (
                  <div key={item.id} className="attachment-item">
                    {isImageAttachment(item) ? (
                      <button className="attachment-thumb-button" type="button" onClick={() => previewAttachment(item)}>
                        <img className="attachment-thumb" src={attachmentImageUrl(item)} alt={attachmentTitle(item, "图片附件")} />
                      </button>
                    ) : (
                      <div className="attachment-thumb-placeholder"><Paperclip size={20} /></div>
                    )}
                    <div className="attachment-meta">
                      <strong>{attachmentTitle(item, "附件")}</strong>
                      <span>
                        {isDingtalkAttachment(item)
                          ? `钉钉关键凭证${item.file_size ? ` · ${formatFileSize(item.file_size)}` : ""}`
                          : isImageAttachment(item)
                            ? item.original_filename || item.url_path
                            : item.url_path}
                      </span>
                    </div>
                    <div className="attachment-actions">
                      {isImageAttachment(item) && <button className="ghost-button" type="button" onClick={() => previewAttachment(item)}><ImageIcon size={14} />预览</button>}
                      {!isImageAttachment(item) && item.file_url && (
                        <a className="ghost-button" href={scopedApiUrl(item.file_url)} target="_blank" rel="noreferrer">
                          <Download size={14} />{isPdfAttachment(item) ? "查看" : "下载"}
                        </a>
                      )}
                      {attachmentsEditable && !isDingtalkAttachment(item) && <button type="button" onClick={() => removeAttachment(item.id)}>删除</button>}
                    </div>
                  </div>
                ))}
              </div>
            </section>
          </div>
        )}
      </div>
      <footer className="request-editor-footer">
        {canCorrectArchived && (
          <label className="archived-reason-field">
            归档更正原因
            <input value={reason} onChange={(event) => setReason(event.target.value)} placeholder="修改请款、付款或附件前必须填写" />
          </label>
        )}
        {saveError && <p className="error-text editor-save-error">{saveError}</p>}
        {saveConflict && (
          <div className="editor-conflict-actions">
            <button className="ghost-button" type="button" onClick={copyConflictDraft} disabled={saving}>复制当前修改</button>
            <button className="ghost-button" type="button" onClick={refreshAfterConflict} disabled={saving}>刷新后重新编辑</button>
          </div>
        )}
        {!user.permission_preview && <div className="request-editor-actions">
          <div className={isDirty ? "editor-save-state dirty" : "editor-save-state"}>
            <strong>{isDirty ? "有未保存修改" : "已保存"}</strong>
            <span>{activeTab === "payments" || activeTab === "workflow" || activeTab === "attachments" ? "付款、流程和附件单独同步生效" : "保存请款后继续留在当前抽屉"}</span>
          </div>
          <div>
            <button className="ghost-button" type="button" onClick={discardRequestChanges} disabled={!isDirty || saving}>放弃修改</button>
            <button className="primary-button" type="button" onClick={saveRequestForm} disabled={!isDirty || saving}>
              <Save size={16} />{saving ? "保存中" : "保存请款"}
            </button>
          </div>
        </div>}
      </footer>
      {previewImages && (
        <ImagePreviewDialog
          images={previewImages.images}
          index={previewImages.index}
          onIndexChange={(index) => setPreviewImages({ ...previewImages, index })}
          onClose={() => setPreviewImages(null)}
        />
      )}
      {foreignAmountCorrection !== null && request.id && (
        <ForeignAmountCorrectionDialog
          batch={batch}
          request={form as PaymentRequest}
          amount={foreignAmountCorrection}
          reason={reason}
          language={language}
          onClose={() => setForeignAmountCorrection(null)}
          onConflict={async () => {
            const result = await api.requests(batch.id, { dingtalk_lifecycle: "all" });
            const latest = result.requests.find((item) => item.id === request.id);
            if (latest) setForm(latest);
            return latest;
          }}
          onApplied={async (updatedRequest) => {
            setForeignAmountCorrection(null);
            const correctedForm: Partial<PaymentRequest> = {
              ...form,
              amount: updatedRequest.amount,
              paid_amount: updatedRequest.paid_amount,
              pending_amount: updatedRequest.pending_amount,
              finance_review: updatedRequest.finance_review,
              base_amount_cny: updatedRequest.base_amount_cny,
              fx_rate_cny_per_unit: updatedRequest.fx_rate_cny_per_unit,
              fx_rate_date: updatedRequest.fx_rate_date,
              fx_rate_actual_date: updatedRequest.fx_rate_actual_date,
              version: updatedRequest.version,
              updated_at: updatedRequest.updated_at,
            };
            setSaving(true);
            setSaveError("");
            try {
              const savedRequest = await onSave(correctedForm);
              if (savedRequest) setForm(savedRequest);
            } catch (err) {
              setForm(correctedForm);
              setSaveError(`应付金额已更正，但其他字段保存失败：${(err as Error).message}`);
            } finally {
              setSaving(false);
            }
          }}
        />
      )}
    </div>
  );
}

const emptyPaymentForm: PaymentRecordPayload = {
  amount: 0,
  payment_date: "",
  payer: "",
  payment_account: "",
  bank_reference: "",
  remark: "",
};

function PaymentDetailsPanel({
  batch,
  request,
  reason,
  canManage,
  onRequestChanged,
  onRefreshRequest,
  onRecentPaymentReviewed,
}: {
  batch: Batch;
  request: PaymentRequest;
  reason: string;
  canManage: boolean;
  onRequestChanged: (request: PaymentRequest) => Promise<void> | void;
  onRefreshRequest?: () => Promise<PaymentRequest | undefined>;
  onRecentPaymentReviewed?: (id: number) => void;
}) {
  const { t } = useLanguage();
  const [payments, setPayments] = useState<PaymentRecord[]>([]);
  const [summary, setSummary] = useState<PaymentSummary>({
    amount: request.amount,
    paid_amount: Number(request.paid_amount || 0),
    pending_amount: request.pending_amount,
    finance_review: request.finance_review || "未付款",
    payment_count: Number(request.payment_count || 0),
    actual_payment_date: request.actual_payment_date,
    payer: request.payer,
  });
  const [paymentForm, setPaymentForm] = useState<PaymentRecordPayload>({ ...emptyPaymentForm, payment_account: request.payment_account || "" });
  const [editingPaymentId, setEditingPaymentId] = useState<number | null>(null);
  const [paymentFormOpen, setPaymentFormOpen] = useState(false);
  const [paymentDraft, setPaymentDraft] = useState<DingtalkPaymentDraft | null>(null);
  const [recentReviewToken, setRecentReviewToken] = useState<string | null>(null);
  const [draftEvidenceKey, setDraftEvidenceKey] = useState<string>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const paymentFormRef = useRef<HTMLDivElement | null>(null);
  const paymentFormOpened = useRef(false);

  async function loadPayments(signal?: AbortSignal) {
    const suggestDingtalk = Boolean(signal && canManage && batch.status === "draft");
    const result = await api.payments(batch.id, request.id, signal, suggestDingtalk);
    if (signal?.aborted) return;
    setPayments(result.payments);
    setSummary(result.summary);
    setRecentReviewToken(result.recent_payment_review_token || null);
    if (suggestDingtalk) {
      const draft = result.dingtalk_payment_draft || null;
      setPaymentDraft(draft);
      if (draft && !paymentFormOpened.current && requestCanAddPayment({ ...request, pending_amount: result.summary.pending_amount })) {
        openNewPayment(draft);
      }
    }
  }

  useEffect(() => {
    paymentFormOpened.current = false;
    setPaymentDraft(null);
    setRecentReviewToken(null);
    setPaymentForm({ ...emptyPaymentForm, payment_account: request.payment_account || "" });
    setEditingPaymentId(null);
    setPaymentFormOpen(false);
    setDraftEvidenceKey(undefined);
  }, [batch.id, request.id]);

  useEffect(() => {
    const controller = new AbortController();
    loadPayments(controller.signal).catch((err) => {
      if (!controller.signal.aborted) setError(writeErrorMessage(err));
    });
    return () => controller.abort();
  }, [batch.id, request.id, request.payment_count, request.paid_amount]);

  useEffect(() => {
    if (!paymentFormOpen) return;
    const timer = window.setTimeout(() => paymentFormRef.current?.scrollIntoView({ behavior: "smooth", block: "start" }), 40);
    return () => window.clearTimeout(timer);
  }, [editingPaymentId, paymentFormOpen]);

  const editingPayment = payments.find((payment) => payment.id === editingPaymentId);
  const maxPayable = roundMoney(Number(summary.pending_amount || 0) + Number(editingPayment?.amount || 0));
  const canAddPayment = canManage && requestCanAddPayment({ ...request, pending_amount: maxPayable });
  const paymentProgress = Number(summary.amount || 0) > 0
    ? Math.min(100, Math.max(0, (Number(summary.paid_amount || 0) / Number(summary.amount || 0)) * 100))
    : 0;

  function resetPaymentForm() {
    setEditingPaymentId(null);
    setPaymentForm({ ...emptyPaymentForm, payment_account: request.payment_account || "" });
    setDraftEvidenceKey(undefined);
    setPaymentFormOpen(false);
  }

  function openNewPayment(draft: DingtalkPaymentDraft | null) {
    paymentFormOpened.current = true;
    setEditingPaymentId(null);
    setPaymentForm({ ...emptyPaymentForm, payment_account: request.payment_account || "",
      amount: draft?.amount ?? 0, payment_date: draft?.payment_date || "", remark: draft?.remark || "" });
    setDraftEvidenceKey(draft?.evidence_key);
    setError("");
    setPaymentFormOpen(true);
  }

  function beginCreatePayment() {
    if (canAddPayment) openNewPayment(paymentDraft);
  }

  async function confirmRecentPaymentReview() {
    if (!recentReviewToken || !onRecentPaymentReviewed) return;
    setBusy(true);
    setError("");
    try {
      await api.reviewRecentPayments(batch.id, request.id, recentReviewToken);
      setRecentReviewToken(null);
      onRecentPaymentReviewed(request.id);
    } catch (err) {
      setError(writeErrorMessage(err));
      if (isApiError(err, "RECENT_PAYMENT_REVIEW_CHANGED")) {
        await loadPayments().catch((refreshError) => setError(writeErrorMessage(refreshError)));
      }
    } finally {
      setBusy(false);
    }
  }

  function beginEdit(payment: PaymentRecord) {
    paymentFormOpened.current = true;
    setDraftEvidenceKey(undefined);
    setEditingPaymentId(payment.id);
    setPaymentForm({
      amount: payment.amount,
      payment_date: payment.payment_date || "",
      payer: payment.payer || "",
      payment_account: payment.payment_account || "",
      bank_reference: payment.bank_reference || "",
      remark: payment.remark || "",
    });
    setError("");
    setPaymentFormOpen(true);
  }

  async function savePayment() {
    if (!editingPaymentId && requestIsPaymentRefused(request)) {
      setError("该请款已拒绝付款，不能新增付款");
      return;
    }
    if (!canManage || !paymentForm.payment_date || Number(paymentForm.amount) <= 0) {
      setError("请填写有效的本次金额和付款日期");
      return;
    }
    if (Number(paymentForm.amount) > maxPayable + 0.000001) {
      setError(`本次金额不能超过 ${formatMoney(maxPayable, request.currency)}`);
      return;
    }
    if (batch.status === "archived" && !reason.trim()) {
      setError("归档后更正付款必须填写原因");
      return;
    }
    setBusy(true);
    setError("");
    try {
      const payload = {
        ...paymentForm,
        reason,
        expected_request_version: request.version,
      };
      const result = editingPaymentId
        ? await api.updatePayment(batch.id, request.id, editingPaymentId, {
            ...payload,
            expected_payment_version: Number(editingPayment?.version || 1),
          })
        : await api.createPayment(batch.id, request.id, { ...payload, dingtalk_payment_evidence_key: draftEvidenceKey });
      setPaymentDraft(null);
      resetPaymentForm();
      await loadPayments();
      await onRequestChanged(result.request);
    } catch (err) {
      if (isApiError(err, "DINGTALK_PAYMENT_DRAFT_CHANGED")) {
        setPaymentDraft(null);
        await onRefreshRequest?.();
        await loadPayments();
        setError(writeErrorMessage(err));
      } else if (isApiError(err, "VERSION_CONFLICT")) {
        await onRefreshRequest?.();
        await loadPayments();
        setError(`${writeErrorMessage(err)}；已刷新最新金额，当前付款表单已保留，请重新确认`);
      } else {
        setError(writeErrorMessage(err));
      }
    } finally {
      setBusy(false);
    }
  }

  async function removePayment(payment: PaymentRecord) {
    if (!canManage || payment.inherited || !window.confirm(`确定删除这笔 ${formatMoney(payment.amount, request.currency)} 的付款记录吗？`)) return;
    if (batch.status === "archived" && !reason.trim()) {
      setError("归档后删除付款必须填写原因");
      return;
    }
    setBusy(true);
    setError("");
    try {
      const result = await api.deletePayment(
        batch.id,
        request.id,
        payment.id,
        request.version,
        payment.version,
        reason,
      );
      if (editingPaymentId === payment.id) resetPaymentForm();
      await loadPayments();
      await onRequestChanged(result.request);
    } catch (err) {
      if (isApiError(err, "VERSION_CONFLICT")) {
        await onRefreshRequest?.();
        await loadPayments();
        setError(`${writeErrorMessage(err)}；已刷新付款明细，请重新确认`);
      } else {
        setError(writeErrorMessage(err));
      }
    } finally {
      setBusy(false);
    }
  }

  async function uploadVouchers(payment: PaymentRecord, files: FileList | null) {
    if (!files?.length || !canManage || payment.inherited) return;
    setBusy(true);
    setError("");
    try {
      for (const file of Array.from(files)) {
        await api.uploadPaymentVoucher(batch.id, request.id, payment.id, file, file.name, reason);
      }
      await loadPayments();
    } catch (err) {
      setError(writeErrorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  async function removeVoucher(payment: PaymentRecord, voucher: PaymentVoucher) {
    if (!canManage || payment.inherited) return;
    setBusy(true);
    setError("");
    try {
      await api.deletePaymentVoucher(batch.id, request.id, payment.id, voucher.id, reason);
      await loadPayments();
    } catch (err) {
      setError(writeErrorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="payment-details-box">
      <div className="section-title-row">
        <div>
          <div className="section-title">付款明细</div>
          <small>{request.dingtalk_payment_review_reason ? "以下为账面金额，核对前暂不计入待付款。" : "汇总金额和付款状态由明细自动计算"}</small>
        </div>
        <div className="payment-section-actions">
          <StatusPill value={requestPaymentStatus({ ...request, finance_review: summary.finance_review })} />
          {recentReviewToken && onRecentPaymentReviewed && <button className="ghost-button" type="button"
            disabled={busy} onClick={() => void confirmRecentPaymentReview()}>
            {t("确认已核对", "Confirmar revisión")}
          </button>}
          {canAddPayment && !paymentFormOpen && (
            <button className="primary-button" type="button" onClick={beginCreatePayment}>
              <Plus size={16} />新增付款
            </button>
          )}
        </div>
      </div>
      <div className="payment-summary-grid">
        <div><span>应付金额</span><strong>{formatMoney(summary.amount || 0, request.currency)}</strong></div>
        <div><span>累计已付</span><strong>{formatMoney(summary.paid_amount || 0, request.currency)}</strong></div>
        <div><span>{request.dingtalk_payment_review_reason ? "账面未付余额" : "待付款"}</span><strong>{formatMoney(requestOutstandingAmount({ ...request, pending_amount: summary.pending_amount }), request.currency)}</strong></div>
      </div>
      <div className="payment-detail-progress">
        <div><span>付款进度</span><strong>{paymentProgress.toFixed(1)}%</strong></div>
        <div className="payment-progress-track" role="progressbar" aria-label="请款付款进度" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Number(paymentProgress.toFixed(1))}>
          <div className="payment-progress-fill" style={{ width: `${paymentProgress}%` }} />
        </div>
      </div>
      {error && <p className="error-text payment-error">{error}</p>}
      <div className="payment-record-list">
        {payments.length === 0 && (
          <div className="empty-payment-state">
            <span>尚无付款记录</span>
            {canAddPayment && !paymentFormOpen && (
              <button className="primary-button" type="button" onClick={beginCreatePayment}>录入第一笔付款</button>
            )}
          </div>
        )}
        {payments.map((payment, index) => (
          <article className="payment-record-card" key={payment.id}>
            <div className="payment-record-head">
              <div>
                <strong>第 {index + 1} 笔 · {formatMoney(payment.amount, request.currency)}</strong>
                <span>{payment.payment_date || "日期未知"} · {payment.payer || "付款人未填写"}</span>
              </div>
              <span className={payment.inherited ? "source-badge inherited" : "source-badge"}>{paymentSourceLabel(payment.source_type)}</span>
            </div>
            <div className="payment-record-meta">
              <span>账户：{payment.payment_account || "未填写"}</span>
              <span>流水号：{payment.bank_reference || "未填写"}</span>
              <span>录入人：{payment.creator_name || "系统"}</span>
              {payment.remark && <span className="payment-remark">备注：{payment.remark}</span>}
            </div>
            <div className="payment-voucher-list">
              {payment.vouchers.map((voucher) => (
                <div className="payment-voucher" key={voucher.id}>
                  <a href={scopedApiUrl(voucher.file_url)} target="_blank" rel="noreferrer" title={voucher.original_filename || voucher.label || "付款凭证"}>
                    {voucher.voucher_type === "image" ? (
                      <img src={scopedApiUrl(voucher.file_url)} alt={voucher.original_filename || "付款凭证"} />
                    ) : (
                      <span className="pdf-voucher">PDF</span>
                    )}
                  </a>
                  <span>{voucher.original_filename || voucher.label || "付款凭证"}</span>
                  {canManage && !payment.inherited && (
                    <button type="button" onClick={() => removeVoucher(payment, voucher)} disabled={busy}>删除</button>
                  )}
                </div>
              ))}
              {canManage && !payment.inherited && (
                <label className="voucher-upload-button">
                  <Upload size={15} />
                  上传凭证
                  <input
                    type="file"
                    multiple
                    accept="image/png,image/jpeg,image/webp,image/gif,image/bmp,application/pdf"
                    onChange={(event) => {
                      uploadVouchers(payment, event.target.files);
                      event.currentTarget.value = "";
                    }}
                    disabled={busy}
                  />
                </label>
              )}
            </div>
            {canManage && !payment.inherited && (
              <div className="payment-record-actions">
                <button className="ghost-button" type="button" onClick={() => beginEdit(payment)} disabled={busy}>编辑</button>
                <button className="danger-button" type="button" onClick={() => removePayment(payment)} disabled={busy}>删除</button>
              </div>
            )}
          </article>
        ))}
      </div>
      {canManage && paymentFormOpen && (Boolean(editingPaymentId) || !requestIsPaymentRefused(request)) && (
        <div className="payment-entry-form" ref={paymentFormRef}>
          <div className="payment-form-title span-2">
            <div><strong>{editingPaymentId ? "编辑付款" : "新增付款"}</strong>
              <span>{draftEvidenceKey
                ? t("已带入钉钉付款信息，核对后保存", "Datos de DingTalk cargados. Revísalos antes de guardar.")
                : "金额和付款日期为必填项"}</span></div>
            <button className="ghost-button" type="button" onClick={() => resetPaymentForm()} disabled={busy}>取消</button>
          </div>
          <label>
            本次金额（最大 {formatMoney(maxPayable, request.currency)}）
            <input type="number" min="0.01" max={maxPayable} step="0.01" value={paymentForm.amount || ""} onChange={(event) => setPaymentForm({ ...paymentForm, amount: Number(event.target.value) })} />
          </label>
          <label>
            付款日期
            <input type="date" value={paymentForm.payment_date} onChange={(event) => setPaymentForm({ ...paymentForm, payment_date: event.target.value })} />
          </label>
          <label>
            付款人
            <input value={paymentForm.payer || ""} onChange={(event) => setPaymentForm({ ...paymentForm, payer: event.target.value })} />
          </label>
          <label>
            付款账户
            <input value={paymentForm.payment_account || ""} onChange={(event) => setPaymentForm({ ...paymentForm, payment_account: event.target.value })} />
          </label>
          <label>
            银行流水号
            <input value={paymentForm.bank_reference || ""} onChange={(event) => setPaymentForm({ ...paymentForm, bank_reference: event.target.value })} />
          </label>
          <label className="span-2">
            备注
            <textarea value={paymentForm.remark || ""} onChange={(event) => setPaymentForm({ ...paymentForm, remark: event.target.value })} />
          </label>
          <div className="payment-entry-actions span-2">
            <button className="primary-button" type="button" onClick={savePayment} disabled={busy || maxPayable <= 0}>
              <Save size={16} />{busy ? "保存中" : editingPaymentId ? "保存付款修改" : "新增付款"}
            </button>
          </div>
        </div>
      )}
    </section>
  );
}

function ImagePreviewDialog({
  images,
  index,
  onIndexChange,
  onClose,
}: {
  images: AttachmentLink[];
  index: number;
  onIndexChange: (index: number) => void;
  onClose: () => void;
}) {
  const imageCount = images.length;
  const activeIndex = imageCount ? Math.min(Math.max(index, 0), imageCount - 1) : 0;
  const activeImage = images[activeIndex];
  const canMove = imageCount > 1;

  function move(delta: number) {
    if (!canMove) return;
    onIndexChange((activeIndex + delta + imageCount) % imageCount);
  }

  useEffect(() => {
    function handleKeyDown(event: globalThis.KeyboardEvent) {
      if (event.key === "Escape") {
        onClose();
      } else if (event.key === "ArrowLeft") {
        move(-1);
      } else if (event.key === "ArrowRight") {
        move(1);
      }
    }
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [activeIndex, imageCount, onClose]);

  if (!activeImage) return null;

  return (
    <div className="image-preview-backdrop" role="dialog" aria-modal="true" aria-label="图片预览" onMouseDown={onClose}>
      <div className="image-preview-panel" onMouseDown={(event) => event.stopPropagation()}>
        <div className="image-preview-head">
          <strong>{attachmentTitle(activeImage, "图片附件")}</strong>
          <div className="image-preview-actions">
            {canMove && <span className="image-preview-count">{activeIndex + 1} / {imageCount}</span>}
            <button className="ghost-button" type="button" onClick={onClose}>关闭</button>
          </div>
        </div>
        <div className="image-preview-body">
          {canMove && (
            <button className="image-nav-button prev" type="button" aria-label="上一张图片" title="上一张图片" onClick={() => move(-1)}>
              <ChevronLeft size={22} />
            </button>
          )}
          <img src={attachmentImageUrl(activeImage)} alt={attachmentTitle(activeImage, "图片预览")} />
          {canMove && (
            <button className="image-nav-button next" type="button" aria-label="下一张图片" title="下一张图片" onClick={() => move(1)}>
              <ChevronRight size={22} />
            </button>
          )}
        </div>
      </div>
    </div>
  );
}

function ArchiveView({
  user,
  batches,
  selectedBatch,
  setSelectedBatchId,
  onOpenBatch,
  reloadBatches,
  setMessage,
}: {
  user: User;
  batches: Batch[];
  selectedBatch: Batch | null;
  setSelectedBatchId: (id: number) => void;
  onOpenBatch: (id: number) => void;
  reloadBatches: () => Promise<void>;
  setMessage: (message: string) => void;
}) {
  const isSmallScreen = useSmallScreen();
  const [logs, setLogs] = useState<AuditLog[]>([]);
  const [mobileLogBatch, setMobileLogBatch] = useState<Batch | null>(null);

  async function archive() {
    if (!selectedBatch) return;
    await api.archive(selectedBatch.id, selectedBatch.version);
    await reloadBatches();
    setMessage("批次已归档");
  }

  async function loadLogs(batch: Batch, openMobile = false) {
    const res = await api.audit(batch.id);
    setLogs(res.logs);
    setSelectedBatchId(batch.id);
    if (openMobile) setMobileLogBatch(batch);
  }

  async function deleteDraft(batch: Batch) {
    if (batch.status !== "draft") return;
    if (!window.confirm(`确定删除草稿批次“${batch.name}”吗？删除后该批次下的请款、付款明细和附件凭证也会删除。`)) return;
    await api.deleteBatch(batch.id, batch.version);
    if (selectedBatch?.id === batch.id) setLogs([]);
    await reloadBatches();
    setMessage("草稿批次已删除");
  }

  return (
    <div className={user.role === "business" ? "" : "two-column"}>
      <section className="content-panel">
        {isSmallScreen ? (
          <div className="mobile-archive-list" aria-label="历史批次">
            {batches.map((batch) => (
              <article className="mobile-archive-card" key={batch.id}>
                <header>
                  <div><strong>{batch.name}</strong><span>{formatDateRange(batch.start_date, batch.end_date)}</span></div>
                  <StatusPill value={batch.status === "archived" ? "已归档" : "草稿"} />
                </header>
                <div className="mobile-archive-metrics">
                  <div><span>记录</span><strong>{batch.request_count || 0} 条</strong></div>
                  <div><span>应付</span><strong>{formatMoney(batch.total_amount || 0)}</strong></div>
                  <div><span>已付</span><strong>{formatMoney(batch.total_paid_amount || 0)}</strong></div>
                  <div><span>待付</span><strong>{formatMoney(batch.total_pending_amount || 0)}</strong></div>
                </div>
                <footer>
                  <button className="primary-button" type="button" onClick={() => onOpenBatch(batch.id)}>查看批次</button>
                  <button className="ghost-button" type="button" onClick={() => window.open(scopedApiUrl(`/api/batches/${batch.id}/export.xlsx`), "_blank", "noopener")}>
                    <Download size={15} />导出
                  </button>
                  {user.role !== "business" && (
                    <button className="ghost-button" type="button" onClick={() => void loadLogs(batch, true)}>
                      <History size={15} />日志
                    </button>
                  )}
                </footer>
              </article>
            ))}
          </div>
        ) : (
        <div className="table-wrap">
          <table className="data-table">
            <thead>
              <tr>
                <th>批次</th>
                <th>期间</th>
                <th>状态</th>
                <th>记录数</th>
                <th>应付金额</th>
                <th>已支付金额</th>
                <th>待付款金额</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {batches.map((batch) => (
                <tr key={batch.id} onClick={() => setSelectedBatchId(batch.id)}>
                  <td>{batch.name}</td>
                  <td>{batch.start_date} 至 {batch.end_date}</td>
                  <td><StatusPill value={batch.status === "archived" ? "已归档" : "草稿"} /></td>
                  <td>{batch.request_count || 0}</td>
                  <td className="amount">{formatMoney(batch.total_amount || 0)}</td>
                  <td className="amount">{formatMoney(batch.total_paid_amount || 0)}</td>
                  <td className="amount">{formatMoney(batch.total_pending_amount || 0)}</td>
                  <td className="action-cell">
                    <button className="ghost-button" onClick={(event) => {
                      event.stopPropagation();
                      window.open(scopedApiUrl(`/api/batches/${batch.id}/export.xlsx`), "_blank", "noopener");
                    }}>
                      <Download size={15} />
                      导出
                    </button>
                    {user.role !== "business" && (
                      <button className="ghost-button" onClick={(event) => {
                        event.stopPropagation();
                        void loadLogs(batch);
                      }}>
                        <History size={15} />
                        日志
                      </button>
                    )}
                    {!user.permission_preview && batch.status === "draft" && isPrivilegedRole(user.role) && (
                      <button className="danger-button" onClick={(event) => {
                        event.stopPropagation();
                        deleteDraft(batch);
                      }}>
                        <Trash2 size={15} />
                        删除草稿
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        )}
      </section>
      {user.role !== "business" && !isSmallScreen && (
        <section className="side-panel">
          <button className="primary-button" onClick={archive} disabled={user.permission_preview || !selectedBatch || selectedBatch.status === "archived"}>
            <Archive size={16} />
            归档当前批次
          </button>
          <div className="section-title">操作日志</div>
          <div className="audit-list">
            {logs.map((log) => (
              <div key={log.id} className="audit-item">
                <strong>{auditActionLabel(log.action)}</strong>
                <span>{log.actor_name || "系统"} · {log.created_at}</span>
                {auditDetail(log) && <p>{auditDetail(log)}</p>}
                {log.reason && <p>{log.reason}</p>}
              </div>
            ))}
          </div>
        </section>
      )}
      {mobileLogBatch && (
        <Modal title={`${mobileLogBatch.name} · 操作日志`} onClose={() => setMobileLogBatch(null)} className="mobile-audit-modal">
          <div className="audit-list mobile-audit-list">
            {logs.length === 0 && <div className="mobile-request-empty">该批次暂无操作日志。</div>}
            {logs.map((log) => (
              <div key={log.id} className="audit-item">
                <strong>{auditActionLabel(log.action)}</strong>
                <span>{log.actor_name || "系统"} · {log.created_at}</span>
                {auditDetail(log) && <p>{auditDetail(log)}</p>}
                {log.reason && <p>{log.reason}</p>}
              </div>
            ))}
          </div>
        </Modal>
      )}
    </div>
  );
}

function auditActionLabel(action: string) {
  const labels: Record<string, string> = {
    "external_expenses.metadata_sync": "钉钉状态同步",
    "external_expenses.sync_timing": "钉钉同步耗时",
    "payment.auto_create_from_dingtalk": "钉钉流程自动生成付款",
  };
  return labels[action] || action;
}

function auditDetail(log: AuditLog) {
  if (log.action !== "external_expenses.metadata_sync" || !log.new_value || typeof log.new_value !== "object") return "";
  const value = log.new_value as Partial<{
    matched: number;
    unmatched: number;
    conflicts: number;
    updated_requests: number;
    workflow_events: number;
    payment_candidates: number;
    auto_payments: number;
    review_required: number;
    auto_payment_mode: string;
  }>;
  const paymentText = value.auto_payment_mode === "preview"
    ? `候选付款 ${Number(value.payment_candidates || 0)} 笔`
    : `自动付款 ${Number(value.auto_payments || 0)} 笔`;
  return `匹配 ${Number(value.matched || 0)} 个单号，未匹配 ${Number(value.unmatched || 0)} 个，来源冲突 ${Number(value.conflicts || 0)} 个，流程事件 ${Number(value.workflow_events || 0)} 条，${paymentText}，待核对 ${Number(value.review_required || 0)} 条，更新 ${Number(value.updated_requests || 0)} 条请款`;
}

function SheetPermissionPicker({
  options,
  states = {},
  changes,
  onChange,
  originalPermissions = [],
  legacyPermissions = [],
  unmappedPermissions = [],
  onLegacyChange,
  disabled = false,
}: {
  options: string[];
  states?: Record<string, SheetGroupPermissionState>;
  changes: SheetGroupChanges;
  onChange: (changes: SheetGroupChanges) => void;
  originalPermissions?: string[];
  legacyPermissions?: string[];
  unmappedPermissions?: string[];
  onLegacyChange?: (permissions: string[]) => void;
  disabled?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const triggerRef = useRef<HTMLButtonElement | null>(null);
  const popoverRef = useRef<HTMLDivElement | null>(null);
  const [popoverPosition, setPopoverPosition] = useState({ top: 0, left: 0, width: 320, maxHeight: 320 });
  const allOptions = Array.from(new Set(options));
  const partialCount = allOptions.filter((group) => sheetGroupPermissionState(group, states, changes) === "partial").length;
  const selectedCount = allOptions.filter((group) => sheetGroupPermissionState(group, states, changes) !== "none").length;
  const legacyOptions = unmappedPermissions.filter((permission) => originalPermissions.includes(permission));

  function updatePopoverPosition() {
    const trigger = triggerRef.current;
    if (!trigger) return;
    const rect = trigger.getBoundingClientRect();
    const viewportPadding = 12;
    const width = Math.min(420, Math.max(280, window.innerWidth - viewportPadding * 2));
    const left = Math.min(
      Math.max(viewportPadding, rect.left),
      Math.max(viewportPadding, window.innerWidth - width - viewportPadding),
    );
    const spaceBelow = window.innerHeight - rect.bottom - viewportPadding;
    const spaceAbove = rect.top - viewportPadding;
    const openAbove = spaceBelow < 180 && spaceAbove > spaceBelow;
    const maxHeight = Math.max(140, Math.min(320, openAbove ? spaceAbove - 6 : spaceBelow - 6));
    const top = openAbove
      ? Math.max(viewportPadding, rect.top - maxHeight - 4)
      : rect.bottom + 4;
    setPopoverPosition({ top, left, width, maxHeight });
  }

  useEffect(() => {
    if (disabled) setOpen(false);
  }, [disabled]);

  useEffect(() => {
    if (!open) return;
    updatePopoverPosition();
    const handlePointerDown = (event: PointerEvent) => {
      const target = event.target as Node;
      if (triggerRef.current?.contains(target) || popoverRef.current?.contains(target)) return;
      setOpen(false);
    };
    const handleKeyDown = (event: globalThis.KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        setOpen(false);
        triggerRef.current?.focus();
      }
    };
    window.addEventListener("pointerdown", handlePointerDown);
    window.addEventListener("keydown", handleKeyDown);
    window.addEventListener("resize", updatePopoverPosition);
    window.addEventListener("scroll", updatePopoverPosition, true);
    return () => {
      window.removeEventListener("pointerdown", handlePointerDown);
      window.removeEventListener("keydown", handleKeyDown);
      window.removeEventListener("resize", updatePopoverPosition);
      window.removeEventListener("scroll", updatePopoverPosition, true);
    };
  }, [open]);

  return (
    <div className="sheet-permission-picker">
      <button
        ref={triggerRef}
        className="sheet-permission-trigger"
        type="button"
        aria-haspopup="dialog"
        aria-expanded={open}
        disabled={disabled}
        onClick={() => setOpen((current) => !current)}
      >
        {disabled ? "角色可查看全部分组" : allOptions.length
          ? `已授权 ${selectedCount} 个分组${partialCount ? `（${partialCount} 个部分授权）` : ""}`
          : "分组权限暂不可用"}
      </button>
      {!disabled && legacyOptions.length > 0 && <small className="muted-text">另有 {legacyOptions.length} 项历史单独授权</small>}
      {!disabled && open && createPortal(
        <div
          ref={popoverRef}
          className="sheet-permission-options"
          role="dialog"
          aria-label="选择可访问的公司分组"
          style={popoverPosition}
        >
          {allOptions.length === 0 && <span className="muted-text">暂时无法读取分组，已有权限保持不变。</span>}
          {partialCount > 0 && <small className="muted-text">部分授权保留原有范围；勾选可授权整个分组，也可直接撤销。</small>}
          {allOptions.map((group) => {
            const state = sheetGroupPermissionState(group, states, changes);
            return (
              <div key={group} style={{ display: "flex", alignItems: "center", gap: 4 }}>
                <label style={{ flex: 1 }}>
                  <input
                    type="checkbox"
                    checked={state === "all"}
                    aria-checked={state === "partial" ? "mixed" : state === "all"}
                    ref={(element) => { if (element) element.indeterminate = state === "partial"; }}
                    onChange={(event) => onChange(changeSheetGroupPermission(changes, group, event.target.checked))}
                  />
                  <span title={group}>{group}{state === "partial" && <small className="muted-text"> · 保留原有范围</small>}</span>
                </label>
                {state === "partial" && <button type="button" className="ghost-button" aria-label={`撤销${group}权限`} onClick={() => onChange(changeSheetGroupPermission(changes, group, false))}>撤销</button>}
              </div>
            );
          })}
          {Object.keys(changes).length > 0 && <button type="button" className="ghost-button" onClick={() => onChange({})}>恢复原分组权限</button>}
          {legacyOptions.length > 0 && onLegacyChange && <details>
            <summary>历史单独授权（{legacyOptions.length}）</summary>
            <small className="muted-text">这些历史授权已保留。取消勾选可撤销，保存前可恢复。</small>
            {legacyOptions.map((permission) => <label key={permission}>
              <input
                type="checkbox"
                checked={legacyPermissions.includes(permission)}
                onChange={(event) => onLegacyChange(changeLegacySheetPermission(originalPermissions, legacyPermissions, permission, event.target.checked))}
              />
              <span title={permission}>{permission}</span>
            </label>)}
          </details>}
        </div>,
        document.body,
      )}
    </div>
  );
}

function AdminView({ user, workspace, authMode, setMessage }: {
  user: User; workspace: AppWorkspace; authMode: AuthMode; setMessage: (message: string) => void;
}) {
  const { t } = useLanguage();
  const canAssignRegions = user.role === "admin";
  const accountIdLabel = authMode === "eims" ? t("绑定 ID", "ID de vinculación") : t("账号 ID", "ID de cuenta");
  type UserDraft = {
    dingtalk_user_id: string;
    role: UserRole;
    display_name: string;
    active: boolean;
    password: string;
  };
  type UserForm = UserDraft & {
    username: string;
    access: WorkspaceAccessDraft;
    groupChanges: SheetGroupChanges;
  };
  type AccessEdit = {
    user: AdminUser;
    access: WorkspaceAccessDraft;
    area: AppWorkspace;
    legacyPermissions: string[];
    groupChanges: SheetGroupChanges;
  };
  const [users, setUsers] = useState<AdminUser[]>([]);
  const [availableSheetGroups, setAvailableSheetGroups] = useState<string[]>([]);
  const [mexicoSheets, setMexicoSheets] = useState<MexicoCompanySheet[]>([]);
  const [accessEdit, setAccessEdit] = useState<AccessEdit | null>(null);
  const [accessBusy, setAccessBusy] = useState(false);
  const [accessError, setAccessError] = useState("");
  const [invalidAccessField, setInvalidAccessField] = useState<WorkspaceAccessInvalidField>();
  const emptyUserForm = (): UserForm => ({
    username: "",
    password: authMode === "eims" ? "" : "Yuewei123",
    dingtalk_user_id: "",
    role: "business",
    display_name: "",
    active: true,
    access: workspaceAccessDraft(),
    groupChanges: {},
  });
  const [userForm, setUserForm] = useState<UserForm>(emptyUserForm);
  const [createDialogOpen, setCreateDialogOpen] = useState(false);
  const [creatingUser, setCreatingUser] = useState(false);
  const [createUserError, setCreateUserError] = useState("");
  const [createAccessArea, setCreateAccessArea] = useState<AppWorkspace>("china");
  const [invalidCreateField, setInvalidCreateField] = useState<WorkspaceAccessInvalidField>();
  const [userDrafts, setUserDrafts] = useState<Record<number, UserDraft>>({});
  const [userQuery, setUserQuery] = useState("");
  const visibleUsers = useMemo(() => {
    const query = userQuery.trim().toLowerCase();
    if (!query) return users;
    return users.filter((item) => {
      const roleLabel = roleLabels[item.role] || item.role;
      return [
        String(item.id),
        item.username,
        item.display_name,
        item.role,
        roleLabel,
        item.mexico_access_scope,
        item.mexico_identity_name,
        item.china_access && "中国 China",
        item.mexico_access_scope !== "none" && "墨西哥 México",
        ...(item.sheet_permissions || []),
        ...Object.entries(item.sheet_group_states || {}).filter(([, state]) => state !== "none").map(([group]) => group),
      ]
        .some((value) => String(value || "").toLowerCase().includes(query));
    });
  }, [users, userQuery]);

  function draftForUser(item: AdminUser): UserDraft {
    return {
      display_name: item.display_name,
      dingtalk_user_id: item.dingtalk_user_id || "",
      role: item.role,
      active: item.active,
      password: "",
    };
  }

  async function load(preserveDrafts = false) {
    const userRes = await api.users();
    setUsers(userRes.users);
    setAvailableSheetGroups(userRes.available_sheet_groups || []);
    setMexicoSheets(userRes.available_mexico_sheets);
    setUserDrafts((previous) => Object.fromEntries(userRes.users.map((item) => [
      item.id, (preserveDrafts && previous[item.id]) || draftForUser(item),
    ])));
  }

  useEffect(() => {
    load().catch((err) => setMessage((err as Error).message));
  }, []);

  function openCreateUserDialog() {
    setUserForm(emptyUserForm());
    setCreateUserError("");
    setInvalidCreateField(undefined);
    setCreateAccessArea("china");
    setCreateDialogOpen(true);
  }

  function closeCreateUserDialog() {
    if (creatingUser) return;
    setCreateDialogOpen(false);
    setCreateUserError("");
  }

  async function createUser(event: FormEvent) {
    event.preventDefault();
    const username = userForm.username.trim();
    const displayName = userForm.display_name.trim();
    if (!username) {
      setCreateUserError("请输入账号");
      return;
    }
    if (!displayName) {
      setCreateUserError("请输入姓名");
      return;
    }
    if (authMode !== "eims" && userForm.password.length < 6) {
      setCreateUserError("初始密码至少需要 6 位");
      return;
    }
    const accessError = validateWorkspaceAccess(userForm.access, userForm.role);
    if (accessError) {
      setInvalidCreateField(accessError.field);
      if (accessError.field !== "workspace") setCreateAccessArea("mexico");
      setCreateUserError(t(accessError.zh, accessError.es));
      return;
    }
    setCreatingUser(true);
    setCreateUserError("");
    try {
      await api.createUser({
        role: userForm.role,
        active: userForm.active,
        password: authMode === "eims" ? undefined : userForm.password,
        dingtalk_user_id: authMode === "hybrid" ? userForm.dingtalk_user_id.trim() || null : undefined,
        username,
        display_name: displayName,
        sheet_permissions: [],
        sheet_group_changes: userForm.role === "business" ? userForm.groupChanges : {},
        ...workspaceAccessPayload(userForm.access),
      });
      await load();
      setCreateDialogOpen(false);
      setUserForm(emptyUserForm());
      setMessage("用户已创建");
    } catch (err) {
      setCreateUserError((err as Error).message);
    } finally {
      setCreatingUser(false);
    }
  }

  function updateUserDraft(id: number, patch: Partial<UserDraft>) {
    const current = userDrafts[id];
    if (!current) return;
    setUserDrafts({ ...userDrafts, [id]: { ...current, ...patch } });
  }

  async function saveUser(item: AdminUser) {
    const draft = userDrafts[item.id];
    if (!draft) return;
    const dingtalkUserId = draft.dingtalk_user_id.trim() || null;
    const result = await api.updateUser(item.id, {
      display_name: draft.display_name,
      ...(authMode === "hybrid" && dingtalkUserId !== (item.dingtalk_user_id || null) ? { dingtalk_user_id: dingtalkUserId } : {}),
      role: draft.role,
      active: draft.active,
      ...(draft.password ? { password: draft.password } : {}),
    });
    if (result.session_revoked) {
      window.location.replace("/?logged_out=binding_changed");
      return;
    }
    await load();
    setMessage(draft.password ? "用户已保存，密码已修改" : "用户已保存");
  }

  function openAccess(item: AdminUser) {
    setAccessError("");
    setInvalidAccessField(undefined);
    setAccessEdit({ user: item, access: workspaceAccessDraft(item), area: workspace, legacyPermissions: item.sheet_permissions, groupChanges: {} });
  }

  function previewAccount(item: AdminUser, preferred: AppWorkspace = workspace) {
    if (!canAssignRegions || !item.active || item.role === "admin") return;
    const query = new URLSearchParams({ preview_user_id: String(item.id), workspace: preferred });
    window.location.assign("?" + query.toString());
  }

  async function saveAccess(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!accessEdit || accessBusy || accessEdit.user.role === "admin") return;
    const { user: target, access, area, legacyPermissions, groupChanges } = accessEdit;
    const validation = validateWorkspaceAccess(access, target.role);
    if (validation) {
      setInvalidAccessField(validation.field);
      if (validation.field !== "workspace") setAccessEdit((current) => current && { ...current, area: "mexico" });
      setAccessError(t(validation.zh, validation.es));
      return;
    }
    const sheetPatch = target.role === "business" ? sheetPermissionPatch(target.sheet_permissions, legacyPermissions, groupChanges) : {};
    if (!canAssignRegions && Object.keys(sheetPatch).length === 0) {
      setAccessEdit(null);
      return;
    }
    setAccessBusy(true);
    setAccessError("");
    try {
      await api.updateUser(target.id, { ...sheetPatch, ...(canAssignRegions ? workspaceAccessPayload(access) : {}) });
      const submitter = (event.nativeEvent as SubmitEvent).submitter;
      if (submitter instanceof HTMLButtonElement && submitter.value === "preview") {
        const previewWorkspace = access.china && (!access.mexico || area === "china") ? "china" : "mexico";
        previewAccount(target, previewWorkspace);
      }
      else {
        await load(true);
        setAccessEdit(null);
        setMessage(t("权限已保存", "Permisos guardados"));
      }
    } catch (error) {
      setAccessError((error as Error).message);
    } finally {
      setAccessBusy(false);
    }
  }

  async function toggleUserActive(item: User) {
    const nextActive = !item.active;
    if (!window.confirm(`确定${nextActive ? "启用" : "停用"} ${item.username} 吗？`)) return;
    await api.updateUser(item.id, { active: nextActive });
    await load();
    setMessage(nextActive ? "用户已启用" : "用户已停用");
  }

  async function resetPassword(item: User) {
    if (!window.confirm(`确定将 ${item.username} 的密码重置为 123456 吗？`)) return;
    await api.resetUserPassword(item.id);
    await load();
    setMessage("密码已重置为 123456");
  }

  async function deleteUser(item: User) {
    if (!window.confirm(`确定删除 ${item.username} 吗？删除后该用户会从列表隐藏且不能登录。`)) return;
    await api.deleteUser(item.id);
    await load();
    setMessage("用户已删除");
  }

  return (
    <div className="admin-page">
      <section className="content-panel">
        <div className="section-title-row admin-users-header">
          <div>
            <div className="section-title">用户</div>
            <small>共 {users.length} 个用户，在列表中维护已有账号</small>
          </div>
          <button className="primary-button" type="button" onClick={openCreateUserDialog}>
            <Plus size={16} />新增用户
          </button>
        </div>
        <div className="admin-user-tools">
          <div className="search-box">
            <Search size={16} />
            <input value={userQuery} onChange={(event) => setUserQuery(event.target.value)} placeholder={t("搜索账号、姓名、角色或工作台", "Buscar cuenta, nombre, rol o espacio")} />
          </div>
        </div>
        <div className="table-wrap">
          <table className="data-table">
            <thead><tr><th>{accountIdLabel}</th><th>账号</th><th>姓名</th>{authMode === "hybrid" && <th>钉钉员工 UserID</th>}<th>角色</th><th>{t("工作台", "Espacio de trabajo")}</th><th>{t("数据范围", "Alcance")}</th><th>状态</th>{authMode !== "eims" && <th>修改密码</th>}<th>操作</th></tr></thead>
            <tbody>
              {visibleUsers.map((item) => {
                const draft = userDrafts[item.id] || draftForUser(item);
                return (
                  <tr key={item.id}>
                    <td><button className="ghost-button" type="button" title={authMode === "eims" ? "复制 EIMS 绑定 ID" : "复制账号 ID"} onClick={() => {
                      const idMessage = `${accountIdLabel} ${item.id}`;
                      if (!navigator.clipboard?.writeText) {
                        setMessage(idMessage);
                        return;
                      }
                      navigator.clipboard.writeText(String(item.id))
                        .then(() => setMessage(`${t("已复制", "Copiado")} · ${idMessage}`))
                        .catch(() => setMessage(idMessage));
                    }}>{item.id}</button></td>
                    <td>{item.username}</td>
                    <td><input value={draft.display_name} onChange={(event) => updateUserDraft(item.id, { display_name: event.target.value })} /></td>
                    {authMode === "hybrid" && <td><input
                      aria-label="钉钉员工 UserID"
                      placeholder="未绑定"
                      value={draft.dingtalk_user_id}
                      onChange={(event) => updateUserDraft(item.id, { dingtalk_user_id: event.target.value })}
                    /></td>}
                    <td>
                      <select value={draft.role} onChange={(event) => updateUserDraft(item.id, { role: event.target.value as UserRole })}>
                        {Object.entries(roleLabels).filter(([value]) => canAssignRegions || value !== "admin").map(([value, label]) => <option key={value} value={value}>{label}</option>)}
                      </select>
                    </td>
                    <td>
                      <div className="workspace-access-badges">
                        {item.china_access && <span className="china">{t("中国", "China")}</span>}
                        {item.mexico_access_scope !== "none" && <span className="mexico">{t("墨西哥", "México")}</span>}
                      </div>
                    </td>
                    <td className="admin-access-summary">
                      {item.china_access && <span>{t("中国", "China")} · {item.role === "business"
                        ? t("按授权 Sheet", "Hojas asignadas") : roleLabels[item.role]}</span>}
                      {item.mexico_access_scope !== "none" && <span>{t("墨西哥", "México")} · {item.mexico_access_scope === "participant"
                        ? t("仅本人参与", "Solo participación propia") : t("所有人的审批", "Todo el equipo")}
                        {item.mexico_sheet_ids !== null && " · " + t(item.mexico_sheet_ids.length + " 个 Sheet", item.mexico_sheet_ids.length + " hojas")}
                        {item.mexico_sheet_manage && " · " + t("可维护 Sheet", "Gestiona hojas")}</span>}
                    </td>
                    <td>
                      <label className="inline-check">
                        <input type="checkbox" checked={draft.active} onChange={(event) => updateUserDraft(item.id, { active: event.target.checked })} />
                        {draft.active ? "启用" : "停用"}
                      </label>
                    </td>
                    {authMode !== "eims" && <td><input type="password" placeholder="输入新密码，留空不改" value={draft.password} onChange={(event) => updateUserDraft(item.id, { password: event.target.value })} /></td>}
                    <td className="table-actions">
                      <button className="ghost-button" type="button" onClick={() => openAccess(item)}>
                        {item.role === "admin" ? t("查看权限", "Ver permisos") : t("配置权限", "Configurar permisos")}
                      </button>
                      {canAssignRegions && item.active && item.role !== "admin" && <button className="ghost-button" type="button" onClick={() => previewAccount(item)}>
                        <Eye size={15} />{t("预览工作台", "Vista previa")}
                      </button>}
                      <button className="ghost-button" type="button" onClick={() => saveUser(item).catch((error) => setMessage((error as Error).message))}>保存</button>
                      {authMode !== "eims" && <button className="ghost-button" type="button" onClick={() => resetPassword(item)}>重置密码</button>}
                      <button className="ghost-button" type="button" onClick={() => toggleUserActive(item)}>{item.active ? "停用" : "启用"}</button>
                      <button className="ghost-button danger-button" type="button" onClick={() => deleteUser(item)}>删除</button>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </section>
      {accessEdit && (
        <Modal title={t("配置权限", "Configurar permisos") + " · " + accessEdit.user.display_name}
          onClose={() => setAccessEdit(null)} closeDisabled={accessBusy} className="workspace-access-modal">
          <form onSubmit={saveAccess}>
            <WorkspaceAccessFields
              draft={accessEdit.access} role={accessEdit.user.role} canAssignRegions={canAssignRegions}
              area={accessEdit.area} invalidField={invalidAccessField}
              onAreaChange={(area) => {
                setInvalidAccessField(undefined);
                setAccessEdit((current) => current && { ...current, area });
              }}
              sheets={mexicoSheets} onChange={(access) => {
                setInvalidAccessField(undefined);
                setAccessError("");
                setAccessEdit((current) => current && { ...current, access });
              }}
              chinaSettings={<SheetPermissionPicker
                options={availableSheetGroups} states={accessEdit.user.sheet_group_states} changes={accessEdit.groupChanges}
                originalPermissions={accessEdit.user.sheet_permissions} legacyPermissions={accessEdit.legacyPermissions}
                unmappedPermissions={accessEdit.user.unmapped_sheet_permissions} disabled={accessEdit.user.role !== "business"}
                onChange={(groupChanges) => setAccessEdit((current) => current && { ...current, groupChanges })}
                onLegacyChange={(legacyPermissions) => setAccessEdit((current) => current && { ...current, legacyPermissions })}
              />}
            />
            {accessError && <p className="error-text" role="alert">{accessError}</p>}
            {accessEdit.user.role !== "admin" && (
              <div className="create-user-actions">
                <button type="button" className="ghost-button" disabled={accessBusy} onClick={() => setAccessEdit(null)}>
                  {t("取消", "Cancelar")}
                </button>
                {canAssignRegions && accessEdit.user.active && <button type="submit" value="preview" className="ghost-button" disabled={accessBusy}>
                  <Eye size={15} />{t("保存并预览", "Guardar y previsualizar")}
                </button>}
                <button type="submit" value="save" className="primary-button" disabled={accessBusy}>{t("保存权限", "Guardar permisos")}</button>
              </div>
            )}
          </form>
        </Modal>
      )}
      {createDialogOpen && (
        <Modal title="新增用户" onClose={closeCreateUserDialog} className="create-user-modal">
          <form className="create-user-form" onSubmit={createUser}>
            <p className="form-hint span-2">{authMode === "eims" ? "创建本地账号并设置权限，然后将生成的绑定 ID 配置到 EIMS。" : "创建登录账号并设置角色。业务人员只能查看已授权的 Sheet。"}</p>
            <label>
              账号
              <input
                autoFocus
                autoComplete="off"
                placeholder="请输入登录账号"
                value={userForm.username}
                onChange={(event) => setUserForm({ ...userForm, username: event.target.value })}
                disabled={creatingUser}
              />
            </label>
            <label>
              姓名
              <input
                autoComplete="off"
                placeholder="请输入用户姓名"
                value={userForm.display_name}
                onChange={(event) => setUserForm({ ...userForm, display_name: event.target.value })}
                disabled={creatingUser}
              />
            </label>
            {authMode === "hybrid" && <label>
              钉钉员工 UserID
              <input
                autoComplete="off"
                placeholder="选填"
                value={userForm.dingtalk_user_id}
                onChange={(event) => setUserForm({ ...userForm, dingtalk_user_id: event.target.value })}
                disabled={creatingUser}
              />
            </label>}
            {authMode !== "eims" && <label>
              初始密码
              <input
                type="password"
                autoComplete="new-password"
                placeholder="至少 6 位"
                value={userForm.password}
                onChange={(event) => setUserForm({ ...userForm, password: event.target.value })}
                disabled={creatingUser}
              />
              <small>默认密码为 Yuewei123，用户登录后可以自行修改。</small>
            </label>}
            <label>
              角色
              <select
                value={userForm.role}
                onChange={(event) => {
                  const role = event.target.value as UserRole;
                  setUserForm({
                    ...userForm,
                    role,
                    groupChanges: role === "business" ? userForm.groupChanges : {},
                    access: role === "admin" ? workspaceAccessDraft() : userForm.access,
                  });
                }}
                disabled={creatingUser}
              >
                {Object.entries(roleLabels).filter(([value]) => canAssignRegions || value !== "admin").map(([value, label]) => <option key={value} value={value}>{label}</option>)}
              </select>
            </label>
            <div className="span-2">
              <WorkspaceAccessFields
                draft={userForm.access} role={userForm.role} canAssignRegions={canAssignRegions}
                area={createAccessArea} invalidField={invalidCreateField}
                onAreaChange={setCreateAccessArea}
                sheets={mexicoSheets} onChange={(access) => {
                  setInvalidCreateField(undefined);
                  setCreateUserError("");
                  setUserForm((current) => ({ ...current, access }));
                }}
                chinaSettings={<SheetPermissionPicker options={availableSheetGroups} changes={userForm.groupChanges}
                  disabled={userForm.role !== "business"} onChange={(groupChanges) => setUserForm((current) => ({ ...current, groupChanges }))} />}
              />
            </div>
            <label className="inline-check create-user-active span-2">
              <input
                type="checkbox"
                checked={userForm.active}
                onChange={(event) => setUserForm({ ...userForm, active: event.target.checked })}
                disabled={creatingUser}
              />
              创建后立即启用账号
            </label>
            {createUserError && <p className="error-text span-2" role="alert">{createUserError}</p>}
            <div className="create-user-actions span-2">
              <button className="ghost-button" type="button" onClick={closeCreateUserDialog} disabled={creatingUser}>取消</button>
              <button className="primary-button" type="submit" disabled={creatingUser}>
                <Plus size={16} />
                {creatingUser ? "创建中" : "创建用户"}
              </button>
            </div>
          </form>
        </Modal>
      )}
    </div>
  );
}

function toGridRows(requests: PaymentRequest[]): GridRow[] {
  return requests.map((request) => ({ ...request, __localId: String(request.id) }));
}

function activateButtonByKeyboard(event: KeyboardEvent<HTMLButtonElement>, action: () => void) {
  if (event.key !== "Enter" && event.key !== " " && event.key !== "Spacebar") return;
  event.preventDefault();
  action();
}

function getSheetTabs(
  rows: GridRow[],
  sheetOrder: string[] = [],
  deletedSheetNames: Set<string> = new Set(),
): SheetTab[] {
  const counts = new Map<string, { active: number; deleted: number }>();
  sheetOrder.forEach((sheetName) => {
    const normalized = normalizeSheetName(sheetName);
    if (normalized !== ALL_SHEET && !counts.has(normalized)) {
      counts.set(normalized, { active: 0, deleted: 0 });
    }
  });
  rows.forEach((row) => {
    const sheetName = requestWorkbenchSheet(row);
    const count = counts.get(sheetName) || { active: 0, deleted: 0 };
    if (row.__deleted) {
      count.deleted += 1;
    } else {
      count.active += 1;
    }
    counts.set(sheetName, count);
  });
  const orderIndex = new Map(sheetOrder.map((name, index) => [normalizeSheetName(name), index]));
  const sheetTabs = Array.from(counts.entries())
    .sort(([left], [right]) => {
      const leftIndex = orderIndex.get(left);
      const rightIndex = orderIndex.get(right);
      if (leftIndex !== undefined || rightIndex !== undefined) {
        if (leftIndex === undefined) return 1;
        if (rightIndex === undefined) return -1;
        return leftIndex - rightIndex;
      }
      return left.localeCompare(right, "zh-CN");
    })
    .map(([sheetName, count]) => ({
      key: sheetName,
      label: sheetName,
      count: count.active,
      deletedCount: count.deleted,
      pendingDelete: deletedSheetNames.has(sheetName),
    }));
  return [{ key: ALL_SHEET, label: "全部", count: rows.filter((row) => !row.__deleted).length }, ...sheetTabs];
}

function nextSheetName(tabs: Array<{ key: string }>) {
  const existingNames = new Set(tabs.filter((tab) => tab.key !== ALL_SHEET).map((tab) => tab.key));
  const baseName = "新Sheet";
  if (!existingNames.has(baseName)) return baseName;
  let index = 2;
  while (existingNames.has(`${baseName} ${index}`)) index += 1;
  return `${baseName} ${index}`;
}

function normalizeSheetName(sheetName?: string) {
  return normalizeWorkbenchSheet(sheetName);
}

function selectOptionsForField(field: keyof PaymentRequest, currentValue: string) {
  const baseOptions = selectOptionsByField[field];
  if (!baseOptions) return null;
  const options = field === "currency" ? [...baseOptions] : ["", ...baseOptions];
  const value = currentValue.trim();
  if (strictSelectFields.has(field)) {
    if (field === "finance_review" && ["拒绝付款", "付款待核对"].includes(value)) options.push(value);
    if (field === "general_manager_approval" && value === "无需审批") options.push(value);
    return options;
  }
  if (value && !options.includes(value)) options.push(value);
  return options;
}

function requestFormDirty(original: Partial<PaymentRequest>, draft: Partial<PaymentRequest>, fields: Array<keyof PaymentRequest>) {
  return fields.some((field) => normalizeFormValue(original[field]) !== normalizeFormValue(draft[field]));
}

function normalizeFormValue(value: unknown) {
  if (value === undefined || value === null) return "";
  return String(value);
}

function rowMatchesFilters(
  row: GridRow,
  filters: {
    q: string;
    payment_account: string;
    invoice_status: string;
    pending_amount_min: string;
    pending_amount_max: string;
    finance_review: string;
    general_manager_approval: string;
    execution_region: string;
  },
  activeSheet: string,
) {
  if (activeSheet !== ALL_SHEET && requestWorkbenchSheet(row) !== activeSheet) return false;
  const q = filters.q.trim().toLowerCase();
  if (q) {
    const haystack = [
      row.dingding_id,
      requestApplicantName(row),
      requestApplicantDepartment(row),
      row.summary,
      row.payee_name,
      row.payee_account,
      row.project,
      row.expense_type,
      row.general_manager_opinion,
      row.remark,
    ]
      .map((value) => String(value || "").toLowerCase())
      .join(" ");
    if (!haystack.includes(q)) return false;
  }
  if (filters.payment_account.trim() && !String(row.payment_account || "").includes(filters.payment_account.trim())) return false;
  if (filters.invoice_status.trim() && !String(row.invoice_status || "").includes(filters.invoice_status.trim())) return false;
  if (filters.execution_region && requestExecutionRegion(row) !== filters.execution_region) return false;
  const pendingAmount = requestAmountCny(row, "pending_amount");
  const pendingAmountMin = optionalNumber(filters.pending_amount_min);
  const pendingAmountMax = optionalNumber(filters.pending_amount_max);
  if (pendingAmountMin !== undefined && pendingAmount < pendingAmountMin) return false;
  if (pendingAmountMax !== undefined && pendingAmount > pendingAmountMax) return false;
  if (!matchesPaymentStatusFilter(row, filters.finance_review)) return false;
  if (filters.general_manager_approval === GENERAL_MANAGER_EMPTY_FILTER) {
    if (String(row.general_manager_approval || "").trim()) return false;
    const externalSource = row.raw_extra?.external_source;
    const externalStatus = String(externalSource?.approval_status || "").trim().toUpperCase();
    const externalResult = String(externalSource?.approval_result || "").trim().toLowerCase();
    const fullyPaid = String(row.finance_review || "") === "已付款" || (Number(row.amount || 0) > 0 && requestOutstandingAmount(row) <= 0);
    if (fullyPaid || requestIsCompleted(row) || externalStatus === "TERMINATED" || ["refuse", "rejected"].includes(externalResult)) return false;
  }
  if (
    filters.general_manager_approval.trim()
    && filters.general_manager_approval !== GENERAL_MANAGER_EMPTY_FILTER
    && String(row.general_manager_approval || "") !== filters.general_manager_approval.trim()
  ) return false;
  return true;
}

function requestExecutionRegion(row: Partial<PaymentRequest>): "china" | "mexico" | "unknown" {
  const external = row.raw_extra?.external_source;
  const region = String(external?.execution_region || "").trim().toLowerCase();
  if (region.includes("中国") || region.includes("china")) return "china";
  if (region.includes("墨西哥") || region.includes("mexico") || region.includes("méxico")) return "mexico";
  if (String(row.currency || external?.source_currency || "").trim().toUpperCase() === "MXN") return "mexico";
  return "unknown";
}

function newLocalId() {
  return `tmp-${Date.now()}-${Math.random().toString(36).slice(2)}`;
}

function dirtyRowIds(dirtyCells: Set<string>) {
  const ids = new Set<string>();
  dirtyCells.forEach((cell) => ids.add(cell.split(":")[0]));
  return ids;
}

function stripGridRow(row: GridRow): Partial<PaymentRequest> {
  const output: Partial<PaymentRequest> = {};
  gridColumns.forEach((column) => {
    if (calculatedRequestFields.has(column.key)) return;
    const value = row[column.key];
    if (value !== undefined && value !== null && value !== "") {
      output[column.key] = value as never;
    }
  });
  if (row.currency) output.currency = row.currency;
  if (row.bu) output.bu = row.bu;
  if (row.style_name) output.style_name = row.style_name;
  if (row.source_row) output.source_row = row.source_row;
  return output;
}

function withoutDerivedPaymentFields(request: Partial<PaymentRequest>): Partial<PaymentRequest> {
  const output: Partial<PaymentRequest> = {};
  Object.entries(withoutWorkbenchSheet(request)).forEach(([key, value]) => {
    if (key === "id" || key === "version" || key === "updated_at" || calculatedRequestFields.has(key as keyof PaymentRequest)) return;
    output[key as keyof PaymentRequest] = value as never;
  });
  return output;
}

function writeErrorMessage(error: unknown): string {
  if (isApiError(error, "VERSION_CONFLICT")) {
    const target = error.payload.entity_type === "payment_request"
      ? `请款 ${error.payload.entity_id || ""}`
      : error.payload.entity_type === "payment_record"
        ? `付款记录 ${error.payload.entity_id || ""}`
        : error.payload.entity_type === "request_batch"
          ? `批次 ${error.payload.entity_id || ""}`
          : "数据";
    return `${target}已被其他操作修改（当前版本 ${error.payload.current_version ?? "未知"}），请刷新后重新确认`;
  }
  if (isApiError(error, "BATCH_OPERATION_IN_PROGRESS")) {
    const operation = String(error.payload.operation_type || "后台任务");
    return `当前批次正在执行 ${operation}，请等待完成后再操作`;
  }
  if (isApiError(error, "DATABASE_BUSY")) return "数据库正忙，请稍后重试";
  return (error as Error)?.message || "操作失败";
}

function paymentSourceLabel(sourceType: string) {
  const labels: Record<string, string> = {
    manual: "本周录入",
    rollover: "结转继承",
    legacy_migration: "历史迁移",
    legacy_normalization: "历史归一",
    snapshot_legacy: "历史快照",
    excel_summary: "Excel 汇总导入",
    excel_detail: "Excel 明细导入",
    dingtalk_workflow: "钉钉流程自动识别",
  };
  return labels[sourceType] || sourceType || "系统记录";
}

function rowHasContent(row: GridRow) {
  return gridColumns.some((column) => {
    const value = row[column.key];
    return value !== undefined && value !== null && String(value).trim() !== "";
  });
}

function withPaymentAmountChange<T extends Partial<PaymentRequest>>(
  request: T,
  field: keyof PaymentRequest,
  value: unknown,
): T {
  const next = { ...request, [field]: value } as T;
  if (field === "applicant" && value !== request.applicant) next.business_unit = null;
  if (!moneyFields.has(field) && field !== "finance_review") return next;

  const amount = optionalNumber(next.amount);
  let paidAmount = optionalNumber(next.paid_amount) ?? 0;
  if (field === "finance_review" && value === "已付款" && amount !== undefined) {
    paidAmount = amount;
    next.paid_amount = paidAmount;
  } else if (field === "finance_review" && value === "未付款") {
    paidAmount = 0;
    next.paid_amount = 0;
  } else if (field === "finance_review" && value === "部分付款" && amount !== undefined && paidAmount >= amount) {
    paidAmount = 0;
    next.paid_amount = 0;
  }

  next.pending_amount = amount === undefined ? undefined : roundMoney(amount - paidAmount);
  if ((field === "amount" || field === "paid_amount") && paidAmount > 0 && amount !== undefined) {
    next.finance_review = paidAmount >= amount ? "已付款" : "部分付款";
  } else if (field === "paid_amount" && paidAmount === 0) {
    next.finance_review = "未付款";
  }
  return next;
}

function optionalNumber(value: unknown) {
  if (value === undefined || value === null || value === "") return undefined;
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : undefined;
}

function roundMoney(value: number) {
  return Math.round((value + Number.EPSILON) * 100) / 100;
}

function cellDisplayValue(row: GridRow, column: GridColumn) {
  if (column.key === "applicant") return requestApplicantName(row);
  if (column.key === "finance_review") return requestPaymentStatus(row);
  if (column.key === "pending_amount") return String(requestReadyToPayAmount(row));
  const value = row[column.key];
  if (value === undefined || value === null) return "";
  return String(value);
}

function wrappedTextRows(value: string, column: GridColumn) {
  const minimumRows = column.key === "summary" ? 4 : 2;
  if (!value.trim()) return minimumRows;
  const charsPerLine = Math.max(8, Math.floor(column.width / 11));
  const visualLines = value
    .split(/\r?\n/)
    .map((line) => Math.max(1, Math.ceil(line.length / charsPerLine)))
    .reduce((sum, count) => sum + count, 0);
  return Math.max(minimumRows, visualLines);
}

function externalImportDefaultDates(batch: Batch) {
  const today = new Date();
  const fallbackEnd = localIsoDate(today);
  const fallbackStartDate = new Date(today);
  fallbackStartDate.setDate(fallbackStartDate.getDate() - 6);
  const batchStart = batch.start_date || "";
  const batchEnd = batch.end_date || "";
  if (!batchStart || !batchEnd) return { dateFrom: localIsoDate(fallbackStartDate), dateTo: fallbackEnd };
  const start = new Date(`${batchStart}T00:00:00`);
  const end = new Date(`${batchEnd}T00:00:00`);
  if (Number.isNaN(start.getTime()) || Number.isNaN(end.getTime()) || end < start) {
    return { dateFrom: localIsoDate(fallbackStartDate), dateTo: fallbackEnd };
  }
  if ((end.getTime() - start.getTime()) / 86400000 > 30) {
    const clampedStart = new Date(end);
    clampedStart.setDate(clampedStart.getDate() - 30);
    return { dateFrom: localIsoDate(clampedStart), dateTo: batchEnd };
  }
  return { dateFrom: batchStart, dateTo: batchEnd };
}

function localIsoDate(value: Date) {
  const year = value.getFullYear();
  const month = String(value.getMonth() + 1).padStart(2, "0");
  const day = String(value.getDate()).padStart(2, "0");
  return `${year}-${month}-${day}`;
}

function requestApplicantName(request: Partial<PaymentRequest>) {
  if (request.applicant !== undefined && request.applicant !== null) return String(request.applicant).trim();
  const sourceName = String(request.raw_extra?.external_source?.applicant || "").trim();
  if (["unknown", "unknown user", "null", "none", "n/a", "-"].includes(sourceName.toLowerCase())) return "未识别人员";
  return sourceName;
}

function requestApplicantDepartment(request: Partial<PaymentRequest>) {
  return String(request.raw_extra?.external_source?.applicant_department || "").trim();
}

function requestDingTalkTerminated(request: Partial<PaymentRequest>) {
  return String(request.raw_extra?.external_source?.approval_status || "").trim().toUpperCase() === "TERMINATED";
}

function requestApplicantMeta(request: Partial<PaymentRequest>) {
  const department = requestApplicantDepartment(request);
  const isManual = request.applicant !== undefined && request.applicant !== null;
  if (isManual) return department ? `人工填写 · ${department}` : "人工填写";
  return department ? `钉钉同步 · ${department}` : "钉钉同步";
}

function requestApplicantTitle(request: Partial<PaymentRequest>) {
  const source = request.raw_extra?.external_source;
  const parts = [requestApplicantMeta(request)];
  if (source?.applicant_id) parts.push(`钉钉用户 ID：${source.applicant_id}`);
  if (source?.applicant) parts.push(`钉钉姓名：${source.applicant}`);
  return parts.join("\n");
}

function ExternalApprovalBadge({
  status,
  result,
  source,
  snapshot = false,
}: {
  status?: string;
  result?: string;
  source?: ExternalSourceSnapshot;
  snapshot?: boolean;
}) {
  const lookupStatus = source?.lookup_status;
  const normalized = String(source?.approval_status || status || "").toUpperCase();
  const normalizedResult = String(source?.approval_result || result || "").toLowerCase();
  const state = lookupStatus === "conflict"
    ? "conflict"
    : lookupStatus === "unmatched"
      ? "unmatched"
      : ["refuse", "rejected"].includes(normalizedResult)
        ? "refused"
        : normalized === "TERMINATED"
          ? "terminated"
          : normalized === "COMPLETED"
            ? "completed"
            : normalized === "RUNNING"
              ? "running"
              : "unknown";
  const labels: Record<string, string> = {
    completed: "已完成",
    running: "审批中",
    terminated: "已终止",
    refused: "已拒绝",
    unmatched: "未匹配",
    conflict: "来源冲突",
    unknown: source || status ? "未知" : "—",
  };
  const syncedAt = source?.metadata_synced_at;
  const title = syncedAt
    ? `最近同步：${formatDateTime(syncedAt)}`
    : snapshot
      ? "当前显示导入时的钉钉审批状态，可点击「钉钉状态同步」刷新"
      : undefined;
  return (
    <span className={`external-approval-badge ${state}`} title={title}>
      {snapshot && !syncedAt && state !== "unmatched" && state !== "conflict" ? "导入时·" : ""}{labels[state]}
    </span>
  );
}

function StatusPill({ value }: { value?: string }) {
  return <span className={`status-pill ${value === "拒绝付款" ? "done refused" : value === "已付款" || value === "已归档" ? "done" : ""}`}>{value || "未填写"}</span>;
}

function countAttachmentsByRequest(attachments: AttachmentLink[]) {
  return countAttachmentsByGroup(groupAttachmentsByRequest(attachments));
}

function groupAttachmentsByRequest(attachments: AttachmentLink[]) {
  return attachments.reduce<Record<number, AttachmentLink[]>>((groups, attachment) => {
    if (!groups[attachment.request_id]) groups[attachment.request_id] = [];
    groups[attachment.request_id].push(attachment);
    return groups;
  }, {});
}

function countAttachmentsByGroup(groups: Record<number, AttachmentLink[]>) {
  return Object.fromEntries(Object.entries(groups).map(([requestId, attachments]) => [requestId, attachments.length]));
}

function isImageAttachment(attachment: AttachmentLink) {
  return attachment.attachment_type === "image";
}

function isPdfAttachment(attachment: AttachmentLink) {
  return attachment.mime_type === "application/pdf"
    || String(attachment.original_filename || "").toLowerCase().endsWith(".pdf");
}

function isDingtalkAttachment(attachment: AttachmentLink) {
  return attachment.source_system === "dingtalk_expense_database";
}

function attachmentImageUrl(attachment: AttachmentLink) {
  return scopedApiUrl(attachment.file_url || api.attachmentFileUrl(attachment.id));
}

function attachmentTitle(attachment: AttachmentLink, fallback: string) {
  return attachment.label || attachment.original_filename || fallback;
}

function formatFileSize(bytes: number) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

function currencyCode(value?: string): CurrencyCode {
  const normalized = String(value || "CNY").trim().toUpperCase();
  return normalized === "USD" || normalized === "MXN" ? normalized : "CNY";
}

function currencyLabel(value?: string) {
  return currentLanguage() === "es"
    ? { CNY: "CNY Yuan chino", USD: "USD Dólar estadounidense", MXN: "MXN Peso mexicano" }[currencyCode(value)]
    : { CNY: "CNY 人民币", USD: "USD 美元", MXN: "MXN 墨西哥比索" }[currencyCode(value)];
}

function formatMoney(value: number, currency?: string) {
  return new Intl.NumberFormat(currentLanguage() === "es" ? "es-MX" : "zh-CN", { style: "currency", currency: currencyCode(currency), maximumFractionDigits: 2 }).format(value || 0);
}

function requestFxRate(request: Partial<PaymentRequest>) {
  if (currencyCode(request.currency) === "CNY") return 1;
  const rate = Number(request.fx_rate_cny_per_unit || 0);
  return rate > 0 ? rate : 1;
}

function requestAmountCny(request: Partial<PaymentRequest>, field: "amount" | "paid_amount" | "pending_amount") {
  if (field === "pending_amount") return roundMoney(requestReadyToPayAmount(request) * requestFxRate(request));
  if (field === "amount" && request.base_amount_cny !== undefined && request.base_amount_cny !== null) {
    return Number(request.base_amount_cny) || 0;
  }
  return roundMoney((Number(request[field]) || 0) * requestFxRate(request));
}

function currencySubtotals(rows: Array<Partial<PaymentRequest>>) {
  const totals = new Map<string, { currency: string; amount: number; paid_amount: number; pending_amount: number }>();
  rows.forEach((row) => {
    const currency = currencyCode(row.currency);
    const current = totals.get(currency) || { currency, amount: 0, paid_amount: 0, pending_amount: 0 };
    current.amount = roundMoney(current.amount + (Number(row.amount) || 0));
    current.paid_amount = roundMoney(current.paid_amount + (Number(row.paid_amount) || 0));
    current.pending_amount = roundMoney(current.pending_amount + requestReadyToPayAmount(row));
    totals.set(currency, current);
  });
  return ["CNY", "USD", "MXN"].map((code) => totals.get(code)).filter(Boolean) as Array<{ currency: string; amount: number; paid_amount: number; pending_amount: number }>;
}

function formatDateTime(value: string) {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString(currentLanguage() === "es" ? "es-MX" : "zh-CN", { hour12: false });
}

function workflowResultLabel(value: string) {
  const normalized = String(value || "").toUpperCase();
  return {
    AGREE: "同意",
    REFUSE: "拒绝",
    NONE: "处理",
  }[normalized] || value;
}

function formatDateRange(start?: string, end?: string) {
  const es = currentLanguage() === "es";
  if (start && end) return es ? `${start} a ${end}` : `${start} 至 ${end}`;
  if (start) return es ? `Desde ${start}` : `${start} 起`;
  if (end) return es ? `Hasta ${end}` : `截至 ${end}`;
  return es ? "Sin configurar" : "未设置";
}

function formatBatchName(startDate: string, endDate: string) {
  if (!startDate || !endDate) return "";
  return `${compactDate(startDate)}~${compactDate(endDate)}请款明细`;
}

function compactDate(date: string) {
  return date.replace(/-/g, "");
}

function isInvalidDateRange(startDate: string, endDate: string) {
  return Boolean(startDate && endDate && endDate < startDate);
}
