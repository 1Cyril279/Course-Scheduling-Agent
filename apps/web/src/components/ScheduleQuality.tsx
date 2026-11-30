import type { ScheduleVersion } from '../api/client'

type Quality = NonNullable<ScheduleVersion['quality']>

function preference(value: Quality['course_preference']) {
  if (!value) return '—'
  return value.total ? `${value.met} / ${value.total}` : '无已配置偏好'
}

export default function ScheduleQuality({ quality, revision }: {
  quality: ScheduleVersion['quality']
  revision: number
}) {
  if (!quality) return null
  const stale = quality.generated_revision != null && quality.generated_revision !== revision
  return <details>
    <summary>课表质量 · 硬冲突 {quality.hard_conflicts} · 软约束未满足 {quality.soft_violations}</summary>
    <dl>
      <dt>已排课次</dt><dd>{quality.scheduled_occurrences} / {quality.expected_occurrences}</dd>
      <dt>已排节数</dt><dd>{quality.scheduled_periods} / {quality.expected_periods}</dd>
      <dt>软约束惩罚</dt><dd>{quality.soft_penalty}</dd>
      <dt>教师偏好</dt><dd>{preference(quality.teacher_preference)}</dd>
      <dt>课程时段偏好</dt><dd>{preference(quality.course_preference)}</dd>
      <dt>教师空档（节）</dt><dd>{quality.teacher_gaps ?? '—'}</dd>
    </dl>
    {quality.solver_status && <p>生成时求解状态：{quality.solver_status}{stale && ` · r${quality.generated_revision}`}</p>}
    {!!quality.layers?.length && <ul>{quality.layers.map((layer) => <li key={layer.name}>
      {({ preserve: '保留安排', teacher_preference: '教师偏好', rules: '规则', feasibility: '可行性' } as Record<string, string>)[layer.name]
        ?? layer.name.replace('priority_', '课程优先级 ')}：目标值 {layer.objective}，下界 {layer.bound}，{layer.optimal ? '已证明最优' : '已找到可行解'}
    </li>)}</ul>}
  </details>
}
