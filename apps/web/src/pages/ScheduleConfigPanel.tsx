import { useEffect, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowDown, ArrowUp, Copy, Plus, Save, Send, Trash2 } from 'lucide-react'
import {
  api,
  type DayProfile,
  type ScheduleBlock,
  type ScheduleConfig,
  type ScheduleDefinition,
} from '../api/client'
import { canAccess } from '../components/navigation'
import { useAuth } from '../auth/AuthContext'
import QueryError from '../components/QueryError'
import page from './Page.module.css'
import styles from './ScheduleConfigPanel.module.css'

const dayNames = ['周一', '周二', '周三', '周四', '周五', '周六', '周日']
const clone = <T,>(value: T): T => JSON.parse(JSON.stringify(value)) as T

export default function ScheduleConfigPanel({ termId }: { termId: string }) {
  const queryClient = useQueryClient()
  const { user } = useAuth()
  const can = (permission: string) => canAccess([permission], user?.permissions)
  const canManage = can('data.manage')
  const configs = useQuery({
    queryKey: ['schedule-configs', termId],
    queryFn: () => api.scheduleConfigs(termId),
    enabled: Boolean(termId),
  })
  const selected = configs.data?.find((item) => item.state === 'draft')
    ?? configs.data?.find((item) => item.state === 'published')
    ?? null
  const [definition, setDefinition] = useState<ScheduleDefinition | null>(null)
  const [profileKey, setProfileKey] = useState('')
  const [bandKey, setBandKey] = useState('')
  const [error, setError] = useState('')
  useEffect(() => {
    if (!selected) return
    setDefinition(clone(selected.definition))
    setProfileKey(selected.definition.profiles[0]?.key ?? '')
    setBandKey(selected.definition.time_bands[0]?.key ?? '')
    setError('')
  }, [selected?.id, selected?.revision])

  const refresh = async () => {
    await queryClient.invalidateQueries({ queryKey: ['schedule-configs', termId] })
    await queryClient.invalidateQueries({ queryKey: ['periods', termId] })
    await queryClient.invalidateQueries({ queryKey: ['readiness', termId] })
  }
  const create = useMutation({
    mutationFn: () => api.createScheduleConfig(termId, { name: `作息方案 v${(configs.data?.length ?? 0) + 1}` }),
    onSuccess: refresh,
    onError: (reason: Error) => setError(reason.message),
  })
  const save = useMutation({
    mutationFn: () => api.patchScheduleConfig(selected!.id, {
      expected_revision: selected!.revision,
      definition: definition!,
    }),
    onSuccess: refresh,
    onError: (reason: Error) => setError(reason.message),
  })
  const publish = useMutation({
    mutationFn: async () => {
      const saved = await api.patchScheduleConfig(selected!.id, {
        expected_revision: selected!.revision,
        definition: definition!,
      })
      return api.publishScheduleConfig(saved.id, saved.revision)
    },
    onSuccess: refresh,
    onError: async (reason: Error) => {
      setError(reason.message)
      // Saving may have succeeded before publishing failed. Refresh the
      // revision so the next attempt uses the current draft.
      await refresh()
    },
  })
  if (configs.isLoading) return <div className="skeleton" />
  if (configs.error) {
    return <QueryError error={configs.error} title="作息方案加载失败" onRetry={() => void configs.refetch()} />
  }
  if (!selected) {
    return <section className={page.panel}>
      <div className="empty">
        <strong>当前学期还没有作息方案</strong>
        {canManage && <p>创建第一份草稿，确认星期模板和节次后再发布。</p>}
        {canManage && <button className="button button-primary" onClick={() => create.mutate()} disabled={create.isPending}>
          <Plus size={15} />创建作息草稿
        </button>}
        {create.error && <QueryError error={create.error} title="作息方案创建失败" />}
      </div>
    </section>
  }
  if (!definition) return <div className="skeleton" />
  const editable = canManage && selected.state === 'draft'
  const activeProfile = definition.profiles.find((item) => item.key === profileKey)
    ?? definition.profiles[0]
  const timelineIssues = validateTimeline(activeProfile)
  const setProfile = (next: DayProfile) => setDefinition((current) => current && ({
    ...current,
    profiles: current.profiles.map((item) => item.key === next.key ? next : item),
  }))
  const addProfile = (name: string, blocks: ScheduleBlock[]) => {
    const key = `profile_${Date.now()}`
    setDefinition({ ...definition, profiles: [...definition.profiles, { key, name, blocks }] })
    setProfileKey(key)
  }
  const deleteProfile = () => {
    if (definition.profiles.length <= 1) return
    const remaining = definition.profiles.filter((item) => item.key !== activeProfile.key)
    const fallback = remaining[0].key
    setDefinition({
      ...definition,
      profiles: remaining,
      assignments: definition.assignments.map((item) => (
        item.profile_key === activeProfile.key ? { ...item, profile_key: fallback } : item
      )),
    })
    setProfileKey(fallback)
  }
  const slots = buildSlots(definition)
  const activeBand = definition.time_bands.find((item) => item.key === bandKey)

  return <div className={styles.layout}>
    <section className={page.panel}>
      <div className={page.panelHeader}>
        <div><span className="eyebrow">版本化作息</span><h2>{selected.name}</h2><p>v{selected.version} · {selected.state === 'published' ? '已发布，历史课表继续使用此快照' : '草稿，保存后发布才会用于排课'}</p></div>
        <span className={`status ${selected.state === 'published' ? 'success' : 'purple'}`}>{selected.state === 'published' ? '已发布' : '草稿'}</span>
      </div>
      {canManage && <div className={styles.actions}>
        {editable ? <>
          <button className="button button-secondary" onClick={() => save.mutate()} disabled={save.isPending || publish.isPending}><Save size={15} />保存草稿</button>
          <button className="button button-primary" onClick={() => publish.mutate()} disabled={save.isPending || publish.isPending}><Send size={15} />保存并发布</button>
        </> : <button className="button button-primary" onClick={() => create.mutate()} disabled={create.isPending}><Copy size={15} />基于当前作息创建新版本</button>}
      </div>}
      {error && <div className="error-banner">{error}</div>}
    </section>

    <section className={page.panel}>
      <div className={page.panelHeader}><div><span className="eyebrow">星期分配</span><h2>选择每日作息</h2></div></div>
      <div className={styles.dayAssignments}>
        {dayNames.map((name, day) => {
          const assignment = definition.assignments.find((item) => item.day === day)
            ?? { day, enabled: false, profile_key: definition.profiles[0].key }
          return <div key={name}>
            <label><input type="checkbox" checked={assignment.enabled} disabled={!editable} onChange={(event) => updateAssignment(definition, setDefinition, { ...assignment, enabled: event.target.checked })} />{name}</label>
            <select value={assignment.profile_key} disabled={!editable || !assignment.enabled} onChange={(event) => updateAssignment(definition, setDefinition, { ...assignment, profile_key: event.target.value })}>
              {definition.profiles.map((profile) => <option value={profile.key} key={profile.key}>{profile.name}</option>)}
            </select>
          </div>
        })}
      </div>
    </section>

    <section className={page.panel}>
      <div className={page.panelHeader}><div><span className="eyebrow">每日时间轴</span><h2>课程、早晚自习与休息时间</h2></div></div>
      <div className={page.tabs}>
        {definition.profiles.map((profile) => <button className={activeProfile.key === profile.key ? page.active : ''} key={profile.key} onClick={() => setProfileKey(profile.key)}>{profile.name}</button>)}
      </div>
      <div className={styles.profileActions}>
        <label><span>模板名称</span><input value={activeProfile.name} disabled={!editable} onChange={(event) => setProfile({ ...activeProfile, name: event.target.value })} /></label>
        {editable && <>
          <button className="button button-secondary" onClick={() => addProfile('周中作息', weekdayPreset())}><Plus size={14} />添加周中默认模板</button>
          <button className="button button-secondary" onClick={() => addProfile('周末双节作息', weekendPreset())}><Plus size={14} />添加周末双节模板</button>
          <button className="button button-secondary" onClick={() => addProfile(`${activeProfile.name}副本`, clone(activeProfile.blocks))}><Copy size={14} />复制当前模板</button>
          <button className="button button-secondary" disabled={definition.profiles.length <= 1} onClick={deleteProfile}><Trash2 size={14} />删除模板</button>
        </>}
      </div>
      {timelineIssues.length > 0 && <div className="error-banner">{timelineIssues.join('；')}</div>}
      <div className={styles.blockTable}>
        <div className={styles.blockHead}><span>名称</span><span>类型</span><span>开始</span><span>结束</span><span>分钟</span><span>时段</span><span>可排</span><span>起排方式</span><span>连接下节</span><span>排序/删除</span></div>
        {activeProfile.blocks.map((block, index) => <BlockRow
          key={block.key}
          block={block}
          disabled={!editable}
          onChange={(next) => setProfile({ ...activeProfile, blocks: activeProfile.blocks.map((item) => item.key === block.key ? next : item) })}
          onRemove={() => setProfile({ ...activeProfile, blocks: activeProfile.blocks.filter((item) => item.key !== block.key) })}
          onMove={(offset) => setProfile({ ...activeProfile, blocks: move(activeProfile.blocks, index, index + offset) })}
          index={index}
          count={activeProfile.blocks.length}
        />)}
      </div>
      {editable && <button className="button button-secondary" onClick={() => setProfile({ ...activeProfile, blocks: [...activeProfile.blocks, newBlock(activeProfile.blocks.length)] })}><Plus size={15} />新增时间块</button>}
    </section>

    <section className={page.panel}>
      <div className={page.panelHeader}><div><span className="eyebrow">时间质量组</span><h2>垃圾时间与特殊时段</h2><p>课程可以对每个时间组选择优先、中性、避开或禁止。</p></div></div>
      <div className={page.tabs}>
        {definition.time_bands.map((band) => <button className={activeBand?.key === band.key ? page.active : ''} key={band.key} onClick={() => setBandKey(band.key)}>{band.name}</button>)}
        {editable && <button onClick={() => {
          const key = `band_${definition.time_bands.length + 1}`
          setDefinition({ ...definition, time_bands: [...definition.time_bands, { key, name: '新时间组', slots: [] }] })
          setBandKey(key)
        }}><Plus size={14} />新增</button>}
      </div>
      {activeBand ? <>
        <div className={styles.bandTitle}>
          <input value={activeBand.name} disabled={!editable} onChange={(event) => setDefinition({ ...definition, time_bands: definition.time_bands.map((item) => item.key === activeBand.key ? { ...item, name: event.target.value } : item) })} />
          {editable && <button aria-label="删除时间组" onClick={() => setDefinition({ ...definition, time_bands: definition.time_bands.filter((item) => item.key !== activeBand.key) })}><Trash2 size={15} /></button>}
        </div>
        <div className={styles.slotGrid}>
          {slots.map((slot) => <label key={slot.key}><input type="checkbox" disabled={!editable} checked={activeBand.slots.includes(slot.key)} onChange={() => setDefinition({ ...definition, time_bands: definition.time_bands.map((item) => item.key === activeBand.key ? { ...item, slots: item.slots.includes(slot.key) ? item.slots.filter((value) => value !== slot.key) : [...item.slots, slot.key] } : item) })} /><span>{dayNames[slot.day]}<strong>{slot.name}</strong><small>{slot.starts_at}</small></span></label>)}
        </div>
      </> : <div className="empty"><strong>还没有时间质量组</strong><p>新增后选择具体星期和节次。</p></div>}
    </section>
  </div>
}

function BlockRow({ block, disabled, onChange, onRemove, onMove, index, count }: { block: ScheduleBlock; disabled: boolean; onChange: (value: ScheduleBlock) => void; onRemove: () => void; onMove: (offset: number) => void; index: number; count: number }) {
  const set = <K extends keyof ScheduleBlock>(key: K, value: ScheduleBlock[K]) => onChange({ ...block, [key]: value })
  return <div className={styles.blockRow}>
    <input aria-label={`时间块${index + 1}名称`} value={block.name} disabled={disabled} onChange={(event) => set('name', event.target.value)} />
    <select value={block.kind} disabled={disabled} onChange={(event) => {
      const kind = event.target.value as ScheduleBlock['kind']
      onChange({ ...block, kind, schedulable: kind !== 'break', start_mode: kind === 'break' ? 'disabled' : 'any' })
    }}><option value="lesson">普通课</option><option value="study">早/晚自习</option><option value="activity">活动</option><option value="break">休息</option></select>
    <input type="time" value={block.starts_at} disabled={disabled} onChange={(event) => set('starts_at', event.target.value)} />
    <output>{endTime(block.starts_at, block.duration_minutes)}</output>
    <input type="number" min="1" max="180" value={block.duration_minutes} disabled={disabled} onChange={(event) => set('duration_minutes', Number(event.target.value))} />
    <input value={block.segment} disabled={disabled} onChange={(event) => set('segment', event.target.value)} />
    <label className={styles.chain}><input type="checkbox" checked={block.schedulable} disabled={disabled || block.kind === 'break'} onChange={(event) => onChange({ ...block, schedulable: event.target.checked, start_mode: event.target.checked ? 'any' : 'disabled' })} />可排</label>
    <select value={block.start_mode} disabled={disabled || !block.schedulable} onChange={(event) => set('start_mode', event.target.value as ScheduleBlock['start_mode'])}><option value="any">单节或连堂</option><option value="block_only">仅连堂起点</option><option value="continuation">连堂后续</option><option value="disabled">不可起排</option></select>
    <label className={styles.chain}><input type="checkbox" checked={block.can_chain_next} disabled={disabled || !block.schedulable} onChange={(event) => set('can_chain_next', event.target.checked)} />允许</label>
    <div className={styles.rowActions}>
      <button aria-label={`${block.name}上移`} disabled={disabled || index === 0} onClick={() => onMove(-1)}><ArrowUp size={14} /></button>
      <button aria-label={`${block.name}下移`} disabled={disabled || index === count - 1} onClick={() => onMove(1)}><ArrowDown size={14} /></button>
      <button aria-label={`删除${block.name}`} disabled={disabled} onClick={onRemove}><Trash2 size={14} /></button>
    </div>
  </div>
}

function newBlock(index: number): ScheduleBlock {
  return { key: `block_${Date.now()}_${index}`, name: `新节次${index + 1}`, kind: 'lesson', starts_at: '08:00', duration_minutes: 40, segment: 'morning', schedulable: true, start_mode: 'any', can_chain_next: true }
}

function updateAssignment(definition: ScheduleDefinition, setDefinition: (value: ScheduleDefinition) => void, next: { day: number; profile_key: string; enabled: boolean }) {
  setDefinition({
    ...definition,
    assignments: [...definition.assignments.filter((item) => item.day !== next.day), next].sort((left, right) => left.day - right.day),
  })
}

function buildSlots(definition: ScheduleDefinition) {
  const profiles = Object.fromEntries(definition.profiles.map((item) => [item.key, item]))
  return definition.assignments.flatMap((assignment) => {
    if (!assignment.enabled) return []
    let sequence = 0
    return (profiles[assignment.profile_key]?.blocks ?? []).flatMap((block) => {
      if (!block.schedulable) return []
      sequence += 1
      return [{ key: `${assignment.day}:${sequence}`, day: assignment.day, sequence, name: block.name, starts_at: block.starts_at }]
    })
  })
}

function move<T>(items: T[], from: number, to: number) {
  if (to < 0 || to >= items.length) return items
  const next = [...items]
  const [item] = next.splice(from, 1)
  next.splice(to, 0, item)
  return next
}

function endTime(startsAt: string, duration: number) {
  const [hour, minute] = startsAt.split(':').map(Number)
  if (!Number.isFinite(hour) || !Number.isFinite(minute)) return '—'
  const value = hour * 60 + minute + duration
  return `${String(Math.floor(value / 60) % 24).padStart(2, '0')}:${String(value % 60).padStart(2, '0')}`
}

function validateTimeline(profile: DayProfile) {
  return [...profile.blocks]
    .map((block) => ({
      name: block.name,
      start: Number(block.starts_at.slice(0, 2)) * 60 + Number(block.starts_at.slice(3, 5)),
      end: Number(block.starts_at.slice(0, 2)) * 60 + Number(block.starts_at.slice(3, 5)) + block.duration_minutes,
    }))
    .sort((left, right) => left.start - right.start)
    .flatMap((item, index, rows) => index > 0 && rows[index - 1].end > item.start
      ? [`${rows[index - 1].name}与${item.name}时间重叠`]
      : [])
}

function weekdayPreset(): ScheduleBlock[] {
  return [
    preset('early', '早自习', '07:10', 40, 'early_study', 'study'),
    preset('m1', '上午第1节', '08:00', 40, 'morning'),
    preset('m2', '上午第2节', '08:50', 40, 'morning', 'lesson', 'any', false),
    preset('big_break', '大课间', '09:30', 25, 'break', 'break', 'disabled', false, false),
    preset('m3', '上午第3节', '09:55', 40, 'morning'),
    preset('m4', '上午第4节', '10:45', 40, 'morning'),
    preset('m5', '上午第5节', '11:35', 40, 'morning', 'lesson', 'any', false),
    preset('a1', '下午第1节', '14:00', 40, 'afternoon'),
    preset('a2', '下午第2节', '14:50', 40, 'afternoon'),
    preset('a3', '下午第3节', '15:40', 40, 'afternoon'),
    preset('a4', '下午第4节', '16:30', 40, 'afternoon', 'lesson', 'any', false),
    preset('e1', '晚自习第1节', '19:00', 50, 'evening', 'study'),
    preset('e2', '晚自习第2节', '20:00', 50, 'evening', 'study'),
    preset('e3', '晚自习第3节', '21:00', 50, 'evening', 'study', 'any', false),
  ]
}

function weekendPreset(): ScheduleBlock[] {
  const starts = ['08:00', '08:50', '09:50', '10:40', '11:40', '12:30', '14:00', '14:50', '15:50', '16:40']
  return starts.map((startsAt, index) => preset(
    `weekend_${Date.now()}_${index + 1}`,
    `${index < 6 ? '上午' : '下午'}第${index < 6 ? index + 1 : index - 5}节`,
    startsAt,
    40,
    index < 6 ? 'morning' : 'afternoon',
    'lesson',
    index % 2 === 0 ? 'block_only' : 'continuation',
    index % 2 === 0,
  ))
}

function preset(
  key: string,
  name: string,
  startsAt: string,
  duration: number,
  segment: string,
  kind: ScheduleBlock['kind'] = 'lesson',
  startMode: ScheduleBlock['start_mode'] = 'any',
  canChainNext = true,
  schedulable = true,
): ScheduleBlock {
  return {
    key: `${key}_${Date.now()}`,
    name,
    kind,
    starts_at: startsAt,
    duration_minutes: duration,
    segment,
    schedulable,
    start_mode: startMode,
    can_chain_next: canChainNext,
  }
}
