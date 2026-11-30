// @vitest-environment jsdom
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, expect, it, vi } from 'vitest'
import IntakeDraftEditor from './IntakeDraftEditor'
import { api } from '../api/client'

vi.mock('../term/TermContext', () => ({ useTerm: () => ({ activeTerm: { id: 'term' } }) }))
afterEach(() => { vi.restoreAllMocks() })

it('lets an operator repair a mixed lesson rule and clear unknown preferences', async () => {
  vi.spyOn(api, 'ruleCatalog').mockResolvedValue([{ rule_type: 'consecutive', schema_version: 2, label: '连堂规则', category: '课程关系', description: '', default_hardness: 'hard', allowed_hardness: ['hard'], default_weight: 3, scope_modes: ['requirement'], fields: [
    { key: 'block_length', label: '每次连堂节数', field_type: 'integer', required: true, minimum: 2 },
    { key: 'block_occurrences_per_week', label: '每周连堂次数', field_type: 'integer', required: true, minimum: 1 },
    { key: 'single_occurrences_per_week', label: '每周单节次数', field_type: 'integer', required: true, minimum: 0 },
  ] }])
  vi.spyOn(api, 'scheduleConfigs').mockResolvedValue([])
  const save = vi.fn()
  const container = document.createElement('div'); document.body.append(container)
  const root = createRoot(container)
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const draft = { course_patterns: [{ grade: '高一', class_names: ['高一1班'], subject_name: '数学', weekly_lessons: 5, duration: 1, time_preferences: { invalid_band: [] } }], rule_intents: [{ rule_type: 'consecutive', hardness: 'hard', course_refs: [{ class_name: '高一1班', subject_name: '数学' }], parameters: { block_length: 2, block_occurrences_per_week: 2, single_occurrences_per_week: 0 } }] }
  try {
    await act(async () => { root.render(<QueryClientProvider client={client}><IntakeDraftEditor initial={draft} busy={false} onSave={save} onCancel={() => {}} /></QueryClientProvider>) })
    await act(async () => { await new Promise(resolve => setTimeout(resolve, 20)) })
    const singles = container.querySelector<HTMLInputElement>('[aria-label="规则 1 每周单节次数"]')!
    expect(singles.value).toBe('0')
    expect(singles.min).toBe('0')
    expect(container.textContent).toContain('未匹配时间组：invalid_band')
    const clear = [...container.querySelectorAll('button')].find(button => button.textContent === '清除课程时间偏好')!
    await act(async () => clear.click())
    await act(async () => container.querySelector('form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true })))
    expect(save).toHaveBeenCalledOnce()
    const saved = save.mock.calls[0][0]
    expect(saved.course_patterns[0].time_preferences).toEqual({})
    expect(saved.rule_intents[0].parameters.single_occurrences_per_week).toBe(0)
  } finally {
    await act(async () => root.unmount()); container.remove(); client.clear()
  }
})
