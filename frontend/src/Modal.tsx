import type { ReactNode } from "react";

export function Modal({ title, onClose, children, className = "", closeDisabled = false }: {
  title: string;
  onClose: () => void;
  children: ReactNode;
  className?: string;
  closeDisabled?: boolean;
}) {
  return (
    <div className="modal-backdrop" role="presentation" onMouseDown={closeDisabled ? undefined : onClose}>
      <section className={`modal-panel ${className}`.trim()} role="dialog" aria-modal="true" aria-label={title} onMouseDown={(event) => event.stopPropagation()}>
        <div className="modal-head">
          <h2>{title}</h2>
          <button className="ghost-button" onClick={onClose} type="button" disabled={closeDisabled}>关闭</button>
        </div>
        {children}
      </section>
    </div>
  );
}
