import { Alert, Box, Button } from '@mui/material';
import { Component, ReactNode } from 'react';
import { Logger } from '../../utils/logger';

interface Props {
  children: ReactNode;
  onReset?: () => void;
}

interface State {
  hasError: boolean;
  error: Error | null;
}

export class MapErrorBoundary extends Component<Props, State> {
  constructor(props: Props) {
    super(props);
    this.state = { hasError: false, error: null };
  }

  static getDerivedStateFromError(error: Error): State {
    return { hasError: true, error };
  }

  componentDidCatch(error: Error, errorInfo: React.ErrorInfo) {
    Logger.error('Map Error Boundary triggered', error, {
      component: 'MapErrorBoundary',
      errorInfo: errorInfo.componentStack,
    });
  }

  handleReset = () => {
    this.setState({ hasError: false, error: null });
    this.props.onReset?.();
  };

  render() {
    if (this.state.hasError) {
      return (
        <Box sx={{ p: 2 }}>
          <Alert
            severity="error"
            action={
              <Button
                color="inherit"
                size="small"
                onClick={this.handleReset}
              >
                Retry
              </Button>
            }
          >
            Failed to load map tiles. Please try again or contact support.
          </Alert>
        </Box>
      );
    }

    return this.props.children;
  }
}
