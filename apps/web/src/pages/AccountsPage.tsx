import { useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useSearchParams } from 'react-router-dom'
import {
  Check,
  Copy,
  KeyRound,
  Plus,
  Search,
  ShieldCheck,
  Users,
} from 'lucide-react'
import {
  api,
  ApiProblem,
  type Account,
  type AccountCreate,
  type AccountCredentials,
  type AccountRole,
  type RoleCreate,
} from '../api/client'
import { useAuth } from '../auth/AuthContext'
import { canAccess } from '../components/navigation'
import QueryError from '../components/QueryError'
import { roleLabels, togglePermission } from './accountPolicy'
import styles from './AccountsPage.module.css'
import Dialog from './AccountDialog'
import AccountBatchDialog from './AccountBatchDialog'

const actions: Record<string, string> = {
  'account.batch_create': '批量创建账号',
  'account.create': '创建账号',
  'account.update': '修改账号',
  'account.reset_password': '重置密码',
  'account.password_change': '本人修改密码',
  'role.create': '创建角色',
  'role.update': '修改角色',
  'role.delete': '删除角色',
}


function Pager({
  offset,
  total,
  busy,
  onChange,
}: {
  offset: number
  total: number
  busy: boolean
  onChange: (offset: number) => void
}) {
  return (
    <div className={styles.pager}>
      <span>
        共 {total} 条 · 第 {Math.floor(offset / 20) + 1} 页
      </span>
      <div>
        <button
          className="button button-secondary"
          disabled={offset === 0 || busy}
          onClick={() => onChange(Math.max(0, offset - 20))}
        >
          上一页
        </button>
        <button
          className="button button-secondary"
          disabled={offset + 20 >= total || busy}
          onClick={() => onChange(offset + 20)}
        >
          下一页
        </button>
      </div>
    </div>
  )
}

export default function AccountsPage() {
  const { user } = useAuth()
  const can = (permission: string) => canAccess([permission], user?.permissions)
  const client = useQueryClient()
  const [params, setParams] = useSearchParams()
  const tabs = [
    { id: 'users', label: '账号', enabled: can('account.manage') },
    { id: 'roles', label: '角色与权限', enabled: can('role.manage') },
    { id: 'audit', label: '操作记录', enabled: can('account.audit.view') },
  ].filter((tab) => tab.enabled)
  const tab =
    tabs.find((item) => item.id === params.get('tab'))?.id ?? tabs[0]?.id
  const [batchOpen, setBatchOpen] = useState(false)
  const [q, setQ] = useState('')
  const [search, setSearch] = useState('')
  const [roleFilter, setRoleFilter] = useState('')
  const [status, setStatus] = useState('')
  const [offset, setOffset] = useState(0)
  const [auditOffset, setAuditOffset] = useState(0)
  const roles = useQuery({
    queryKey: ['account-roles'],
    queryFn: api.accountRoles,
    enabled: can('account.manage') || can('role.manage'),
  })
  const catalog = useQuery({
    queryKey: ['account-permissions'],
    queryFn: api.permissionCatalog,
    enabled: can('account.manage') || can('role.manage'),
  })
  const options = useQuery({
    queryKey: ['account-options'],
    queryFn: api.accountOptions,
    enabled: can('account.manage'),
  })
  const accounts = useQuery({
    queryKey: ['accounts', search, roleFilter, status, offset],
    queryFn: () =>
      api.accounts({ q: search, role_id: roleFilter, active: status, offset }),
    enabled: tab === 'users',
  })
  const audit = useQuery({
    queryKey: ['account-audit', auditOffset],
    queryFn: () => api.accountAudit(auditOffset),
    enabled: tab === 'audit',
  })
  const [accountForm, setAccountForm] = useState<AccountCreate | null>(null)
  const [editing, setEditing] = useState<Account | null>(null)
  const [roleForm, setRoleForm] = useState<RoleCreate | null>(null)
  const [editingRole, setEditingRole] = useState<AccountRole | null>(null)
  const [credentials, setCredentials] = useState<AccountCredentials | null>(
    null,
  )
  const [confirm, setConfirm] = useState<{
    title: string
    text: string
    execute: () => Promise<void>
  } | null>(null)
  const [error, setError] = useState('')
  const [message, setMessage] = useState('')
  const [busy, setBusy] = useState(false)
  const busyRef = useRef(false)
  const [copied, setCopied] = useState(false)

  const refresh = async () => {
    await Promise.all(
      ['accounts', 'account-roles', 'account-audit', 'account-options'].map((key) =>
        client.invalidateQueries({ queryKey: [key] }),
      ),
    )
  }
  const run = async (operation: () => Promise<void>) => {
    if (busyRef.current) return
    busyRef.current = true
    setBusy(true)
    setError('')
    setMessage('')
    try {
      await operation()
      await refresh()
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '操作失败，请重试')
      if (reason instanceof ApiProblem && reason.status === 409) {
        await refresh()
        if (reason.code === 'entity.revision_conflict') {
          setAccountForm(null)
          setRoleForm(null)
          setConfirm(null)
          setError('数据已被其他操作修改，列表已刷新。请重新打开编辑后重试。')
        }
      }
    } finally {
      busyRef.current = false
      setBusy(false)
    }
  }
  const openAccount = (account?: Account) => {
    setError('')
    setEditing(account ?? null)
    const role = roles.data?.find((item) => item.assignable && item.base_role === 'teacher')
    setAccountForm(
      account
        ? {
            username: account.username,
            display_name: account.display_name,
            role_id: account.role_id ?? '',
            grade_scope: [...account.grade_scope],
            teacher_id: account.teacher_id,
            active: account.active,
          }
        : {
            username: '',
            display_name: '',
            role_id: role?.id ?? '',
            grade_scope: [],
            teacher_id: null,
            active: true,
          },
    )
  }
  const openRole = (role?: AccountRole, copy = false) => {
    setError('')
    setEditingRole(copy ? null : (role ?? null))
    const template = catalog.data?.templates[0]
    setRoleForm({
      name: role ? `${role.name}${copy ? '（副本）' : ''}` : '',
      base_role: (role?.base_role ??
        template?.base_role ??
        'teacher') as RoleCreate['base_role'],
      permissions:
        role?.permissions.filter((code) =>
          catalog.data?.templates
            .find((entry) => entry.base_role === role.base_role)
            ?.permissions.includes(code),
        ) ??
        template?.permissions ??
        [],
    })
  }
  const selectedRole = roles.data?.find(
    (role) => role.id === accountForm?.role_id,
  )
  const selectedTemplate = catalog.data?.templates.find(
    (template) => template.base_role === roleForm?.base_role,
  )
  const formError = error && (
    <div className="error-banner" role="alert">
      {error}
    </div>
  )
  const saveAccount = (event: React.FormEvent) => {
    event.preventDefault()
    if (!accountForm) return
    void run(async () => {
      if (editing) {
        await api.patchAccount(editing.id, {
          expected_revision: editing.revision,
          display_name: accountForm.display_name,
          role_id: accountForm.role_id,
          grade_scope: accountForm.grade_scope,
          teacher_id: accountForm.teacher_id,
          active: accountForm.active,
        })
        setMessage('账号已更新')
      } else {
        const result = await api.createAccount(accountForm)
        setCopied(false)
        setCredentials(result)
        setMessage('账号已创建')
      }
      setAccountForm(null)
    })
  }
  const saveRole = (event: React.FormEvent) => {
    event.preventDefault()
    if (!roleForm) return
    void run(async () => {
      if (editingRole)
        await api.patchAccountRole(editingRole.id, {
          name: roleForm.name,
          permissions: roleForm.permissions ?? [],
          expected_revision: editingRole.revision,
        })
      else await api.createAccountRole(roleForm)
      setRoleForm(null)
      setMessage(editingRole ? '角色已更新' : '角色已创建')
    })
  }
  const date = (value: string | null) =>
    value
      ? new Date(
          value.endsWith('Z') || /[+-]\d\d:\d\d$/.test(value)
            ? value
            : `${value}Z`,
        ).toLocaleString('zh-CN')
      : '尚未登录'

  return (
    <div className="page">
      <header className="page-header">
        <div>
          <span className="eyebrow">账号与安全</span>
          <h1>账号管理</h1>
          <p>为每位成员配置合适的角色与数据范围。</p>
        </div>
        <span className={styles.schoolBadge}>
          <ShieldCheck size={16} />
          {user?.school_name}
        </span>
      </header>
      <div className={styles.tabs} role="tablist" aria-label="账号管理分类">
        {tabs.map((item) => (
          <button
            key={item.id}
            role="tab"
            aria-selected={tab === item.id}
            onClick={() => {
              setParams({ tab: item.id })
              setError('')
              setMessage('')
            }}
          >
            {item.label}
          </button>
        ))}
      </div>
      {error && !accountForm && !roleForm && !confirm && formError}
      {message && (
        <div className={styles.success} role="status">
          <Check size={16} />
          {message}
        </div>
      )}
      {batchOpen && <AccountBatchDialog onClose={() => setBatchOpen(false)} onCreated={refresh} />}
      {tab === 'users' && (
        <section className={`panel ${styles.section}`}>
          <div className={styles.toolbar}>
            <form
              className={styles.search}
              onSubmit={(event) => {
                event.preventDefault()
                setSearch(q.trim())
                setOffset(0)
              }}
            >
              <Search size={16} />
              <input
                aria-label="搜索账号"
                placeholder="搜索账号或姓名"
                value={q}
                onChange={(event) => setQ(event.target.value)}
              />
              <button className="button button-secondary">搜索</button>
            </form>
            <select
              aria-label="角色筛选"
              value={roleFilter}
              onChange={(event) => {
                setRoleFilter(event.target.value)
                setOffset(0)
              }}
            >
              <option value="">全部角色</option>
              {roles.data?.map((role) => (
                <option key={role.id} value={role.id}>
                  {role.name}
                </option>
              ))}
            </select>
            <select
              aria-label="状态筛选"
              value={status}
              onChange={(event) => {
                setStatus(event.target.value)
                setOffset(0)
              }}
            >
              <option value="">全部状态</option>
              <option value="true">启用</option>
              <option value="false">停用</option>
            </select>
            <button className="button button-secondary" onClick={() => setBatchOpen(true)} disabled={busy || !roles.data?.some(role => role.assignable)}>批量创建</button>
            <button
              className="button button-primary"
              onClick={() => openAccount()}
              disabled={busy || !roles.data?.some((role) => role.assignable)}
            >
              <Plus size={16} />
              创建账号
            </button>
          </div>
          {roles.isError && (
            <QueryError
              error={roles.error}
              title="角色加载失败"
              onRetry={() => void roles.refetch()}
            />
          )}
          {accounts.isError ? (
            <QueryError
              error={accounts.error}
              title="账号加载失败"
              onRetry={() => void accounts.refetch()}
            />
          ) : accounts.isLoading ? (
            <div className="skeleton" />
          ) : (
            <>
              <div className={styles.tableScroll}>
                <table className={styles.table}>
                  <thead>
                    <tr>
                      <th>成员</th>
                      <th>角色</th>
                      <th>数据范围</th>
                      <th>状态</th>
                      <th>最近登录</th>
                      <th>操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {accounts.data?.items.map((account) => (
                      <tr key={account.id}>
                        <td>
                          <strong>{account.display_name}</strong>
                          <small>
                            {account.username}
                            {account.id === user?.id ? ' · 当前账号' : ''}
                          </small>
                        </td>
                        <td>
                          <span className="status purple">
                            {account.role_name}
                          </span>
                          {account.role_name !== roleLabels[account.role] && (
                            <small>{roleLabels[account.role]}模板</small>
                          )}
                        </td>
                        <td>
                          {account.role === 'grade_scheduler'
                            ? account.grade_scope.join('、')
                            : account.role === 'teacher'
                              ? (account.teacher_name ?? '教师档案待绑定')
                              : '本校全校'}
                        </td>
                        <td>
                          <span
                            className={`status ${account.active ? 'success' : 'danger'}`}
                          >
                            {account.active ? '启用' : '停用'}
                          </span>
                          {account.must_change_password && (
                            <small>首次登录需改密</small>
                          )}
                        </td>
                        <td>{date(account.last_login_at)}</td>
                        <td>
                          <div className={styles.rowActions}>
                            <button
                              disabled={busy || !account.manageable}
                              onClick={() => openAccount(account)}
                            >
                              编辑
                            </button>
                            <button
                              disabled={busy || !account.manageable}
                              onClick={() => {
                                setError('')
                                setConfirm({
                                  title: account.active
                                    ? '停用账号'
                                    : '启用账号',
                                  text: account.active
                                    ? `停用 ${account.display_name} 后，该账号所有会话立即失效。`
                                    : `启用 ${account.display_name} 后，可以重新登录。`,
                                  execute: async () => {
                                    await api.patchAccount(account.id, {
                                      expected_revision: account.revision,
                                      active: !account.active,
                                    })
                                    setConfirm(null)
                                    setMessage('账号状态已更新')
                                  },
                                })
                              }}
                            >
                              {account.active ? '停用' : '启用'}
                            </button>
                            <button
                              disabled={busy || !account.manageable}
                              onClick={() => {
                                setError('')
                                setConfirm({
                                  title: '重置密码',
                                  text: `为 ${account.display_name} 生成临时密码并撤销所有现有会话；下次登录必须改密。`,
                                  execute: async () => {
                                    const result =
                                      await api.resetAccountPassword(
                                        account.id,
                                        account.revision,
                                      )
                                    setConfirm(null)
                                    setCopied(false)
                                    setCredentials(result)
                                    setMessage('密码已重置')
                                  },
                                })
                              }}
                            >
                              重置密码
                            </button>
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              {!accounts.data?.items.length && (
                <div className="empty">
                  <Users size={28} />
                  <strong>没有匹配的账号</strong>
                  <p>调整筛选条件，或创建新的成员账号。</p>
                </div>
              )}
              <Pager
                offset={offset}
                total={accounts.data?.total ?? 0}
                busy={accounts.isFetching}
                onChange={setOffset}
              />
            </>
          )}
        </section>
      )}
      {tab === 'roles' && (
        <section className={`panel ${styles.section}`}>
          <div className={styles.toolbar}>
            <div>
              <h2>角色与权限</h2>
              <p>复制业务模板后删减权限，数据范围始终由模板限定。</p>
            </div>
            <button
              className="button button-primary"
              disabled={busy || !catalog.data}
              onClick={() => openRole()}
            >
              <Plus size={16} />
              创建角色
            </button>
          </div>
          {catalog.isError && (
            <QueryError
              error={catalog.error}
              title="权限目录加载失败"
              onRetry={() => void catalog.refetch()}
            />
          )}
          {roles.isError ? (
            <QueryError
              error={roles.error}
              title="角色加载失败"
              onRetry={() => void roles.refetch()}
            />
          ) : roles.isLoading ? (
            <div className="skeleton" />
          ) : (
            <div className={styles.roleGrid}>
              {roles.data?.map((role) => (
                <article className={styles.roleCard} key={role.id}>
                  <div className={styles.roleHeading}>
                    <ShieldCheck size={21} />
                    <div>
                      <h3>{role.name}</h3>
                      <small>
                        {roleLabels[role.base_role]} ·{' '}
                        {role.built_in ? '内置角色' : '自定义角色'}
                      </small>
                    </div>
                    <span>{role.user_count} 人</span>
                  </div>
                  <div className={styles.permissionTags}>
                    {role.permissions.includes('*') ? (
                      <span>本校全部权限</span>
                    ) : role.permissions.length ? (
                      role.permissions.map((code) => (
                        <span key={code}>
                          {catalog.data?.permissions.find(
                            (permission) => permission.code === code,
                          )?.name ?? code}
                        </span>
                      ))
                    ) : (
                      <span>暂无业务权限</span>
                    )}
                  </div>
                  <footer>
                    <button
                      className="button button-secondary"
                      disabled={
                        busy ||
                        role.base_role === 'system_admin' ||
                        !catalog.data?.templates.some(
                          (template) => template.base_role === role.base_role,
                        )
                      }
                      onClick={() => openRole(role, true)}
                    >
                      <Copy size={14} />
                      复制模板
                    </button>
                    {!role.built_in && (
                      <>
                        <button
                          className="button button-secondary"
                          disabled={busy || !role.editable || !catalog.data}
                          onClick={() => openRole(role)}
                        >
                          编辑
                        </button>
                        <button
                          className={styles.dangerButton}
                          disabled={
                            busy || !role.editable || role.user_count > 0
                          }
                          onClick={() => {
                            setError('')
                            setConfirm({
                              title: '删除角色',
                              text: `删除未使用的角色“${role.name}”。`,
                              execute: async () => {
                                await api.deleteAccountRole(
                                  role.id,
                                  role.revision,
                                )
                                setConfirm(null)
                                setMessage('角色已删除')
                              },
                            })
                          }}
                        >
                          删除
                        </button>
                      </>
                    )}
                  </footer>
                </article>
              ))}
            </div>
          )}
          {catalog.data && roles.data && (
            <details className={styles.matrix}>
              <summary>查看权限矩阵</summary>
              <div className={styles.tableScroll}>
                <table className={styles.table}>
                  <thead>
                    <tr>
                      <th>业务权限</th>
                      {roles.data.map((role) => (
                        <th key={role.id}>{role.name}</th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {catalog.data.permissions.map((permission) => (
                      <tr key={permission.code}>
                        <td>{permission.name}</td>
                        {roles.data?.map((role) => (
                          <td key={role.id}>
                            {role.permissions.includes('*') ||
                            role.permissions.includes(permission.code)
                              ? '✓'
                              : '—'}
                          </td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </details>
          )}
        </section>
      )}
      {tab === 'audit' && (
        <section className={`panel ${styles.section}`}>
          <div className={styles.toolbar}>
            <div>
              <h2>操作记录</h2>
              <p>显示当前管理范围内的账号与角色变更。</p>
            </div>
          </div>
          {audit.isError ? (
            <QueryError
              error={audit.error}
              title="操作记录加载失败"
              onRetry={() => void audit.refetch()}
            />
          ) : audit.isLoading ? (
            <div className="skeleton" />
          ) : (
            <>
              <div className={styles.tableScroll}>
                <table className={styles.table}>
                  <thead>
                    <tr>
                      <th>时间</th>
                      <th>操作者</th>
                      <th>操作</th>
                      <th>对象</th>
                      <th>变更</th>
                    </tr>
                  </thead>
                  <tbody>
                    {audit.data?.items.map((record) => (
                      <tr key={record.id}>
                        <td>{date(record.created_at)}</td>
                        <td>{record.actor_name}</td>
                        <td>{actions[record.action] ?? record.action}</td>
                        <td>
                          {String(
                            record.after?.display_name ??
                              record.after?.name ??
                              record.before?.display_name ??
                              record.before?.name ??
                              record.entity_id,
                          )}
                        </td>
                        <td>
                          <details>
                            <summary>查看详情</summary>
                            <pre>
                              {JSON.stringify(
                                { 变更前: record.before, 变更后: record.after },
                                null,
                                2,
                              )}
                            </pre>
                          </details>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              {!audit.data?.items.length && (
                <div className="empty">
                  <strong>暂无操作记录</strong>
                </div>
              )}
              <Pager
                offset={auditOffset}
                total={audit.data?.total ?? 0}
                busy={audit.isFetching}
                onChange={setAuditOffset}
              />
            </>
          )}
        </section>
      )}
      {accountForm && (
        <Dialog
          title={editing ? '编辑账号' : '创建账号'}
          busy={busy}
          onClose={() => setAccountForm(null)}
        >
          <form className={styles.form} onSubmit={saveAccount}>
            {formError}
            {options.isError && (
              <QueryError
                error={options.error}
                title="账号范围选项加载失败"
                onRetry={() => void options.refetch()}
              />
            )}
            <label>
              账号
              <input
                required
                maxLength={80}
                pattern="[A-Za-z0-9_.@\-]+"
                disabled={Boolean(editing)}
                value={accountForm.username}
                onChange={(event) =>
                  setAccountForm({
                    ...accountForm,
                    username: event.target.value,
                  })
                }
                autoComplete="off"
              />
              <small>使用字母、数字或 . _ @ -；创建后不可修改。</small>
            </label>
            <label>
              姓名
              <input
                required
                maxLength={120}
                value={accountForm.display_name}
                onChange={(event) =>
                  setAccountForm({
                    ...accountForm,
                    display_name: event.target.value,
                  })
                }
              />
            </label>
            <label>
              角色
              <select
                required
                value={accountForm.role_id}
                onChange={(event) =>
                  setAccountForm({
                    ...accountForm,
                    role_id: event.target.value,
                    grade_scope: [],
                    teacher_id: null,
                  })
                }
              >
                <option value="">请选择角色</option>
                {roles.data
                  ?.filter(
                    (role) => role.assignable || role.id === editing?.role_id,
                  )
                  .map((role) => (
                    <option key={role.id} value={role.id}>
                      {role.name}
                    </option>
                  ))}
              </select>
            </label>
            {selectedRole?.base_role === 'grade_scheduler' && (
              <fieldset>
                <legend>授权年级（至少选择一个）</legend>
                <div className={styles.checks}>
                  {options.data?.grades.map((grade) => (
                    <label key={grade}>
                      <input
                        type="checkbox"
                        checked={accountForm.grade_scope?.includes(grade)}
                        onChange={(event) =>
                          setAccountForm({
                            ...accountForm,
                            grade_scope: event.target.checked
                              ? [...(accountForm.grade_scope ?? []), grade]
                              : accountForm.grade_scope?.filter(
                                  (item) => item !== grade,
                                ),
                          })
                        }
                      />
                      {grade}
                    </label>
                  ))}
                </div>
                {!options.data?.grades.length && (
                  <small>请先建立班级或教师的年级资料。</small>
                )}
              </fieldset>
            )}
            {selectedRole?.base_role === 'teacher' && (
              <label>
                绑定教师档案
                <select
                  value={accountForm.teacher_id ?? ''}
                  onChange={(event) =>
                    setAccountForm({
                      ...accountForm,
                      teacher_id: event.target.value || null,
                    })
                  }
                >
                  <option value="">暂不绑定（课表为空）</option>
                  {options.data?.teachers.map((teacher) => (
                    <option key={teacher.id} value={teacher.id}>
                      {teacher.name} · {teacher.employee_no}
                    </option>
                  ))}
                </select>
              </label>
            )}
            <label className={styles.inline}>
              <input
                type="checkbox"
                checked={accountForm.active ?? true}
                onChange={(event) =>
                  setAccountForm({
                    ...accountForm,
                    active: event.target.checked,
                  })
                }
              />
              启用账号
            </label>
            <p className={styles.notice}>
              {editing
                ? '角色、范围、绑定或状态变更后，该账号需要重新登录。'
                : '创建后将生成临时密码，首次登录必须修改密码。'}
            </p>
            <div className={styles.formActions}>
              <button
                type="button"
                className="button button-secondary"
                disabled={busy}
                onClick={() => setAccountForm(null)}
              >
                取消
              </button>
              <button
                className="button button-primary"
                disabled={
                  busy ||
                  !selectedRole ||
                  (selectedRole.base_role === 'grade_scheduler' &&
                    !accountForm.grade_scope?.length)
                }
              >
                {busy ? '保存中…' : '保存账号'}
              </button>
            </div>
          </form>
        </Dialog>
      )}
      {roleForm && (
        <Dialog
          title={editingRole ? '编辑角色' : '创建角色'}
          busy={busy}
          onClose={() => setRoleForm(null)}
        >
          <form className={styles.form} onSubmit={saveRole}>
            {formError}
            <label>
              角色名称
              <input
                required
                maxLength={120}
                value={roleForm.name}
                onChange={(event) =>
                  setRoleForm({ ...roleForm, name: event.target.value })
                }
              />
            </label>
            <label>
              业务模板
              <select
                value={roleForm.base_role}
                disabled={Boolean(editingRole)}
                onChange={(event) => {
                  const template = catalog.data?.templates.find(
                    (item) => item.base_role === event.target.value,
                  )
                  if (template)
                    setRoleForm({
                      ...roleForm,
                      base_role: template.base_role,
                      permissions: [...template.permissions],
                    })
                }}
              >
                {catalog.data?.templates.map((template) => (
                  <option key={template.base_role} value={template.base_role}>
                    {template.name}
                  </option>
                ))}
              </select>
            </label>
            <p className={styles.notice}>
              勾选权限会自动加入必需的读取权限；取消权限会同时移除依赖它的操作。权限修改后，使用该角色的账号需要重新登录。
            </p>
            {[
              ...new Set(
                catalog.data?.permissions
                  .filter((item) =>
                    selectedTemplate?.permissions.includes(item.code),
                  )
                  .map((item) => item.group),
              ),
            ].map((group) => (
              <fieldset key={group}>
                <legend>{group}</legend>
                <div className={styles.checks}>
                  {catalog.data?.permissions
                    .filter(
                      (item) =>
                        item.group === group &&
                        selectedTemplate?.permissions.includes(item.code),
                    )
                    .map((permission) => (
                      <label key={permission.code}>
                        <input
                          type="checkbox"
                          checked={roleForm.permissions?.includes(
                            permission.code,
                          )}
                          onChange={(event) =>
                            catalog.data &&
                            setRoleForm({
                              ...roleForm,
                              permissions: togglePermission(
                                roleForm.permissions ?? [],
                                permission.code,
                                event.target.checked,
                                catalog.data,
                              ),
                            })
                          }
                        />
                        {permission.name}
                      </label>
                    ))}
                </div>
              </fieldset>
            ))}
            <div className={styles.formActions}>
              <button
                type="button"
                className="button button-secondary"
                disabled={busy}
                onClick={() => setRoleForm(null)}
              >
                取消
              </button>
              <button className="button button-primary" disabled={busy}>
                {busy ? '保存中…' : '保存角色'}
              </button>
            </div>
          </form>
        </Dialog>
      )}
      {credentials && (
        <Dialog title="临时密码" onClose={() => setCredentials(null)}>
          <div className={styles.form}>
            <KeyRound size={30} />
            <p>
              <strong>{credentials.user.display_name}</strong>（
              {credentials.user.username}）
            </p>
            <p className={styles.notice}>
              请现在复制并交给该成员。关闭后无法再次查看，首次登录必须修改密码。
            </p>
            <output className={styles.password}>
              {credentials.temporary_password}
            </output>
            <button
              className="button button-primary"
              onClick={() => {
                void navigator.clipboard
                  .writeText(credentials.temporary_password)
                  .then(() => setCopied(true))
                  .catch(() => setError('复制失败，请手动选择临时密码复制'))
              }}
            >
              <Copy size={15} />
              {copied ? '已复制' : '复制临时密码'}
            </button>
            {formError}
            <button
              className="button button-secondary"
              onClick={() => setCredentials(null)}
            >
              已保存，关闭
            </button>
          </div>
        </Dialog>
      )}
      {confirm && (
        <Dialog
          title={confirm.title}
          busy={busy}
          onClose={() => setConfirm(null)}
        >
          <div className={styles.form}>
            {formError}
            <p>{confirm.text}</p>
            <div className={styles.formActions}>
              <button
                className="button button-secondary"
                disabled={busy}
                onClick={() => setConfirm(null)}
              >
                取消
              </button>
              <button
                className="button button-primary"
                disabled={busy}
                onClick={() => void run(confirm.execute)}
              >
                {busy ? '处理中…' : '确认'}
              </button>
            </div>
          </div>
        </Dialog>
      )}
    </div>
  )
}
