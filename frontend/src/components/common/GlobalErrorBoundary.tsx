/**
 * Global Error Boundary with user-friendly fallback UI and retry mechanisms
 * Handles unexpected errors across the entire application
 */
import {
    BugReport as BugReportIcon,
    Home as HomeIcon,
    Refresh as RefreshIcon,
} from '@mui/icons-material';
import {
    Alert,
    Box,
    Button,
    Card,
    CardContent,
    Chip,
    Divider,
    Stack,
    Typography,
} from '@mui/material';
import type { ReactNode } from 'react';
import React, { Component } from 'react';
import { useNavigate } from 'react-router-dom';
import { Logger } from '../../utils/logger';

interface Props {
  children: ReactNode;
  fallback?: ReactNode;
  onError?: (error: Error, errorInfo: React.ErrorInfo) => void;
  onNavigateHome?: () => void;
}

interface State {
  hasError: boolean;
  error: Error | null;
  errorInfo: React.ErrorInfo | null;
  errorId: string | null;
}

/**
 * Enhanced Error Boundary with professional error handling
 */
export class GlobalErrorBoundary extends Component<Props, State> {
  private retryCount = 0;
  private readonly maxRetries = 3;

  constructor(props: Props) {
    super(props);
    this.state = {
      hasError: false,
      error: null,
      errorInfo: null,
      errorId: null,
    };
  }

  static getDerivedStateFromError(error: Error): Partial<State> {
    // Generate unique error ID for tracking
    const errorId = `error_${Date.now()}_${Math.random().toString(36).substr(2, 9)}`;

    return {
      hasError: true,
      error,
      errorId,
    };
  }

  componentDidCatch(error: Error, errorInfo: React.ErrorInfo) {
    // Log error with context
    Logger.error('Global Error Boundary caught error', error, {
      component: 'GlobalErrorBoundary',
      errorInfo: {
        componentStack: errorInfo.componentStack,
        errorBoundary: true,
      },
      errorId: this.state.errorId,
      retryCount: this.retryCount,
      userAgent: navigator.userAgent,
      url: window.location.href,
    });

    this.setState({ errorInfo });

    // Call custom error handler if provided
    this.props.onError?.(error, errorInfo);
  }

  handleRetry = () => {
    this.retryCount++;

    Logger.userAction('retry', 'GlobalErrorBoundary', {
      errorId: this.state.errorId,
      retryCount: this.retryCount,
    });

    this.setState({
      hasError: false,
      error: null,
      errorInfo: null,
      errorId: null,
    });
  };

  handleReload = () => {
    Logger.userAction('reload', 'GlobalErrorBoundary', {
      errorId: this.state.errorId,
      retryCount: this.retryCount,
    });

    // Hard reload only when user explicitly requests full refresh
    window.location.reload();
  };

  handleGoHome = () => {
    Logger.userAction('go_home', 'GlobalErrorBoundary', {
      errorId: this.state.errorId,
    });

    this.setState(
      {
        hasError: false,
        error: null,
        errorInfo: null,
        errorId: null,
      },
      () => {
        // Use the callback if provided (from wrapper)
        if (this.props.onNavigateHome) {
          this.props.onNavigateHome();
        } else {
          // Fallback to location for non-wrapped usage
          window.location.href = '/';
        }
      }
    );
  };

  getErrorSeverity(): 'error' | 'warning' {
    const { error } = this.state;

    // Classify error severity based on error type/message
    if (
      error?.message.includes('ChunkLoadError') ||
      error?.message.includes('Loading chunk')
    ) {
      return 'warning'; // Network/loading errors are less severe
    }

    return 'error'; // Default to error for unknown issues
  }

  getErrorTitle(): string {
    const { error } = this.state;
    const severity = this.getErrorSeverity();

    if (severity === 'warning') {
      return 'Connection Issue';
    }

    if (error?.name === 'TypeError') {
      return 'Application Error';
    }

    return 'Unexpected Error';
  }

  getErrorMessage(): string {
    const { error } = this.state;
    const severity = this.getErrorSeverity();

    if (severity === 'warning') {
      return 'There was a problem loading part of the application. This usually happens due to network issues or when the application has been updated.';
    }

    if (error?.name === 'TypeError') {
      return 'The application encountered an unexpected error. This might be due to a temporary issue or a bug in the application.';
    }

    return 'Something went wrong while running the application. Our team has been notified and is working on a fix.';
  }

  render() {
    if (this.state.hasError) {
      // Use custom fallback if provided
      if (this.props.fallback) {
        return this.props.fallback;
      }

      const severity = this.getErrorSeverity();
      const canRetry = this.retryCount < this.maxRetries;
      const isNetworkError = severity === 'warning';

      return (
        <Box
          sx={{
            minHeight: '100vh',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            bgcolor: theme => theme.vars.palette.background.default,
            p: 3,
          }}
        >
          <Card
            sx={{
              maxWidth: 600,
              width: '100%',
              boxShadow: 3,
            }}
          >
            <CardContent sx={{ p: 4 }}>
              <Stack spacing={3} alignItems="center" textAlign="center">
                {/* Error Icon */}
                <BugReportIcon
                  sx={{
                    fontSize: 64,
                    color: severity === 'error' ? 'error.main' : 'warning.main',
                  }}
                />

                {/* Error Title */}
                <Typography variant="h4" component="h1" gutterBottom>
                  {this.getErrorTitle()}
                </Typography>

                {/* Error Message */}
                <Typography variant="body1" color="text.secondary">
                  {this.getErrorMessage()}
                </Typography>

                {/* Error Details Alert */}
                <Alert
                  severity={severity}
                  sx={{ width: '100%', textAlign: 'left' }}
                >
                  <Typography variant="body2">
                    <strong>Error ID:</strong> {this.state.errorId}
                  </Typography>
                  {import.meta.env.DEV && this.state.error && (
                    <Typography
                      variant="body2"
                      sx={{ mt: 1, fontFamily: 'monospace' }}
                    >
                      <strong>Details:</strong> {this.state.error.message}
                    </Typography>
                  )}
                </Alert>

                <Divider sx={{ width: '100%' }} />

                {/* Action Buttons */}
                <Stack
                  direction={{ xs: 'column', sm: 'row' }}
                  spacing={2}
                  sx={{ width: '100%' }}
                >
                  {/* Retry Button */}
                  {canRetry && (
                    <Button
                      variant="contained"
                      color="primary"
                      onClick={this.handleRetry}
                      startIcon={<RefreshIcon />}
                      fullWidth
                    >
                      Try Again
                      {this.retryCount > 0 && (
                        <Chip
                          label={`${this.retryCount}/${this.maxRetries}`}
                          size="small"
                          sx={{ ml: 1 }}
                        />
                      )}
                    </Button>
                  )}

                  {/* Reload Button */}
                  <Button
                    variant={isNetworkError ? 'contained' : 'outlined'}
                    color={isNetworkError ? 'warning' : 'secondary'}
                    onClick={this.handleReload}
                    startIcon={<RefreshIcon />}
                    fullWidth
                  >
                    Reload Page
                  </Button>

                  {/* Go Home Button */}
                  <Button
                    variant="outlined"
                    color="secondary"
                    onClick={this.handleGoHome}
                    startIcon={<HomeIcon />}
                    fullWidth
                  >
                    Go Home
                  </Button>
                </Stack>

                {/* Development Information */}
                {import.meta.env.DEV && this.state.errorInfo && (
                  <Alert
                    severity="info"
                    sx={{ width: '100%', textAlign: 'left' }}
                  >
                    <Typography variant="body2">
                      <strong>Development Info:</strong>
                    </Typography>
                    <Typography
                      variant="body2"
                      sx={{
                        fontFamily: 'monospace',
                        fontSize: '0.75rem',
                        mt: 1,
                        maxHeight: 200,
                        overflow: 'auto',
                        whiteSpace: 'pre-wrap',
                      }}
                    >
                      {this.state.errorInfo.componentStack}
                    </Typography>
                  </Alert>
                )}

                {/* Retry Limit Reached */}
                {!canRetry && this.retryCount >= this.maxRetries && (
                  <Alert severity="warning" sx={{ width: '100%' }}>
                    <Typography variant="body2">
                      Maximum retry attempts reached. Please reload the page or
                      contact support if the problem persists.
                    </Typography>
                  </Alert>
                )}
              </Stack>
            </CardContent>
          </Card>
        </Box>
      );
    }

    return this.props.children;
  }
}

/**
 * Functional wrapper component that provides React Router navigation
 * to the class-based GlobalErrorBoundary
 */
function GlobalErrorBoundaryWrapper({ children }: { children: ReactNode }) {
  const navigate = useNavigate();

  return (
    <GlobalErrorBoundary onNavigateHome={() => navigate('/')}>
      {children}
    </GlobalErrorBoundary>
  );
}

export default GlobalErrorBoundaryWrapper;
