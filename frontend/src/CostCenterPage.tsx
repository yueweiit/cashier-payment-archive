import { useEffect, useState } from "react";
import { api, type CostCenterEntry } from "./api";
import { useLanguage } from "./i18n";

export function CostCenterPage() {
  const { t } = useLanguage();
  const [entries, setEntries] = useState<CostCenterEntry[] | null>(null);
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    setError("");
    api.costCenters(controller.signal)
      .then((result) => setEntries(result.entries))
      .catch((cause: Error) => {
        if (!controller.signal.aborted) setError(cause.message);
      });
    return () => controller.abort();
  }, [attempt]);

  if (error) {
    return (
      <div className="content-panel empty-state">
        <p className="error-text" role="alert">{t("成本中心加载失败", "No se pudieron cargar los centros de costos")} · {error}</p>
        <button type="button" className="ghost-button" onClick={() => setAttempt((value) => value + 1)}>
          {t("重试", "Reintentar")}
        </button>
      </div>
    );
  }
  if (!entries?.length) {
    return <div className="content-panel empty-state" role="status">
      {entries ? t("暂无成本中心记录", "No hay registros de centros de costos") : t("加载中", "Cargando")}
    </div>;
  }

  return (
    <div className="table-wrap cost-center-directory" tabIndex={0} role="region" aria-label={t("成本中心名册", "Directorio de centros de costos")}>
      <table className="data-table" aria-label={t("成本中心", "Centros de costos")}>
        <thead>
          <tr>
            <th scope="col">{t("序号", "N.º")}</th>
            <th scope="col">{t("姓名", "Nombre")}</th>
            <th scope="col">{t("业务主体", "Entidad de negocio")}</th>
            <th scope="col">{t("业务单元", "Unidad de negocio")}</th>
            <th scope="col">{t("成本中心", "Centro de costos")}</th>
            <th scope="col">{t("部门", "Departamento")}</th>
            <th scope="col">{t("职位", "Puesto")}</th>
          </tr>
        </thead>
        <tbody>
          {entries.map((entry) => (
            <tr key={entry.number}>
              <td>{entry.number}</td>
              <td>{entry.name}<small>{entry.foreign_name}</small></td>
              <td>{entry.business_subject}</td>
              <td><strong>{entry.business_unit}</strong></td>
              <td>{entry.cost_center}</td>
              <td>{entry.department}</td>
              <td>{entry.position}<small>{entry.position_translation}</small></td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
