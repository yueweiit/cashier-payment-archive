import { useState, type FormEvent } from "react";
import { FolderSearch, Plus } from "lucide-react";
import { api, isApiError, type MexicoCompanySheet, type MexicoTrackingItem } from "./api";
import { useLanguage } from "./i18n";
import { Modal } from "./Modal";
import { formatOriginalMoney, mexicoSheetLabel } from "./mexicoTracking";
import "./mexicoCompanySheets.css";

type SheetOperation = { kind: "create" } | { kind: "rename" | "delete"; sheet: MexicoCompanySheet };
export type MoveApproval = Pick<MexicoTrackingItem, "id" | "version" | "company_sheet_id" | "approval_no">;

export function MexicoAmountSummary({ totals, unverified }: { totals: Array<{ currency: string; amount: number }>; unverified: number }) {
  const { language, t } = useLanguage();
  return <section className="mx-amount-summary" aria-label={t("筛选金额合计", "Subtotal de los resultados")}>
    <span>{t("筛选金额合计", "Subtotal de los resultados")}</span>
    {totals.map(({ currency, amount }) => <strong key={currency}>{formatOriginalMoney(amount, currency, language)}</strong>)}
    {!totals.length && <strong>—</strong>}
    {unverified > 0 && <small>{t(`${unverified} 笔金额或币种待核对，未计入小计`, unverified === 1
      ? "1 solicitud sin importe o moneda confirmados, excluida del subtotal"
      : `${unverified} solicitudes sin importe o moneda confirmados, excluidas del subtotal`)}</small>}
  </section>;
}

export function MexicoSheetDirectory({ sheets, selectedId, history, canManage, preview, onSelect, onChanged, notify }: {
  sheets: MexicoCompanySheet[];
  selectedId?: number;
  history: boolean;
  canManage: boolean;
  preview: boolean;
  onSelect: (id?: number) => void;
  onChanged: () => Promise<MexicoCompanySheet[] | undefined>;
  notify: (message: string) => void;
}) {
  const { language, t } = useLanguage();
  const [open, setOpen] = useState(false);
  const [search, setSearch] = useState("");
  const [operation, setOperation] = useState<SheetOperation | null>(null);
  const count = (sheet: MexicoCompanySheet) => history ? sheet.history : sheet.pending;
  const label = (sheet: MexicoCompanySheet) => mexicoSheetLabel(sheet.id, sheet.name, language);
  const matches = sheets.filter((sheet) => label(sheet).toLowerCase().includes(search.trim().toLowerCase()));

  return <section className="mx-sheet-directory" aria-label={t("公司 Sheet", "Hojas de empresas")}>
    <div className="mx-sheet-heading"><strong>{t("公司 Sheet", "Hojas de empresas")}</strong><div>
      <button type="button" onClick={() => { setSearch(""); setOpen(true); }}><FolderSearch size={15} />{canManage ? t("管理 Sheet", "Gestionar hojas") : t("查找 Sheet", "Buscar hoja")}</button>
      {canManage && <button type="button" onClick={() => setOperation({ kind: "create" })}><Plus size={15} />{t("新建 Sheet", "Crear hoja")}</button>}
    </div></div>
    <div className="mx-company-tabs" aria-label={t("切换公司 Sheet", "Cambiar hoja de empresa")}>
      <button type="button" aria-pressed={selectedId === undefined} onClick={() => onSelect(undefined)}>{t("全部公司", "Todas las empresas")} <b>{sheets.reduce((sum, sheet) => sum + count(sheet), 0)}</b></button>
      {sheets.map((sheet) => <button type="button" key={sheet.id} aria-pressed={selectedId === sheet.id} onClick={() => onSelect(sheet.id)}>{label(sheet)} <b>{count(sheet)}</b></button>)}
    </div>
    {open && !operation && <Modal title={t("公司 Sheet 目录", "Directorio de hojas de empresas")} onClose={() => setOpen(false)} className="mx-sheet-dialog">
      <label>{t("查找公司 Sheet", "Buscar hoja de empresa")}<input type="search" autoFocus value={search} onChange={(e) => setSearch(e.target.value)} /></label>
      <ul className="mx-sheet-list">{matches.map((sheet) => <li key={sheet.id}>
        <div><button type="button" className="mx-sheet-open" onClick={() => { onSelect(sheet.id); setOpen(false); }}>{label(sheet)}</button>
          <small>{t(`待审批 ${sheet.pending} · 历史 ${sheet.history}`, `Pendientes ${sheet.pending} · Historial ${sheet.history}`)}</small></div>
        {canManage && sheet.id > 0 && <div className="mx-sheet-actions"><button type="button" onClick={() => setOperation({ kind: "rename", sheet })}>{t("重命名", "Renombrar")}</button>
          <button type="button" onClick={() => setOperation({ kind: "delete", sheet })}>{t("删除", "Eliminar")}</button></div>}
      </li>)}</ul>
      {!matches.length && <p>{t("没有匹配的 Sheet", "No se encontraron hojas")}</p>}
    </Modal>}
    {operation && canManage && <SheetEditor key={operation.kind} operation={operation} sheets={sheets} preview={preview}
      onCancel={() => setOperation(null)} onRefresh={onChanged}
      onSaved={async (destination, message) => {
        setOperation(null);
        if (operation.kind === "create" || (operation.kind === "delete" && selectedId === operation.sheet.id)) {
          onSelect(destination ?? undefined);
          setOpen(false);
        }
        notify(message);
        await onChanged();
      }} />}
  </section>;
}

function SheetEditor({ operation, sheets, preview, onCancel, onRefresh, onSaved }: {
  operation: SheetOperation;
  sheets: MexicoCompanySheet[];
  preview: boolean;
  onCancel: () => void;
  onRefresh: () => Promise<MexicoCompanySheet[] | undefined>;
  onSaved: (destination: number | null, message: string) => Promise<void>;
}) {
  const { t } = useLanguage();
  const [sheet, setSheet] = useState(operation.kind === "create" ? undefined : operation.sheet);
  const [name, setName] = useState(operation.kind === "create" ? "" : operation.sheet.name);
  const [target, setTarget] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const targets = sheets.filter((entry) => entry.id > 0 && entry.id !== sheet?.id);
  const visibleCount = sheet ? sheet.pending + sheet.history : 0;
  const migrationCount = sheet?.migration_count ?? visibleCount;
  const occupied = migrationCount > 0;
  const title = operation.kind === "create" ? t("新建公司 Sheet", "Crear hoja de empresa")
    : operation.kind === "rename" ? t("重命名公司 Sheet", "Renombrar hoja de empresa") : t("删除公司 Sheet", "Eliminar hoja de empresa");
  const removed = operation.kind !== "create" && !sheet;
  const canSubmit = !removed && (operation.kind === "delete" ? (!occupied || targets.some((entry) => String(entry.id) === target)) : Boolean(name.trim() && name.trim() !== sheet?.name));

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!canSubmit || preview || saving) return;
    setSaving(true);
    setError("");
    try {
      if (operation.kind === "create") {
        const { sheet: created } = await api.createMexicoCompanySheet(name.trim());
        await onSaved(created.id, t(`已新建 ${created.name}`, `Se creó ${created.name}`));
      } else if (operation.kind === "rename" && sheet) {
        const { sheet: renamed } = await api.renameMexicoCompanySheet(sheet.id, name.trim(), sheet.version);
        await onSaved(renamed.id, t(`已重命名为 ${renamed.name}`, `La hoja ahora se llama ${renamed.name}`));
      } else if (sheet) {
        const targetId = occupied ? Number(target) : null;
        const result = await api.deleteMexicoCompanySheet(sheet.id, sheet.version, targetId);
        await onSaved(targetId, t(`已删除 ${sheet.name}，迁移 ${result.moved} 笔审批`, `Se eliminó ${sheet.name}. Aprobaciones trasladadas: ${result.moved}.`));
      }
    } catch (err) {
      setError((err as Error).message);
      if (isApiError(err) && [404, 409].includes(err.status)) {
        const updated = await onRefresh();
        if (updated && operation.kind !== "create") setSheet(updated.find((entry) => entry.id === operation.sheet.id));
      }
    } finally {
      setSaving(false);
    }
  }

  return <Modal title={title} onClose={onCancel} closeDisabled={saving} className="mx-sheet-dialog">
    <form onSubmit={submit}>
      {removed ? <p role="alert">{t("该 Sheet 已被删除。", "Esta hoja ya fue eliminada.")}</p> : operation.kind === "delete" && sheet ? <>
        <p>{t(`「${sheet.name}」有 ${sheet.pending} 笔待审批和 ${sheet.history} 笔历史审批。`,
          `«${sheet.name}» · Pendientes: ${sheet.pending}. Historial: ${sheet.history}.`)}</p>
        {migrationCount > visibleCount && <p>{t(
          `另有 ${migrationCount - visibleCount} 笔曾归入此 Sheet 的记录也会迁移。`,
          `También se trasladarán ${migrationCount - visibleCount} registros previamente asignados a esta hoja.`,
        )}</p>}
        {occupied && <label>{t("删除前将全部审批移至", "Antes de eliminar, trasladar todas las aprobaciones a")}
          <select autoFocus value={target} disabled={saving} onChange={(e) => setTarget(e.target.value)}>
            <option value="">{t("选择目标 Sheet", "Elegir hoja de destino")}</option>{targets.map((entry) => <option key={entry.id} value={entry.id}>{entry.name}</option>)}
          </select>
          {!targets.length && <small>{t("请先新建一个接收审批的公司 Sheet。", "Cree primero otra hoja de empresa para recibir las aprobaciones.")}</small>}
        </label>}
      </> : <label>{t("Sheet 名称", "Nombre de la hoja")}<input autoFocus maxLength={200} value={name} onChange={(e) => setName(e.target.value)} disabled={saving} /></label>}
      {error && <p className="mexico-error" role="alert">{error}</p>}
      <footer><button type="button" onClick={onCancel} disabled={saving}>{t("取消", "Cancelar")}</button>
        <button className={operation.kind === "delete" ? "mx-destructive" : "primary"} type="submit" disabled={preview || !canSubmit || saving}>
          {saving ? t("保存中", "Guardando") : operation.kind === "delete"
            ? (occupied ? t("确认迁移并删除", "Confirmar traslado y eliminación") : t("确认删除", "Confirmar eliminación")) : t("保存", "Guardar")}
        </button></footer>
    </form>
  </Modal>;
}

export function MexicoMoveDialog({ rows, sheets, preview, onClose, onMoved, onRefresh }: {
  rows: MoveApproval[];
  sheets: MexicoCompanySheet[];
  preview: boolean;
  onClose: () => void;
  onMoved: (count: number, targetName: string) => Promise<void>;
  onRefresh: () => Promise<void>;
}) {
  const { language, t } = useLanguage();
  const [target, setTarget] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [staleSelection, setStaleSelection] = useState(false);
  const options = sheets.filter((sheet) => rows.some((row) => row.company_sheet_id !== sheet.id));
  const destination = options.find((sheet) => String(sheet.id) === target);

  async function save(event: FormEvent) {
    event.preventDefault();
    if (!destination || preview || saving || staleSelection) return;
    setSaving(true);
    setError("");
    try {
      const { moved } = await api.moveMexicoCompanyApprovals(rows.filter((row) => row.company_sheet_id !== destination.id).map(({ id, version }) => ({ id, version })), destination.id);
      await onMoved(moved, mexicoSheetLabel(destination.id, destination.name, language));
    } catch (err) {
      if (isApiError(err) && [404, 409].includes(err.status)) {
        setStaleSelection(true);
        setError(t("审批或 Sheet 已更新，请关闭后重新选择。", "La aprobación o la hoja ha cambiado. Cierre esta ventana y vuelva a seleccionar."));
        await onRefresh();
      } else setError((err as Error).message);
    } finally {
      setSaving(false);
    }
  }

  return <Modal title={t("移动审批", "Mover aprobaciones")} onClose={onClose} closeDisabled={saving} className="mx-sheet-dialog">
    <form onSubmit={save}><p>{rows.length === 1 ? rows[0].approval_no : t(`已选 ${rows.length} 笔审批`, `${rows.length} aprobaciones seleccionadas`)}</p>
      <label>{t("目标公司 Sheet", "Hoja de empresa de destino")}<select autoFocus value={target} onChange={(e) => setTarget(e.target.value)} disabled={saving}>
        <option value="">{t("选择目标 Sheet", "Elegir hoja de destino")}</option>{options.map((sheet) => <option key={sheet.id} value={sheet.id}>{mexicoSheetLabel(sheet.id, sheet.name, language)}</option>)}
      </select>{!options.length && <small>{t("请先新建目标公司 Sheet。", "Cree primero una hoja de empresa de destino.")}</small>}</label>
      {error && <p role="alert" className="mexico-error">{error}</p>}
      <footer><button type="button" onClick={onClose} disabled={saving}>{t("取消", "Cancelar")}</button><button type="submit" className="primary" disabled={preview || !destination || saving || staleSelection}>{saving ? t("移动中", "Moviendo") : t("确认移动", "Confirmar traslado")}</button></footer>
    </form>
  </Modal>;
}
