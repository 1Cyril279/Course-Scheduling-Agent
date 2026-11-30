import { Link } from 'react-router-dom'
import type { ScheduleJob } from '../api/client'

type Failure = {
  code: string
  title: string
  detail: string
  limitations?: string[]
  remediations?: string[]
  related_entities?: { type: string; id: string; label?: string; occurrence?: number }[]
}

export default function ScheduleFailure({ error }: { error: ScheduleJob['error'] }) {
  if (!error) return null
  const failures = (error.failures ?? []) as Failure[]
  const previews = (error.repair_previews ?? []) as { rule_id: string; status: string }[]
  const types: Record<string, string> = {
    requirement: '课程', teacher: '教师', room: '教室', period: '时段', rule: '规则',
  }
  return <section aria-label="排课诊断">
    {error.diagnosis_status === 'budget_exhausted' && <p>诊断时间已用完，暂未定位冲突组合。</p>}
    {failures.map((failure, index) => <details key={`${failure.code}:${index}`} open>
      <summary>{failure.title}</summary>
      <p>{failure.detail}</p>
      {failure.related_entities?.map((entity, i) => <p key={i}>
        {types[entity.type] ?? entity.type}：{entity.label ?? entity.id}
        {entity.occurrence != null && ` · 第 ${entity.occurrence + 1} 次`}
      </p>)}
      {!!failure.limitations?.length && <p>{failure.limitations.join('。')}</p>}
      {!!failure.remediations?.length && <p>{failure.remediations.join('。')}</p>}
    </details>)}
    {previews.map((preview) => <details key={preview.rule_id}>
      <summary>解除规则预览</summary>
      <p>规则 {preview.rule_id}。{preview.status === 'feasible' ? '该调整在此快照上找到可行解。' : '该调整的可行性尚未验证。'}</p>
      <Link to="/rules">查看规则</Link>
    </details>)}
  </section>
}
