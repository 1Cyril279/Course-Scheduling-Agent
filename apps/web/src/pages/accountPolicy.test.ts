import { describe, expect, it } from 'vitest'
import { togglePermission } from './accountPolicy'
import type { PermissionCatalog } from '../api/client'

const catalog: PermissionCatalog = {
  permissions: [
    { code: 'data.view', name: '读取', group: '数据', dependencies: [] },
    {
      code: 'student.pii.view',
      name: '学生',
      group: '数据',
      dependencies: ['data.view'],
    },
    {
      code: 'data.manage',
      name: '维护',
      group: '数据',
      dependencies: ['student.pii.view', 'data.view'],
    },
    {
      code: 'schedule.run',
      name: '排课',
      group: '排课',
      dependencies: ['data.manage'],
    },
    {
      code: 'schedule.view.own',
      name: '本人',
      group: '排课',
      dependencies: [],
    },
  ],
  templates: [],
}

describe('custom role permission dependencies', () => {
  it('adds transitive prerequisites without duplicate permissions', () => {
    expect(
      togglePermission(['data.view'], 'schedule.run', true, catalog),
    ).toEqual(['data.manage', 'data.view', 'schedule.run', 'student.pii.view'])
  })
  it('removes all dependent operations while preserving independent permissions', () => {
    expect(
      togglePermission(
        catalog.permissions.map((item) => item.code),
        'data.view',
        false,
        catalog,
      ),
    ).toEqual(['schedule.view.own'])
  })
})
