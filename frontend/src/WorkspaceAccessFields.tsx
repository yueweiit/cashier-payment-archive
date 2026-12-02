import { useEffect, useRef, useState, type ReactNode } from "react";
import type { AppWorkspace } from "./AppNavigation";
import type { MexicoCompanySheet, User, UserRole } from "./api";
import { useLanguage } from "./i18n";

export type WorkspaceAccessDraft = {
  china: boolean;
  mexico: boolean;
  mexicoScope: "participant" | "all";
  mexicoName: string;
  mexicoSheets: number[] | null;
  manageMexicoSheets: boolean;
};

export type WorkspaceAccessInvalidField = "workspace" | "identity" | "sheets";

export function workspaceAccessDraft(user?: User): WorkspaceAccessDraft {
  return {
    china: user?.china_access ?? true,
    mexico: Boolean(user && user.mexico_access_scope !== "none"),
    mexicoScope: user?.mexico_access_scope === "all" ? "all" : "participant",
    mexicoName: user?.mexico_identity_name ?? "",
    mexicoSheets: user?.mexico_sheet_ids ?? null,
    manageMexicoSheets: user?.mexico_sheet_manage ?? false,
  };
}

function canManageSheets(draft: WorkspaceAccessDraft) {
  return draft.mexico && draft.mexicoScope === "all" && draft.mexicoSheets === null;
}

export function workspaceAccessPayload(draft: WorkspaceAccessDraft) {
  return {
    china_access: draft.china,
    mexico_access_scope: draft.mexico ? draft.mexicoScope : "none" as const,
    mexico_identity_name: draft.mexico ? draft.mexicoName.trim() || null : null,
    mexico_sheet_ids: draft.mexico ? draft.mexicoSheets : null,
    mexico_sheet_manage: canManageSheets(draft) && draft.manageMexicoSheets,
  };
}

export function validateWorkspaceAccess(draft: WorkspaceAccessDraft, role: UserRole) {
  if (role === "admin") return null;
  if (!draft.china && !draft.mexico) {
    return { field: "workspace", zh: "请至少选择一个工作台", es: "Selecciona al menos un espacio" } as const;
  }
  if (draft.mexico && draft.mexicoScope === "participant" && !draft.mexicoName.trim()) {
    return { field: "identity", zh: "仅本人参与权限需要钉钉审批姓名", es: "Indica el nombre usado en las aprobaciones de DingTalk" } as const;
  }
  if (draft.mexico && draft.mexicoSheets?.length === 0) {
    return { field: "sheets", zh: "请至少选择一个墨西哥分公司 Sheet", es: "Selecciona al menos una hoja de México" } as const;
  }
  return null;
}

export function WorkspaceAccessFields({
  draft, role, canAssignRegions, area, onAreaChange, invalidField, chinaSettings, sheets, onChange,
}: {
  draft: WorkspaceAccessDraft;
  role: UserRole;
  canAssignRegions: boolean;
  area: AppWorkspace;
  onAreaChange: (area: AppWorkspace) => void;
  invalidField?: WorkspaceAccessInvalidField;
  chinaSettings: ReactNode;
  sheets: MexicoCompanySheet[];
  onChange: (draft: WorkspaceAccessDraft) => void;
}) {
  const { t } = useLanguage();
  const [sheetQuery, setSheetQuery] = useState("");
  const fields = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!invalidField) return;
    const group = fields.current;
    const checklist = invalidField === "sheets" ? group?.querySelector<HTMLInputElement>(".workspace-access-sheets input") : null;
    (checklist || group?.querySelector<HTMLElement>("[data-access-field='" + invalidField + "']"))?.focus();
  }, [invalidField, area]);
  const chinaLabel = t("中国工作台", "Tesorería de China");
  const mexicoLabel = t("墨西哥工作台", "Aprobaciones de México");
  if (role === "admin") {
    return <p className="workspace-access-role">{t(
      "管理员拥有两地工作台及用户授权权限。",
      "El administrador tiene acceso a ambos espacios y asigna permisos.",
    )}</p>;
  }
  const dual = draft.china && draft.mexico;
  const showChina = draft.china && (!dual || area === "china");
  const showMexico = canAssignRegions && draft.mexico && (!dual || area === "mexico");
  const managerAllowed = canManageSheets(draft);
  const matchingSheets = sheets.filter((sheet) => sheet.name.toLocaleLowerCase().includes(sheetQuery.trim().toLocaleLowerCase()));

  function update(patch: Partial<WorkspaceAccessDraft>) {
    onChange({ ...draft, ...patch });
  }

  function toggleRegion(region: AppWorkspace, checked: boolean) {
    if (checked) onAreaChange(region);
    update({ [region]: checked });
  }

  return (
    <div className="workspace-access-fields" ref={fields}>
      {canAssignRegions && (
        <fieldset>
          <legend>{t("允许进入的工作台", "Espacios autorizados")} <small>{t("可多选", "Selección múltiple")}</small></legend>
          <div className="workspace-access-choices">
            <label className={draft.china ? "checked" : ""}>
              <input type="checkbox" data-access-field="workspace" checked={draft.china}
                onChange={(event) => toggleRegion("china", event.target.checked)} />
              <span><strong>{chinaLabel}</strong><small>{t("请款、成本中心和应付", "Solicitudes, costos y pagos")}</small></span>
            </label>
            <label className={draft.mexico ? "checked" : ""}>
              <input type="checkbox" checked={draft.mexico} onChange={(event) => toggleRegion("mexico", event.target.checked)} />
              <span><strong>{mexicoLabel}</strong><small>{t("审批跟进和历史流程", "Seguimiento e historial")}</small></span>
            </label>
          </div>
        </fieldset>
      )}
      {dual && canAssignRegions && (
        <div className="workspace-access-areas" role="group" aria-label={t("分工作台配置", "Permisos por espacio")}>
          <button type="button" aria-pressed={area === "china"} onClick={() => onAreaChange("china")}>{t("中国权限", "Permisos de China")}</button>
          <button type="button" aria-pressed={area === "mexico"} onClick={() => onAreaChange("mexico")}>{t("墨西哥权限", "Permisos de México")}</button>
        </div>
      )}
      {showChina && <fieldset><legend>{t("中国分公司 Sheet", "Hojas de empresas en China")}</legend>{chinaSettings}</fieldset>}
      {showMexico && (
        <>
          <fieldset>
            <legend>{t("墨西哥审批权限", "Alcance de aprobaciones en México")}</legend>
            <label>{t("审批可见范围", "Aprobaciones visibles")}
              <select value={draft.mexicoScope} onChange={(event) => {
                const mexicoScope = event.target.value as WorkspaceAccessDraft["mexicoScope"];
                update({ mexicoScope, ...(mexicoScope === "participant" ? { manageMexicoSheets: false } : {}) });
              }}>
                <option value="participant">{t("仅本人参与", "Solo participación propia")}</option>
                <option value="all">{t("所有人的审批", "Aprobaciones de todo el equipo")}</option>
              </select>
            </label>
            {draft.mexicoScope === "participant" && (
              <label>{t("钉钉审批姓名", "Nombre en aprobaciones de DingTalk")}
                <input data-access-field="identity" value={draft.mexicoName} onChange={(event) => update({ mexicoName: event.target.value })} />
              </label>
            )}
          </fieldset>
          <fieldset>
            <legend>{t("墨西哥分公司 Sheet", "Hojas de empresas en México")}</legend>
            <label>{t("可查看的分公司", "Empresas disponibles")}
              <select data-access-field="sheets" value={draft.mexicoSheets === null ? "all" : "selected"}
                onChange={(event) => update(event.target.value === "all" ? { mexicoSheets: null } : { mexicoSheets: [], manageMexicoSheets: false })}>
                <option value="all">{t("全部分公司（含新增）", "Todas las empresas, incluidas las nuevas")}</option>
                <option value="selected">{t("指定分公司", "Empresas seleccionadas")}</option>
              </select>
            </label>
            {draft.mexicoSheets !== null && (
              <>
                {sheets.length > 8 && <input type="search" aria-label={t("搜索分公司", "Buscar empresa")} value={sheetQuery}
                  onChange={(event) => setSheetQuery(event.target.value)} />}
                <div className="workspace-access-sheets">
                  {matchingSheets.map((sheet) => (
                    <label className="inline-check" key={sheet.id}>
                      <input type="checkbox" checked={draft.mexicoSheets?.includes(sheet.id) ?? false} onChange={(event) => {
                        const selected = draft.mexicoSheets ?? [];
                        update({ mexicoSheets: event.target.checked ? [...selected, sheet.id] : selected.filter((id) => id !== sheet.id) });
                      }} />
                      <span>{sheet.id === 0 ? t("待归组", "Sin asignar") : sheet.name}</span>
                    </label>
                  ))}
                  {matchingSheets.length === 0 && <small>{t("没有匹配的分公司", "No hay empresas coincidentes")}</small>}
                </div>
              </>
            )}
          </fieldset>
          <fieldset>
            <legend>{t("操作权限", "Acciones permitidas")}</legend>
            <label className="inline-check">
              <input type="checkbox" checked={managerAllowed && draft.manageMexicoSheets} disabled={!managerAllowed}
                onChange={(event) => update({ manageMexicoSheets: event.target.checked })} />
              {t("维护墨西哥 Sheet", "Gestionar hojas de México")}
            </label>
            <small>{managerAllowed ? t("可新增、重命名、删除 Sheet 并调整审批归属。", "Permite crear, renombrar o eliminar hojas y reasignar solicitudes.")
              : t("维护权限需要全部审批和全部分公司。", "Para gestionar hojas se requiere acceso a todas las aprobaciones y empresas.")}</small>
          </fieldset>
        </>
      )}
    </div>
  );
}
