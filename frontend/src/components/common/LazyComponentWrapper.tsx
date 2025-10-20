/**
 * LazyComponentWrapper - Error boundary wrapper for lazy-loaded components
 *
 * Provides error handling for Suspense components to prevent the entire page
 * from breaking when a lazy component fails to load or throws an error.
 */

import { Alert } from '@mui/material';
import React, { Component, Suspense, type ReactNode } from 'react';
import { LoadingSpinner } from './loading';

interface LazyComponentProps {
  children: ReactNode;
  fallback?: ReactNode;
  errorFallback?: ReactNode;
}

interface ErrorBoundaryState {
  hasError: boolean;
  error: Error | null;
}

class ErrorBoundary extends Component<
  { children: ReactNode; fallback?: ReactNode },
  ErrorBoundaryState
> {
  constructor(props: { children: ReactNode; fallback?: ReactNode }) {
    super(props);
    this.state = { hasError: false, error: null };
  }

  static getDerivedStateFromError(error: Error): ErrorBoundaryState {
    return { hasError: true, error };
  }

  componentDidCatch(error: Error, errorInfo: React.ErrorInfo) {
    console.error('LazyComponentWrapper caught error:', error, errorInfo);
  }

  render() {
    if (this.state.hasError) {
      return this.props.fallback || (
        <Alert severity="error" sx={{ m: 2 }}>
          Failed to load component. Please refresh the page to try again.
        </Alert>
      );
    }

    return this.props.children;
  }
}

/**
 * Wrapper component that combines Suspense with ErrorBoundary
 * for safe lazy loading of components
 */
export function LazyComponentWrapper({
  children,
  fallback = <LoadingSpinner size={28} />,
  errorFallback = (
    <Alert severity="error" sx={{ m: 2 }}>
      Failed to load component. Please refresh the page to try again.
    </Alert>
  ),
}: LazyComponentProps) {
  return (
    <ErrorBoundary fallback={errorFallback}>
      <Suspense fallback={fallback}>
        {children}
      </Suspense>
    </ErrorBoundary>
  );
}
