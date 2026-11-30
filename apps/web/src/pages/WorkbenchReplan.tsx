import { AlertTriangle } from 'lucide-react'
import type { LocalReplanPreview, PreservationMode, ScheduleJob, ScheduleVersion } from '../api/client'
import page from './Page.module.css'
import styles from './WorkbenchPage.module.css'

export type ReplanScope = 'course' | 'class' | 'teacher' | 'day' | 'walking_group' | 'room'

const preservationModes: Array<{ value: PreservationMode; label: string; detail: string }> = [
  { value: 'manual_and_locked', label: '保留人工修改与锁定课程', detail: '人工指定的时段、教师、教室和锁定课程保持原样。' },
  { value: 'locked_only', label: '只保留锁定课程', detail: '允许重排已人工调整但未锁定的课程。' },
  { value: 'none', label: '不保留范围内安排', detail: '范围外课程仍固定，所选范围内重新求解。' },
]

const replanScopes: { key: ReplanScope; label: string }[] = [
  { key: 'course', label: '按课程' },
  { key: 'class', label: '按班级' },
  { key: 'teacher', label: '按教师' },
  { key: 'day', label: '按日期' },
  { key: 'walking_group', label: '按走班组' },
  { key: 'room', label: '教室' },
]

export default function WorkbenchReplan({
  version, replanScope, replanObjectId, preservationMode, replanPreview,
  replanPreviewMode, replanPreviewPending, replanSubmitting, replanJobId, job,
  visibleDays, days, replanObjects, changeScope, changeObject, changeMode,
  close, runReplanPreview, runReplan,
}: {
  version: ScheduleVersion
  replanScope: ReplanScope
  replanObjectId: string
  preservationMode: PreservationMode | ''
  replanPreview: LocalReplanPreview | null
  replanPreviewMode: PreservationMode | ''
  replanPreviewPending: boolean
  replanSubmitting: boolean
  replanJobId: string | null
  job?: ScheduleJob
  visibleDays: number[]
  days: string[]
  replanObjects: Record<Exclude<ReplanScope, "day">, { id: string; name: string }[]>
  changeScope: (value: ReplanScope) => void
  changeObject: (value: string) => void
  changeMode: (value: PreservationMode | '') => void
  close: () => void
  runReplanPreview: () => Promise<void>
  runReplan: () => Promise<void>
}) {
  return <div className={page.modalBackdrop}><div className={page.modal}>
      <header className={page.modalHeader}><div><span className="eyebrow">局部重排</span><h2>选择重排范围</h2><p>基础版本 {version.name} · r{version.revision}。重排结果将保存为新草稿。</p></div></header>
      <div className={styles.replanForm}>
        <label><span>范围类型</span><select aria-label="范围类型" value={replanScope} disabled={replanPreviewPending || replanSubmitting || Boolean(replanJobId)} onChange={(event) => changeScope(event.target.value as ReplanScope)}>
          {replanScopes.map((item) => <option value={item.key} key={item.key}>{item.label}</option>)}
        </select></label>
        <label><span>对象</span><select aria-label="重排对象" value={replanObjectId} disabled={replanPreviewPending || replanSubmitting || Boolean(replanJobId)} onChange={(event) => changeObject(event.target.value)}>
          <option value="">请选择</option>
          {replanScope === 'day'
            ? visibleDays.map((day) => <option value={String(day)} key={day}>{days[day]}</option>)
            : replanObjects[replanScope].map((item) => <option value={item.id} key={item.id}>{item.name}</option>)}
        </select></label>
      </div>
      <label className={styles.preservationChoice}><span>如何保留现有安排</span><select aria-label="保留模式" value={preservationMode} disabled={replanPreviewPending || replanSubmitting || Boolean(replanJobId)} onChange={(event) => changeMode(event.target.value as PreservationMode | '')}>
        <option value="">请选择保留方式</option>
        {preservationModes.map((item) => <option value={item.value} key={item.value}>{item.label}</option>)}
      </select><small>{preservationModes.find((item) => item.value === preservationMode)?.detail ?? '范围外课程始终固定。'}</small></label>
      {replanPreview && <div className={styles.replanResult}>
        <div className={page.notice}><span>将重排 <strong>{replanPreview.impact.courses}</strong> 节课程（请求范围 {replanPreview.impact.requested_courses} 节），涉及 {replanPreview.impact.teachers} 名教师、{replanPreview.impact.classes} 个班级；范围外 {replanPreview.impact.unchanged_courses} 节保持不动。{preservationMode !== 'none' && ` 当前范围内有 ${replanPreview.impact.locked_courses} 节锁定课程。`}</span></div>
        {replanPreview.impact.courses === 0 && <div className={`${page.notice} ${page.noticeWarning}`}><AlertTriangle size={15} /><span>当前范围没有可重排课程，不能执行局部重排。</span></div>}
        {replanPreview.expansion.expanded && <div className="warning-banner"><strong>范围已扩大</strong><span>{replanPreview.expansion.reasons.join('；')}，额外包含 {replanPreview.expansion.additional_courses} 节课程。</span></div>}
        <div className={page.notice}><span><strong>软约束影响：尚未计算</strong><br />{replanPreview.predicted.reason}</span></div>
      </div>}
      {replanPreviewPending && <div className={page.notice}><span>正在计算影响范围…</span></div>}
      {job && <div className={page.notice}><span>任务状态：{job.status} · {job.stage} · {job.progress}%</span></div>}
      <div className={page.actions}>
        <button className="button button-secondary" disabled={replanSubmitting} onClick={close}>关闭</button>
        <button className="button" disabled={!replanObjectId || !preservationMode || replanPreviewPending || replanSubmitting || Boolean(replanJobId)} onClick={() => void runReplanPreview()}>{replanPreviewPending ? '正在预览…' : '预览影响'}</button>
        <button className="button button-primary" disabled={!replanPreview || replanPreview.scope !== replanScope || replanPreview.object_id !== replanObjectId || replanPreview.revision !== version.revision || replanPreviewMode !== preservationMode || replanPreview.impact.courses <= 0 || replanPreviewPending || replanSubmitting || Boolean(replanJobId)} onClick={() => void runReplan()}>{replanSubmitting || replanJobId ? '正在重排…' : '开始重排'}</button>
      </div>
    </div></div>
}
