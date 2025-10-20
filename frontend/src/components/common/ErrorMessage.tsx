import { Alert, AlertTitle, Button, Stack } from '@mui/material';
import type { ReactNode } from 'react';

interface ErrorMessageProps {
  title?: string;
  message: string;
  severity?: 'error' | 'warning' | 'info';
  onRetry?: () => void;
  retryLabel?: string;
  actions?: ReactNode;
}

export default function ErrorMessage({
  title = 'Error',
  message,
  severity = 'error',
  onRetry,
  retryLabel = 'Retry',
  actions,
}: ErrorMessageProps) {
  return (
    <Alert severity={severity}>
      <AlertTitle>{title}</AlertTitle>
      {message}
      {(onRetry || actions) && (
        <Stack direction="row" spacing={1} sx={{ mt: 2 }}>
          {onRetry && (
            <Button size="small" variant="outlined" onClick={onRetry}>
              {retryLabel}
            </Button>
          )}
          {actions}
        </Stack>
      )}
    </Alert>
  );
}
