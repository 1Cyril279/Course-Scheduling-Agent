import { useEffect, useRef, type ComponentProps } from 'react'
import WorkbenchDirectMove from './WorkbenchDirectMove'
import styles from './WorkbenchPage.module.css'

export default function WorkbenchQuickMove({
  subject, close, opener, ...form
}: ComponentProps<typeof WorkbenchDirectMove> & {
  subject: string
  close: () => void
  opener: HTMLButtonElement
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const node = dialog.current
    node?.showModal()
    return () => {
      if (node?.open) node.close()
      if (opener.isConnected) opener.focus({ preventScroll: true })
    }
  }, [opener])
  return <dialog ref={dialog} className={styles.quickMoveDialog} aria-labelledby="quick-move-title"
    onCancel={(event) => { event.preventDefault(); close() }}>
    <header>
      <h2 id="quick-move-title">调课 · {subject}</h2>
      <button className="button button-secondary" onClick={close}>返回课表</button>
    </header>
    <WorkbenchDirectMove {...form}
      onMove={(entry, day, period) => { close(); form.onMove(entry, day, period) }}
      onSwap={(entry, other) => { close(); form.onSwap(entry, other) }} />
  </dialog>
}
