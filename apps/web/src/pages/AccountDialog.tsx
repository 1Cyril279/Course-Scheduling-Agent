import { useEffect, useRef, type ReactNode } from "react";
import { X } from "lucide-react";
import styles from "./AccountsPage.module.css";

export default function AccountDialog({
  title,
  children,
  onClose,
  busy = false,
  wide = false,
}: {
  title: string;
  children: ReactNode;
  onClose: () => void;
  busy?: boolean;
  wide?: boolean;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    ref.current?.showModal();
  }, []);
  return (
    <dialog
      ref={ref}
      className={`${styles.dialog} ${wide ? styles.wideDialog : ""}`}
      onCancel={(event) => {
        event.preventDefault();
        if (!busy) onClose();
      }}
      aria-label={title}
    >
      <div className={styles.dialogHeader}>
        <h2>{title}</h2>
        <button
          type="button"
          className={styles.iconButton}
          onClick={onClose}
          disabled={busy}
          aria-label="关闭"
        >
          <X size={18} />
        </button>
      </div>
      {children}
    </dialog>
  );
}
