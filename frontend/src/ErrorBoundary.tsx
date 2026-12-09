// 화면을 그리다 오류가 나면 흰 화면 대신 무엇이 깨졌는지 보여 준다.
// React는 렌더 중 오류가 나면 화면 전체를 지운다: 이 경계가 없으면 사용자는 빈 화면만 본다.
import { Component } from "react";
import type { ErrorInfo, ReactNode } from "react";

type State = { error: Error | null; where: string };

export class ErrorBoundary extends Component<{ children: ReactNode }, State> {
  state: State = { error: null, where: "" };

  static getDerivedStateFromError(error: Error): Partial<State> {
    return { error };
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error("[ErrorBoundary]", error, info.componentStack);
    this.setState({ where: info.componentStack ?? "" });
  }

  render() {
    if (!this.state.error) return this.props.children;
    return (
      <div style={{ padding: 24, fontFamily: "system-ui, sans-serif" }}>
        <h2>Something broke while drawing the page.</h2>
        <pre style={{ whiteSpace: "pre-wrap", color: "#cf222e" }}>{String(this.state.error.stack ?? this.state.error)}</pre>
        <details><summary>Where</summary><pre style={{ whiteSpace: "pre-wrap" }}>{this.state.where}</pre></details>
        <button type="button" onClick={() => window.location.reload()}>Reload</button>
      </div>
    );
  }
}