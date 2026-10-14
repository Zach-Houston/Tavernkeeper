import { Component, type ReactNode } from "react";

interface Props {
  label: string;
  children: ReactNode;
}

/** Keeps a crash in one panel from blanking the whole app; shows the error in place instead. */
export class ErrorBoundary extends Component<Props, { error: Error | null }> {
  state = { error: null as Error | null };

  static getDerivedStateFromError(error: Error) {
    return { error };
  }

  componentDidCatch(error: Error) {
    console.error(`${this.props.label} crashed:`, error);
  }

  render() {
    if (!this.state.error) return this.props.children;
    return (
      <div className="error-banner panel-error">
        <strong>The {this.props.label} hit an error.</strong>
        <div className="small">{this.state.error.message}</div>
        <button className="link" onClick={() => this.setState({ error: null })}>Try again</button>
      </div>
    );
  }
}
