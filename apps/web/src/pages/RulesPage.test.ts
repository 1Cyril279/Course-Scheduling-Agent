import { describe, expect, it } from 'vitest'
import type { Rule, RuleCatalogItem } from '../api/client'
import { buildPayload, ruleSummary, validateEditor } from './RulesPage'

function catalog(ruleType: string, fieldType?: string): RuleCatalogItem {
  return {
    rule_type: ruleType,
    schema_version: 1,
    label: ruleType,
    category: '测试',
    description: '测试规则',
    default_hardness: ruleType.includes('preference') ? 'soft' : 'hard',
    allowed_hardness: ['hard', 'soft'],
    default_weight: 3,
    scope_modes: ['all', 'grade', 'teacher', 'class', 'requirement'],
    fields: fieldType ? [{
      key: 'value',
      label: '值',
      field_type: fieldType,
      required: true,
    }] : [],
  }
}

function input(template: RuleCatalogItem): Parameters<typeof buildPayload>[0] {
  return {
    termId: 'term-1',
    template,
    scopeMode: 'requirement',
    grade: '高一',
    scopeIds: ['requirement-1'],
    relationIds: ['requirement-1', 'requirement-2'],
    beforeId: 'requirement-1',
    afterId: 'requirement-2',
    slots: ['0:1', '2:4'],
    slot: '0:1',
    amount: 2,
    blockOccurrences: 1,
    singleOccurrences: 0,
    occurrence: 1,
    hardness: template.default_hardness,
    weight: 3,
    effectiveFrom: '',
    effectiveTo: '',
  }
}

describe('rule form payloads', () => {
  it.each([
    ['resource_unavailable', 'slot_grid'],
    ['fixed_time', 'slot'],
    ['simultaneous', 'course_requirement_multi'],
    ['not_simultaneous', 'course_requirement_multi'],
    ['consecutive', 'integer'],
    ['daily_maximum', 'integer'],
    ['minimum_distribution', 'integer'],
    ['precedence', 'course_requirement'],
    ['teacher_continuity', 'integer'],
    ['teacher_compactness', undefined],
    ['morning_preference', undefined],
    ['preserve_base_schedule', undefined],
  ])('creates a valid business payload for %s', (ruleType, fieldType) => {
    const template = catalog(ruleType, fieldType)
    const payload = buildPayload(input(template))
    expect(payload.rule_type).toBe(ruleType)
    expect(payload.schema_version).toBe(1)
    expect(payload.effective_from).toBeNull()
    expect(payload.effective_to).toBeNull()
    expect(validateEditor(template, payload)).toBe(true)
  })

  it('converts one-based lesson occurrence to the API zero-based value', () => {
    const template = catalog('fixed_time', 'slot')
    const payload = buildPayload({ ...input(template), occurrence: 3 })
    expect(payload.parameters.occurrence).toBe(2)
  })

  it('produces a Chinese summary without raw JSON or internal identifiers', () => {
    const payload = buildPayload(input(catalog('daily_maximum', 'integer')))
    const summary = ruleSummary(payload as unknown as Rule, {
      teacherMap: {},
      classMap: {},
      requirementMap: { 'requirement-1': '高一1班 · 数学' },
      periodMap: { '1': '第1节' },
    }, '每日最多次数')
    expect(summary).toBe('高一1班 · 数学每天最多安排 2 次')
    expect(summary).not.toContain('{')
    expect(summary).not.toContain('requirement-1')
  })
})
