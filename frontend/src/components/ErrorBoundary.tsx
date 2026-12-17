import { Component, type ErrorInfo, type ReactNode } from 'react';
import { reportFrontendError } from '../services/sentry';

interface Props {
  children: ReactNode;
}

interface State {
  hasError: boolean;
  errorMessage: string;
}

export class ErrorBoundary extends Component<Props, State> {
  state: State = { hasError: false, errorMessage: '' };

  static getDerivedStateFromError(error: Error): State {
    return {
      hasError: true,
      errorMessage: error?.message || 'An unexpected interface error occurred.',
    };
  }

  componentDidCatch(error: Error, info: ErrorInfo): void {
    reportFrontendError(error, {
      mechanism: 'react.ErrorBoundary',
      route: typeof window !== 'undefined' ? window.location.pathname : '/',
      componentStackPresent: Boolean(info?.componentStack),
    });
  }

  render(): ReactNode {
    if (this.state.hasError) {
      return (
        <div className="flex min-h-screen items-center justify-center bg-canvas p-6 text-ink">
          <div className="max-w-md rounded-lg border border-border bg-surface p-6 shadow-sm">
            <h1 className="text-base font-semibold text-ink">Something went wrong</h1>
            <p className="mt-2 text-xs text-ink-muted">
              CodeDNA encountered an unexpected rendering error. Your code was not transmitted to error monitoring.
            </p>
            <p className="mt-2 rounded bg-canvas px-2.5 py-1.5 font-mono text-[11px] text-fail">
              {this.state.errorMessage}
            </p>
            <button
              type="button"
              onClick={() => window.location.reload()}
              className="mt-4 rounded-md bg-engine px-3.5 py-1.5 text-xs font-medium text-white hover:opacity-90"
            >
              Reload Workspace
            </button>
          </div>
        </div>
      );
    }
    return this.props.children;
  }
}
