import { useEffect, useMemo, useRef, useState } from 'react'
import { AlertTriangle, CheckCircle2, FileCheck2, FileSpreadsheet, UploadCloud } from 'lucide-react'
import { api } from '../api/client'
import { useTerm } from '../term/TermContext'
import page from './Page.module.css'

const types = [
  ['teachers', '教师信息'], ['admin_classes', '行政班'],
  ['students', '学生与选科'], ['rooms', '教室'],
  ['teaching_classes', '教学班'], ['teaching_class_memberships', '教学班成员'],
  ['course_requirements', '课程课时'], ['teacher_unavailable', '教师不可排'],
  ['collective_preparation', '集体备课'], ['fixed_activities', '固定活动'],
]

type ImportResult = Awaited<ReturnType<typeof api.uploadImport>>

const levelLabels: Record<string, string> = { error: '错误', warning: '警告', pending: '待补充' }
const levelClass: Record<string, string> = {
  error: `${page.notice} ${page.noticeError}`,
  warning: `${page.notice} ${page.noticeWarning}`,
  pending: page.notice,
}

export default function ImportPage() {
  const { activeTerm } = useTerm()
  const [type, setType] = useState('teachers')
  const [file, setFile] = useState<File | null>(null)
  const [encoding, setEncoding] = useState('')
  const [result, setResult] = useState<ImportResult | null>(null)
  const [mapping, setMapping] = useState<Record<string, string>>({})
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(false)
  const [confirmPending, setConfirmPending] = useState(false)
  const fileInput = useRef<HTMLInputElement>(null)
  // Guards against a slow response from a superseded selection overwriting the
  // result of the current one.
  const requestToken = useRef(0)
  const idempotencyKey = useRef('')

  const clearResult = () => {
    requestToken.current += 1
    setLoading(false)
    setResult(null); setError(''); setMapping({}); setConfirmPending(false)
    idempotencyKey.current = ''
  }

  useEffect(() => {
    // Changing file, type or term invalidates any earlier check.
    requestToken.current += 1
    setLoading(false)
    setResult(null); setError(''); setFile(null); setMapping({}); setConfirmPending(false)
    idempotencyKey.current = ''
    if (fileInput.current) fileInput.current.value = ''
  }, [type, activeTerm?.id])

  useEffect(() => { if (result) setMapping(result.mapping) }, [result])

  const columnFor = useMemo(() => {
    const reverse: Record<string, string> = {}
    for (const [column, field] of Object.entries(mapping)) reverse[field] = column
    return reverse
  }, [mapping])
  const mappedFields = useMemo(
    () => (result?.field_results ?? []).filter((field) => columnFor[field.field]),
    [result, columnFor],
  )
  const mappingDirty = useMemo(() => {
    if (!result) return false
    const saved = Object.entries(result.mapping).sort(([left], [right]) => left.localeCompare(right))
    const current = Object.entries(mapping).sort(([left], [right]) => left.localeCompare(right))
    return JSON.stringify(saved) !== JSON.stringify(current)
  }, [result, mapping])

  const canUpload = Boolean(file) && Boolean(activeTerm) && !loading
  const blockedReason = !activeTerm
    ? '当前没有启用中的学期，无法导入。'
    : !file ? '请先选择文件。' : ''

  const run = async (action: () => Promise<ImportResult>) => {
    const token = ++requestToken.current
    setLoading(true); setError('')
    try {
      const next = await action()
      if (token === requestToken.current) setResult(next)
    } catch (reason) {
      if (token === requestToken.current) {
        setError(reason instanceof Error ? reason.message : '操作失败')
      }
    } finally {
      if (token === requestToken.current) setLoading(false)
    }
  }

  const upload = async () => {
    if (!file || !activeTerm) return
    idempotencyKey.current = crypto.randomUUID()
    const form = new FormData()
    form.append('term_id', activeTerm.id)
    form.append('import_type', type)
    form.append('mode', 'upsert')
    if (encoding) form.append('encoding', encoding)
    form.append('file', file)
    await run(() => api.uploadImport(form))
  }
  const saveMapping = async () => {
    if (result) await run(() => api.setImportMapping(result.batch_id, mapping))
  }
  const revalidate = async () => {
    if (result) await run(() => api.validateImport(result.batch_id))
  }
  const commit = async () => {
    if (!result || mappingDirty || (count('pending') > 0 && !confirmPending)) return
    // Reuse the key across retries so a repeated submit is the same operation.
    if (!idempotencyKey.current) idempotencyKey.current = crypto.randomUUID()
    await run(() => api.commitImport(result.batch_id, idempotencyKey.current, confirmPending))
  }
  const assign = (field: string, column: string) => {
    setMapping((current) => {
      const next: Record<string, string> = {}
      for (const [source, target] of Object.entries(current)) {
        if (target !== field) next[source] = target
      }
      if (column) next[column] = field
      return next
    })
  }

  const summary = result?.summary ?? {}
  const count = (key: string) => Number(summary[key] ?? 0)
  const issues = result?.issues ?? []
  const grouped = useMemo(() => ({
    error: issues.filter((item) => item.level === 'error'),
    warning: issues.filter((item) => item.level === 'warning'),
    pending: issues.filter((item) => item.level === 'pending'),
  }), [issues])
  const related = (summary.related ?? {}) as Record<string, unknown>
  const subjects = (related.subjects ?? {}) as { matched?: string[]; unconfigured?: string[] }
  const capacityMissing = Number(related.teacher_capacity_missing ?? 0)

  return <div className="page">
    <header className="page-header"><div><span className="eyebrow">排课数据</span><h1>数据导入</h1></div></header>
    <div className={`${page.grid} ${page.twoColumns}`}>
      <section className={page.panel}>
        <div className={page.panelHeader}><div><span className="eyebrow">第一步</span><h2>选择数据类型与文件</h2></div><FileSpreadsheet color="var(--success)" /></div>
        <div className={page.form}>
          <label><span>导入类型</span><select value={type} onChange={(event) => setType(event.target.value)}>{types.map(([key, label]) => <option value={key} key={key}>{label}</option>)}</select></label>
          <label><span>文件编码</span><select value={encoding} onChange={(event) => { clearResult(); setEncoding(event.target.value) }}>
            <option value="">自动（UTF-8）</option>
            <option value="utf-8">UTF-8</option>
            <option value="gb18030">GB18030</option>
          </select></label>
          <label className={page.notice}><UploadCloud /><span><strong>选择 .xlsx 或 .csv 文件</strong><br />首行应为字段名称，系统会自动匹配常用中文列名。非 UTF-8 文件请在上方显式选择 GB18030。</span><input ref={fileInput} type="file" accept=".xlsx,.csv" onChange={(event) => { clearResult(); setFile(event.target.files?.[0] ?? null) }} /></label>
          {file && <div className={page.notice}><FileSpreadsheet size={14} /><span>{file.name}（{(file.size / 1024).toFixed(1)} KB）</span></div>}
          <button className="button button-primary" onClick={() => void upload()} disabled={!canUpload}>{loading ? '正在检查…' : '上传并检查'}</button>
          {blockedReason && <div className={page.notice}><AlertTriangle size={14} /><span>{blockedReason}</span></div>}
        </div>
        {error && <div className="error-banner"><span>{error}</span></div>}
      </section>

      <section className={page.panel}>
          <div className={page.panelHeader}><div><span className="eyebrow">第二步</span><h2 data-testid="import-filename">{result ? result.filename : '检查结果'}</h2></div>{result && <FileCheck2 color={result.status === 'invalid' ? 'var(--danger)' : 'var(--success)'} />}</div>
        {!result ? <div className="empty"><FileSpreadsheet /><strong>尚未上传文件</strong></div> : <>
          <div className={`${page.grid} ${page.threeColumns}`}>
            <div className={page.metric}><span>数据行</span><strong data-testid="import-rows">{count('rows')}</strong></div>
            <div className={page.metric}><span>错误</span><strong data-testid="import-errors">{count('errors')}</strong></div>
            <div className={page.metric}><span>待补充</span><strong data-testid="import-pending">{count('pending')}</strong></div>
          </div>
          <div className={page.notice} data-testid="import-status"><span>状态：{result.status}</span></div>

          <h3 className={page.sectionTitle}>字段映射</h3>
          <div className={page.notice}><span>未匹配的列：{result.unmapped_columns.length ? result.unmapped_columns.join('、') : '无'}</span></div>
          <div className={page.scrollArea}><table className={page.table}><thead><tr><th>系统字段</th><th>来源列</th></tr></thead><tbody>
            {result.field_results.map((field) => <tr key={field.field}>
              <td>{field.label}{field.required && <strong> *</strong>}</td>
              <td><select aria-label={field.label} value={columnFor[field.field] ?? ''} onChange={(event) => assign(field.field, event.target.value)}>
                <option value="">未映射</option>
                {result.headers.map((header) => <option value={header} key={header}>{header}</option>)}
              </select></td>
            </tr>)}
          </tbody></table></div>
          <div className={page.actions}>
            <button className="button" onClick={() => void saveMapping()} disabled={loading || !mappingDirty}>保存映射并重新检查</button>
            <button className="button" onClick={() => void revalidate()} disabled={loading || mappingDirty}>重新检查</button>
          </div>
          {mappingDirty && <div className="warning-banner"><strong>字段映射已修改</strong><span>请先保存映射并重新检查，未重新检查前不能正式导入。</span></div>}

          <h3 className={page.sectionTitle}>数据预览（前 {result.preview_rows.length} 行）</h3>
          <div className={page.scrollArea}><table className={page.table}><thead><tr><th>行</th>
            {mappedFields.map((field) => <th key={field.field}>{field.label}</th>)}
          </tr></thead><tbody>
            {result.preview_rows.map((row) => <tr key={String(row.__row__)}><td>{String(row.__row__)}</td>
              {mappedFields.map((field) => <td key={field.field}>{String(row[field.field] ?? '')}</td>)}
            </tr>)}
          </tbody></table></div>

          {(['error', 'warning', 'pending'] as const).map((level) => grouped[level].length > 0 && <div key={level}>
            <h3 className={page.sectionTitle}>{levelLabels[level]}（{grouped[level].length}）</h3>
            {grouped[level].map((item, index) => <div className={levelClass[level]} key={`${item.code}-${item.row_number ?? 0}-${index}`}>
              <span><strong>{item.title}</strong>{item.field ? ` · ${item.field}` : ''}<br />{item.detail}</span>
            </div>)}
          </div>)}

          {(subjects.matched ?? []).length > 0 && <div className={page.notice}><span>已匹配科目：{(subjects.matched ?? []).join('、')}</span></div>}
          {(subjects.unconfigured ?? []).length > 0 && <div className="warning-banner"><strong>科目需在预览中确认</strong><span>以下科目尚未配置，提交后将按标准代码创建：{(subjects.unconfigured ?? []).join('、')}</span></div>}
          {capacityMissing > 0 && <div className="warning-banner"><strong>教师周容量待补充</strong><span>{capacityMissing} 名教师未提供周课时上限，补齐前不能启动自动排课。</span></div>}

          {result.status === 'validated' && <div className={page.actions} data-testid="import-actions">
            {count('pending') > 0 && <label className={page.notice}><input type="checkbox" checked={confirmPending} onChange={(event) => setConfirmPending(event.target.checked)} /><span>确认按当前数据导入</span></label>}
            <button className="button button-primary" onClick={() => void commit()} disabled={loading || mappingDirty || (count('pending') > 0 && !confirmPending)}>{loading ? '正在提交…' : '确认正式导入'}</button>
          </div>}
          {result.status === 'invalid' && <div className="error-banner"><span>存在 {count('errors')} 项错误，修正后请重新检查再提交。</span></div>}
          {result.status === 'committed' && <div className={page.notice} data-testid="import-committed"><CheckCircle2 color="var(--success)" /><span><strong>导入已提交</strong><br />新增 {count('created')} 条，更新 {count('updated')} 条。</span></div>}
        </>}
      </section>
    </div>
  </div>
}
