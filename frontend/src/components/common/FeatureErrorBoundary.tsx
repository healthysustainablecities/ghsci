import { Alert, AlertTitle, Box, Button, Typography } from '@mui/material';
import { Component, type ErrorInfo, type ReactNode } from 'react';
import { Logger } from '../../utils/logger';

interface FeatureErrorBoundaryProps {
  children: ReactNode;
  fallback?: ReactNode;
  feature: string;
  onError?: (error: Error, errorInfo: ErrorInfo) => void;
}

interface FeatureErrorBoundaryState {
  hasError: boolean;
  error?: Error;
  errorInfo?: ErrorInfo;
}

/**
 * Feature-level error boundary that catches errors within specific features
 * without breaking the entire application. Each feature can have its own
 * error boundary to provide graceful degradation.
 */
export class FeatureErrorBoundary extends Component<
  FeatureErrorBoundaryProps,
  FeatureErrorBoundaryState
> {
  constructor(props: FeatureErrorBoundaryProps) {
    super(props);
    this.state = { hasError: false };
  }

  static getDerivedStateFromError(error: Error): FeatureErrorBoundaryState {
    // Update state so the next render will show the fallback UI
    return { hasError: true, error };
  }

  componentDidCatch(error: Error, errorInfo: ErrorInfo) {
    // Log the error with feature context
    Logger.error(`Feature error boundary caught error in ${this.props.feature}`, error, {
      component: 'FeatureErrorBoundary',
      feature: this.props.feature,
      errorInfo: {
        componentStack: errorInfo.componentStack,
      },
    });

    this.setState({ error, errorInfo });

    // Call the optional onError callback
    this.props.onError?.(error, errorInfo);
  }

  private handleRetry = () => {
    this.setState({ hasError: false, error: undefined, errorInfo: undefined });
  };

  private handleReload = () => {
    window.location.reload();
  };

  render() {
    if (this.state.hasError) {
      // Custom fallback UI provided
      if (this.props.fallback) {
        return this.props.fallback;
      }

      // Default fallback UI
      return (
        <Box sx={{ p: 3 }}>
          <Alert severity="error" sx={{ mb: 2 }}>
            <AlertTitle>Something went wrong in {this.props.feature}</AlertTitle>
            <Typography variant="body2" sx={{ mt: 1 }}>
              The {this.props.feature.toLowerCase()} feature encountered an unexpected error.
              You can try to recover or reload the page.
            </Typography>
          </Alert>

          <Box sx={{ display: 'flex', gap: 2, mt: 2 }}>
            <Button
              variant="contained"
              color="primary"
              onClick={this.handleRetry}
              size="small"
            >
              Try Again
            </Button>
            <Button
              variant="outlined"
              color="primary"
              onClick={this.handleReload}
              size="small"
            >
              Reload Page
            </Button>
          </Box>

          {import.meta.env.DEV && this.state.error && (
            <Box sx={{ mt: 3, p: 2, bgcolor: 'grey.100', borderRadius: 1 }}>
              <Typography variant="caption" component="pre" sx={{ fontSize: '0.75rem' }}>
                {this.state.error.toString()}
                {this.state.errorInfo?.componentStack}
              </Typography>
            </Box>
          )}
        </Box>
      );
    }

    return this.props.children;
  }
}
