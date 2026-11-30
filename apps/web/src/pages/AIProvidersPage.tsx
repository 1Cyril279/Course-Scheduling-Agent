import { useEffect, useMemo, useState } from 'react'
import { Bot, CheckCircle2, Gauge, Pencil, Plus, RefreshCw, ServerCog } from 'lucide-react'
import {
  api,
  type AIModel,
  type AIProvider,
  type AIProviderCreate,
  type AIProviderPreset,
} from '../api/client'
import { useAuth } from '../auth/AuthContext'
import page from './Page.module.css'
import styles from './AIProvidersPage.module.css'

const emptyForm: AIProviderCreate = {
  kind: 'deepseek',
  protocol: 'openai_chat',
  name: 'DeepSeek',
  scope: 'personal',
  base_url: 'https://api.deepseek.com',
  models_url: 'https://api.deepseek.com/models',
  model: '',
  api_key: '',
  custom_headers: {},
  settings: {
    timeout_seconds: 90,
    retry_count: 2,
    temperature: 0,
    max_output_tokens: 4096,
    enable_thinking: false,
    structured_output: 'auto',
    vision_support: 'auto',
  },
  is_default: false,
  enabled: true,
  notes: '',
}

type HeaderRow = { id: string; name: string; value: string }

const protocols: { value: AIProviderCreate['protocol']; label: string }[] = [
  { value: 'openai_chat', label: 'OpenAI Chat Completions' },
  { value: 'openai_responses', label: 'OpenAI Responses' },
  { value: 'anthropic_messages', label: 'Anthropic Messages' },
  { value: 'gemini_generate_content', label: 'Gemini Generate Content' },
]

function protocolLabel(value: string) {
  return protocols.find((protocol) => protocol.value === value)?.label ?? '未知协议'
}

function headerRows(headers: Record<string, string>): HeaderRow[] {
  return Object.entries(headers).map(([name, value], index) => ({ id: `${index}-${name}`, name, value }))
}

function scopeLabel(profile: AIProvider) {
  return profile.scope === 'school' ? '学校共享' : '个人私有'
}

export default function AIProvidersPage() {
  const { user } = useAuth()
  const [providers, setProviders] = useState<AIProvider[]>([])
  const [presets, setPresets] = useState<AIProviderPreset[]>([])
  const [form, setForm] = useState<AIProviderCreate>({ ...emptyForm })
  const [editing, setEditing] = useState<AIProvider | null>(null)
  const [headers, setHeaders] = useState<HeaderRow[]>([])
  const [models, setModels] = useState<AIModel[]>([])
  const [result, setResult] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  const load = async () => {
    const [providerRows, presetRows] = await Promise.all([
      api.aiProviders(),
      api.aiProviderPresets(),
    ])
    setProviders(providerRows)
    setPresets(presetRows)
  }

  useEffect(() => {
    void load().catch((reason: unknown) =>
      setError(reason instanceof Error ? reason.message : 'AI 接入配置加载失败'),
    )
  }, [])

  const selectedPreset = useMemo(
    () => presets.find((item) => item.kind === form.kind),
    [form.kind, presets],
  )

  const choosePreset = (kind: AIProviderCreate['kind']) => {
    const preset = presets.find((item) => item.kind === kind)
    setEditing(null)
    setModels([])
    setResult('')
    setForm({
      ...emptyForm,
      kind,
      name: preset?.name ?? '自定义 AI 接入配置',
      protocol: preset?.protocol ?? 'openai_chat',
      base_url: preset?.base_url ?? '',
      models_url: preset?.models_url ?? '',
      custom_headers: preset?.default_headers ?? {},
    })
    setHeaders(headerRows(preset?.default_headers ?? {}))
  }

  const edit = (profile: AIProvider) => {
    setEditing(profile)
    setModels([])
    setResult('')
    setForm({
      kind: profile.kind as AIProviderCreate['kind'],
      protocol: profile.protocol as AIProviderCreate['protocol'],
      name: profile.name,
      scope: profile.scope as 'school' | 'personal',
      base_url: profile.base_url,
      models_url: profile.models_url,
      model: profile.model,
      api_key: '',
      custom_headers: {},
      settings: profile.settings,
      is_default: profile.is_default,
      enabled: profile.enabled,
      notes: profile.notes,
    })
    setHeaders([])
  }

  const save = async () => {
    setBusy(true); setError(''); setResult('')
    try {
      const customHeaders = Object.fromEntries(
        headers
          .filter((item) => item.name.trim())
          .map((item) => [item.name.trim(), item.value]),
      )
      if (editing) {
        await api.patchAIProvider(editing.id, {
          expected_revision: editing.revision,
          protocol: form.protocol,
          name: form.name,
          base_url: form.base_url,
          models_url: form.models_url,
          model: form.model,
          ...(form.api_key ? { api_key: form.api_key } : {}),
          custom_headers: customHeaders,
          settings: form.settings,
          is_default: form.is_default,
          enabled: form.enabled,
          notes: form.notes,
        })
      } else {
        await api.createAIProvider({ ...form, custom_headers: customHeaders })
      }
      await load()
      setResult('配置已保存。')
      setEditing(null)
      setForm({ ...emptyForm })
      setHeaders([])
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '保存失败')
    } finally { setBusy(false) }
  }

  const discover = async (profile: AIProvider) => {
    setBusy(true); setError(''); setResult('')
    try {
      const rows = await api.discoverAIModels(profile.id)
      const refreshed = await api.aiProviders()
      setProviders(refreshed)
      edit(refreshed.find((item) => item.id === profile.id) ?? profile)
      setModels(rows)
      setResult(profile.models_url ? `发现 ${rows.length} 个模型。` : '未提供模型目录，请手填模型。')
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '模型发现失败')
    } finally { setBusy(false) }
  }

  const test = async (profile: AIProvider) => {
    setBusy(true); setError(''); setResult('')
    try {
      const response = await api.testAIProvider(profile.id)
      setResult(
        `${response.ok ? '连接正常' : '测试未通过'} · ${response.latency_ms}ms · ${response.model_catalog_status === 'not_provided' ? '未提供模型目录' : `${response.model_count} 个模型`}` +
        (response.model_catalog_status === 'not_provided' ? '' : response.selected_model_available ? ' · 当前模型可用' : ' · 当前模型未在目录中') +
        (response.structured_ok ? ' · 结构化调用通过' : ' · 结构化调用未通过'),
      )
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '连接测试失败')
    } finally { setBusy(false) }
  }

  const setting = (name: string, value: string | number | boolean) => {
    setForm((current) => ({ ...current, settings: { ...current.settings, [name]: value } }))
  }

  return <div className="page">
    <header className="page-header">
      <div>
        <h1>AI 接入配置</h1>
      </div>
      <button className="button button-secondary" onClick={() => choosePreset('deepseek')}>
        <Plus size={14} />新增配置
      </button>
    </header>

    {error && <div className="error-banner">{error}</div>}
    {result && <div className={styles.result}><CheckCircle2 size={13} /> {result}</div>}

    <div className={styles.layout}>
      <section className={page.panel}>
        <div className={page.panelHeader}>
          <div><h2>配置列表</h2></div>
          <ServerCog color="var(--accent)" />
        </div>
        {providers.length === 0 ? <div className="empty">
          <Bot /><strong>尚未配置 AI 接入</strong>
        </div> : <div className={styles.cards}>
          {providers.map((profile) => <article className={styles.card} key={profile.id}>
            <div className={styles.cardHeader}>
              <div className={styles.cardTitle}>
                <span className={styles.logo}><Bot size={18} /></span>
                <div><h3>{profile.name}</h3><p>{protocolLabel(profile.protocol)} · {profile.model || '未选择模型'}</p></div>
              </div>
              <span className={`status ${profile.enabled ? 'success' : 'warning'}`}>
                {profile.enabled ? '已启用' : '已停用'}
              </span>
            </div>
            <div className={styles.badges}>
              <span className={styles.badge}>{scopeLabel(profile)}</span>
              <span className={styles.badge}>{profile.api_key_hint || '未设置密钥'}</span>
              {profile.is_default && <span className={`${styles.badge} ${styles.default}`}>默认接入</span>}
            </div>
            <div className={styles.cardActions}>
              <button onClick={() => edit(profile)}><Pencil size={12} /> 编辑</button>
              <button onClick={() => void discover(profile)} disabled={busy || !profile.models_url}><RefreshCw size={12} /> 模型发现</button>
              <button onClick={() => void test(profile)} disabled={busy}><Gauge size={12} /> 连接测试</button>
            </div>
          </article>)}
        </div>}
      </section>

      <aside className={`${page.panel} ${styles.side}`}>
        <div className={page.panelHeader}>
          <div><span className="eyebrow">{editing ? '编辑配置' : '新建配置'}</span><h2>{editing?.name ?? selectedPreset?.name ?? 'AI 接入配置'}</h2></div>
          <Bot color="var(--purple)" />
        </div>
        <div className={page.form}>
          <label><span>供应商预设</span>
            <select value={form.kind} disabled={Boolean(editing)} onChange={(event) => choosePreset(event.target.value as AIProviderCreate['kind'])}>
              <option value="deepseek">DeepSeek</option>
              <option value="kimi">Kimi</option>
              <option value="openrouter">OpenRouter</option>
              <option value="openai">OpenAI</option>
              <option value="anthropic">Anthropic</option>
              <option value="gemini">Gemini</option>
              <option value="custom">自定义</option>
            </select>
          </label>
          <div className={page.formGrid}>
            <label><span>显示名称</span><input value={form.name} onChange={(event) => setForm({ ...form, name: event.target.value })} /></label>
            <label><span>使用范围</span>
              <select value={form.scope} disabled={Boolean(editing)} onChange={(event) => setForm({ ...form, scope: event.target.value as 'school' | 'personal' })}>
                <option value="personal">个人私有</option>
                {user?.role === 'system_admin' && <option value="school">学校共享</option>}
              </select>
            </label>
          </div>
          <label><span>API Key {editing?.api_key_hint && `（当前 ${editing.api_key_hint}）`}</span>
            <input type="password" value={form.api_key} placeholder={editing ? '留空表示不修改' : '输入供应商密钥'} onChange={(event) => setForm({ ...form, api_key: event.target.value })} autoComplete="new-password" />
          </label>
          <label><span>模型</span><input value={form.model} placeholder="选择或手填模型 ID" onChange={(event) => setForm({ ...form, model: event.target.value })} /></label>
          {!form.models_url && <p>未提供模型目录，请手填模型。</p>}
          {models.length > 0 && <div className={styles.modelList}>
            {models.map((model) => <button type="button" key={model.id} onClick={() => setForm({ ...form, model: model.id })}>
              <strong>{model.name}</strong><br />{model.id}
            </button>)}
          </div>}
          <details className={styles.advanced}>
            <summary>协议与高级设置</summary>
            <div className={page.form}>
              <label><span>接口协议</span><select value={form.protocol ?? 'openai_chat'} onChange={(event) => setForm({ ...form, protocol: event.target.value as AIProviderCreate['protocol'] })}>
                {protocols.map((protocol) => <option value={protocol.value} key={protocol.value}>{protocol.label}</option>)}
              </select></label>
              <label><span>Base URL</span><input value={form.base_url} onChange={(event) => setForm({ ...form, base_url: event.target.value })} /></label>
              <label><span>Models URL</span><input value={form.models_url} onChange={(event) => setForm({ ...form, models_url: event.target.value })} /></label>
              <div className={page.formGrid}>
                <label><span>超时（秒）</span><input type="number" min="10" max="300" value={Number(form.settings.timeout_seconds ?? 90)} onChange={(event) => setting('timeout_seconds', Number(event.target.value))} /></label>
                <label><span>重试次数</span><input type="number" min="0" max="3" value={Number(form.settings.retry_count ?? 2)} onChange={(event) => setting('retry_count', Number(event.target.value))} /></label>
                <label><span>温度</span><input type="number" min="0" max="1" step="0.1" value={Number(form.settings.temperature ?? 0)} onChange={(event) => setting('temperature', Number(event.target.value))} /></label>
                <label><span>最大输出 Token</span><input type="number" min="256" max="65536" value={Number(form.settings.max_output_tokens ?? 4096)} onChange={(event) => setting('max_output_tokens', Number(event.target.value))} /></label>
                {form.protocol === 'openai_chat' && <label><span>模型思考输出</span><select value={String(form.settings.enable_thinking ?? false)} onChange={(event) => setting('enable_thinking', event.target.value === 'true')}><option value="false">关闭</option><option value="true">开启</option></select></label>}
                <label><span>结构化输出</span><select value={String(form.settings.structured_output ?? 'auto')} onChange={(event) => setting('structured_output', event.target.value)}><option value="auto">自动</option><option value="required">强制</option><option value="off">关闭</option></select></label>
                <label><span>视觉能力</span><select value={String(form.settings.vision_support ?? 'auto')} onChange={(event) => setting('vision_support', event.target.value)}><option value="auto">自动发现</option><option value="on">明确支持</option><option value="off">不支持</option></select></label>
              </div>
              <label><span>HTTPS 代理（可选）</span><input value={String(form.settings.proxy_url ?? '')} onChange={(event) => setting('proxy_url', event.target.value)} /></label>
              <div className={styles.headersEditor}>
                <div className={styles.headersTitle}><span>受控自定义请求头</span><button type="button" onClick={() => setHeaders((current) => [...current, { id: crypto.randomUUID(), name: '', value: '' }])}>新增请求头</button></div>
                {headers.map((item) => <div className={styles.headerRow} key={item.id}>
                  <input aria-label="请求头名称" placeholder="名称，例如 X-Organization" value={item.name} onChange={(event) => setHeaders((current) => current.map((row) => row.id === item.id ? { ...row, name: event.target.value } : row))} />
                  <input aria-label="请求头值" placeholder="值" value={item.value} onChange={(event) => setHeaders((current) => current.map((row) => row.id === item.id ? { ...row, value: event.target.value } : row))} />
                  <button type="button" onClick={() => setHeaders((current) => current.filter((row) => row.id !== item.id))}>移除</button>
                </div>)}
                {!headers.length && <p>无额外请求头</p>}
              </div>
            </div>
          </details>
          <label><span>备注</span><textarea value={form.notes} onChange={(event) => setForm({ ...form, notes: event.target.value })} /></label>
          <label><span><input type="checkbox" checked={form.is_default} onChange={(event) => setForm({ ...form, is_default: event.target.checked })} /> 设为默认接入</span></label>
          <div className={page.actions}><button className="button button-primary" onClick={() => void save()} disabled={busy || !form.name || !form.base_url || !form.model}>
            {busy ? '正在处理…' : editing ? '保存修改' : '保存'}
          </button></div>
        </div>
      </aside>
    </div>
  </div>
}
