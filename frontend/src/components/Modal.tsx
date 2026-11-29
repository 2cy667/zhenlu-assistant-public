import { useEffect, useRef, useId, type ReactNode } from "react";
import { createPortal } from "react-dom";

let openModalCount = 0;
let originalOverflow = "";

interface ModalProps {
  title: string;
  subtitle?: string;
  children: ReactNode;
  footer?: ReactNode;
  onClose: () => void;
  closeDisabled?: boolean;
  className?: string;
  open?: boolean;
  initialFocusId?: string;
}

export function Modal({
  title,
  subtitle,
  children,
  footer,
  onClose,
  closeDisabled = false,
  className = "",
  open = true,
  initialFocusId,
}: ModalProps) {
  const panel = useRef<HTMLElement>(null);
  const titleId = useId();
  useEffect(() => {
    if (!open) return;
    const previous = document.activeElement as HTMLElement | null;
    const target = initialFocusId ? document.getElementById(initialFocusId) : null;
    if (target && panel.current?.contains(target)) {
      target.focus({ preventScroll: true });
      target.scrollIntoView({ block: "center" });
    } else {
      panel.current?.focus();
    }
    return () => {
      if (!document.body.classList.contains("authentication-locked"))
        previous?.focus();
    };
  }, [open, initialFocusId]);
  useEffect(() => {
    if (!open) return;
    if (openModalCount++ === 0) originalOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => { if (--openModalCount === 0) document.body.style.overflow = originalOverflow; };
  }, [open]);
  useEffect(() => {
    if (!open) return;
    function onKeyDown(event: KeyboardEvent) {
      if (document.body.classList.contains("authentication-locked")) return;
      const dialogs = [...document.querySelectorAll<HTMLElement>('[role="dialog"]')].filter(el => el.getClientRects().length);
      if (dialogs.at(-1) !== panel.current) return;
      if (event.key === "Tab") {
        const controls = [...(panel.current?.querySelectorAll<HTMLElement>(
          "button:not(:disabled),input:not(:disabled),select:not(:disabled),textarea:not(:disabled),a[href],summary",
        ) ?? [])].filter(el => el.getClientRects().length);
        if (!controls?.length) {
          event.preventDefault();
          return;
        }
        const first = controls[0],
          last = controls[controls.length - 1];
        if (
          event.shiftKey &&
          (document.activeElement === first ||
            document.activeElement === panel.current)
        ) {
          event.preventDefault();
          last.focus();
        } else if (!event.shiftKey && document.activeElement === last) {
          event.preventDefault();
          first.focus();
        }
      }
      if (event.key === "Escape" && !closeDisabled) {
        onClose();
      }
    }
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [closeDisabled, onClose, open]);

  return createPortal(
    <div
      className={`modal-backdrop ${className}`}
      hidden={!open}
      onMouseDown={(event) => {
        if (event.target === event.currentTarget && !closeDisabled) {
          onClose();
        }
      }}
    >
      <section
        className="modal"
        ref={panel}
        tabIndex={-1}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
      >
        <header className="modal-header">
          <div>
            <h2 id={titleId}>{title}</h2>
            {subtitle ? <p className="modal-subtitle">{subtitle}</p> : null}
          </div>
          <button
            type="button"
            className="modal-close"
            onClick={onClose}
            disabled={closeDisabled}
            aria-label="关闭对话框"
          >
            ×
          </button>
        </header>
        <div className="modal-body">{children}</div>
        {footer ? <footer className="modal-footer">{footer}</footer> : null}
      </section>
    </div>,
    document.body,
  );
}
