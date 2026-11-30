export default function QueryError({
  error,
  onRetry,
  title = '数据加载失败',
}: {
  error: unknown
  onRetry?: () => void
  title?: string
}) {
  const detail = error instanceof Error ? error.message : '暂时无法读取数据，请稍后重试。'
  return (
    <div className="error-banner" role="alert">
      <strong>{title}</strong>
      <span>{detail}</span>
      {onRetry && <button type="button" className="button button-secondary" onClick={onRetry}>重新加载</button>}
    </div>
  )
}
