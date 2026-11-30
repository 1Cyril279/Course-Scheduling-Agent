import type { PermissionCatalog } from '../api/client'

export const roleLabels: Record<string, string> = {
  system_admin: '系统管理员',
  academic_admin: '教务管理员',
  grade_scheduler: '年级排课员',
  teacher: '教师',
}

/** Selecting a permission adds dependencies; removing it removes dependent capabilities. */
export function togglePermission(
  current: string[],
  code: string,
  selected: boolean,
  catalog: PermissionCatalog,
): string[] {
  const next = new Set(current)
  if (selected) {
    const add = (permission: string) => {
      if (next.has(permission)) return
      next.add(permission)
      catalog.permissions
        .find((item) => item.code === permission)
        ?.dependencies.forEach(add)
    }
    add(code)
  } else {
    next.delete(code)
    let changed = true
    while (changed) {
      changed = false
      for (const item of catalog.permissions) {
        if (
          next.has(item.code) &&
          item.dependencies.some((dependency) => !next.has(dependency))
        ) {
          next.delete(item.code)
          changed = true
        }
      }
    }
  }
  return [...next].sort()
}
