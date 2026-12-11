import { ExternalLink } from "lucide-react";

export function DingtalkOriginalLink({ workflowUrl, desktopUrl, label, className }: {
  workflowUrl?: string | null;
  desktopUrl?: string | null;
  label: string;
  className: string;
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
