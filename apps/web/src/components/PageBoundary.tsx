import { Component, type PropsWithChildren } from 'react'

// A tab left open across releases can request a page chunk from the old build.
// Keep that failure recoverable instead of leaving a blank application.
export default class PageBoundary extends Component<PropsWithChildren, { failed: boolean }> {
  state = { failed: false }

  static getDerivedStateFromError() {
    return { failed: true }
  }

  render() {
    if (this.state.failed) return (
      <main className="page">
        <div className="error-banner" role="alert">
          <strong>页面加载失败</strong>
          <span>页面文件可能已更新，或网络暂时不可用。请重新加载后继续。</span>
          <button type="button" className="button button-primary" onClick={() => window.location.reload()}>重新加载页面</button>
        </div>
      </main>
    )
    return this.props.children
  }
}
