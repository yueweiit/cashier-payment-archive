import { type FormEvent, useState } from "react";
import { FileSpreadsheet, Languages, Shield } from "lucide-react";
import { api, type AuthMode, type User } from "./api";
import { useLanguage } from "./i18n";

const ssoErrorLabels: Record<string, [string, string]> = {
  not_configured: ["SSO 尚未配置，请联系管理员", "SSO aún no está configurado; contacte al administrador"],
  invalid_configuration: ["SSO 配置无效，请联系管理员", "La configuración de SSO no es válida; contacte al administrador"],
  provider_unavailable: ["暂时无法连接 EIMS，请稍后重试", "No se puede conectar con EIMS; inténtelo más tarde"],
  invalid_discovery: ["EIMS 服务配置校验失败，请联系管理员", "La configuración de EIMS no se pudo verificar; contacte al administrador"],
  invalid_state: ["登录请求已过期或校验失败，请重新登录", "La solicitud de acceso caducó o no se pudo verificar; inténtelo de nuevo"],
  access_denied: ["此次登录未获授权，可以重新登录", "No se autorizó este acceso. Puede volver a iniciar sesión."],
  authorization_failed: ["登录授权失败，请重新登录", "No se pudo autorizar el acceso. Vuelva a iniciar sesión."],
  token_exchange_failed: ["EIMS 登录凭据交换失败，请重新登录", "No se pudo completar el acceso con EIMS; inténtelo de nuevo"],
  invalid_token_response: ["EIMS 返回了无效的登录凭据", "EIMS devolvió credenciales no válidas"],
  userinfo_failed: ["无法从 EIMS 获取用户信息", "No se pudo obtener la información del usuario de EIMS"],
  invalid_userinfo: ["EIMS 返回的用户信息无效", "La información de usuario de EIMS no es válida"],
  binding_missing: ["EIMS 尚未绑定本系统账号，请联系管理员", "Su cuenta no está vinculada a este sistema; contacte al administrador"],
  invalid_binding: ["EIMS 账号绑定值无效，请联系管理员", "La vinculación de la cuenta no es válida; contacte al administrador"],
  account_missing: ["本系统中找不到绑定的账号，请联系管理员", "No se encontró la cuenta vinculada; contacte al administrador"],
  account_disabled: ["本系统账号已停用，请联系管理员", "La cuenta de este sistema está desactivada; contacte al administrador"],
  invalid_logout_state: ["退出回调校验失败；本地会话已退出", "No se pudo verificar la salida; la sesión local ya se cerró"],
  dingtalk_not_configured: ["钉钉登录尚未配置，请联系管理员", "Contacte al administrador para configurar el acceso con DingTalk."],
  dingtalk_token_failed: ["钉钉登录授权失败，请重试", "No se pudo autorizar el acceso con DingTalk. Vuelva a intentarlo."],
  dingtalk_identity_failed: ["无法获取钉钉账号信息，请重试", "No se pudieron obtener los datos de su cuenta de DingTalk. Vuelva a intentarlo."],
  dingtalk_directory_failed: ["无法查询钉钉企业通讯录，请联系管理员", "No se pudo consultar el directorio de DingTalk. Contacte al administrador."],
  dingtalk_not_member: ["请选择本企业的钉钉账号重新登录", "Inicie sesión con la cuenta de DingTalk de esta empresa."],
  dingtalk_binding_missing: ["请联系管理员绑定钉钉账号，然后重新登录", "Solicite al administrador que vincule su cuenta de DingTalk y vuelva a iniciar sesión."],
};

export function Login({ onLogin, authMode, ssoError, loggedOut, configError }: {
  onLogin: (user: User) => void;
  authMode: AuthMode;
  ssoError: string | null;
  loggedOut: "1" | "binding_changed" | null;
  configError: string;
}) {
  const { language, t, toggleLanguage } = useLanguage();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const ssoErrorLabel = ssoError && Object.hasOwn(ssoErrorLabels, ssoError) ? ssoErrorLabels[ssoError] : null;

  async function submit(event: FormEvent) {
    event.preventDefault();
    setError("");
    if (!username.trim() || !password) {
      setError("请输入账号和密码");
      return;
    }
    try {
      const res = await api.login(username.trim(), password);
      onLogin(res.user);
    } catch (err) {
      setError((err as Error).message);
    }
  }

  return (
    <main className="login-shell">
      <form className="login-panel" onSubmit={submit} autoComplete="off">
        <button className="login-language-button ghost-button" type="button" onClick={toggleLanguage}>
          <Languages size={15} />{language === "zh" ? "Español" : "中文"}
        </button>
        <div className="brand-row">
          <FileSpreadsheet size={28} />
          <div>
            <h1>{t("出纳请款明细", "Detalle de solicitudes de pago de tesorería")}</h1>
            <span>{t("内网归档工作台", "Centro interno de pagos y archivo")}</span>
          </div>
        </div>
        {loggedOut && <p role="status">{loggedOut === "binding_changed"
          ? t("钉钉绑定已保存，请重新登录", "Se guardó la vinculación de DingTalk. Vuelva a iniciar sesión.")
          : t("已退出登录", "Sesión cerrada")}</p>}
        {ssoError && <p className="error-text" role="alert">{ssoErrorLabel ? t(...ssoErrorLabel) : t("登录失败，请重试", "No se pudo iniciar sesión. Vuelva a intentarlo.")}</p>}
        {configError && <p className="error-text" role="alert">{configError}</p>}
        {authMode !== "local" && (
          <a className="primary-button" href={authMode === "hybrid" ? "/api/auth/dingtalk/start" : "/api/auth/eims/start"}>
            <Shield size={16} />
            {authMode === "hybrid" ? t("使用钉钉登录", "Iniciar sesión con DingTalk") : t("使用 EIMS 登录", "Iniciar sesión con EIMS")}
          </a>
        )}
        {authMode !== "eims" && <><label>
          {t("账号", "Usuario")}
          <input
            value={username}
            name="cashier-username"
            autoComplete="off"
            autoFocus
            onChange={(event) => setUsername(event.target.value)}
          />
        </label>
        <label>
          {t("密码", "Contraseña")}
          <input
            type="password"
            value={password}
            name="cashier-password"
            autoComplete="new-password"
            onChange={(event) => setPassword(event.target.value)}
          />
        </label>
        {error && <p className="error-text">{error}</p>}
        <button className="primary-button" type="submit">
          <Shield size={16} />
          {t("登录", "Iniciar sesión")}
        </button>
        </>}
      </form>
    </main>
  );
}
