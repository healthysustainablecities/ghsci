
import { Box, Button, Stack } from '@mui/material';
import { useCommonToasts } from '../../hooks/useCommonToasts';

/**
 * Predefined toast action buttons for common scenarios
 * Useful for testing or providing consistent action patterns
 */
export function ToastActions() {
  const toasts = useCommonToasts();

  return (
    <Box sx={{ p: 2, border: '1px solid', borderColor: 'divider', borderRadius: 1 }}>
      <Stack spacing={2}>
        <Stack direction="row" spacing={1} flexWrap="wrap">
          <Button 
            variant="outlined" 
            size="small" 
            onClick={() => toasts.showSuccess('This is a success message!')}
          >
            Success
          </Button>
          <Button 
            variant="outlined" 
            size="small" 
            onClick={() => toasts.showError('This is an error message!')}
          >
            Error
          </Button>
          <Button 
            variant="outlined" 
            size="small" 
            onClick={() => toasts.showInfo('This is an info message!')}
          >
            Info
          </Button>
          <Button 
            variant="outlined" 
            size="small" 
            onClick={() => toasts.showWarning('This is a warning message!')}
          >
            Warning
          </Button>
        </Stack>

        <Stack direction="row" spacing={1} flexWrap="wrap">
          <Button 
            variant="outlined" 
            size="small" 
            onClick={() => toasts.showOperationSuccess('save', 'user profile')}
          >
            Save Success
          </Button>
          <Button 
            variant="outlined" 
            size="small" 
            onClick={() => toasts.showOperationError('upload', 'file too large')}
          >
            Operation Error
          </Button>
          <Button 
            variant="outlined" 
            size="small" 
            onClick={() => toasts.showProcessing('data', 5)}
          >
            Processing
          </Button>
        </Stack>

        <Stack direction="row" spacing={1} flexWrap="wrap">
          <Button 
            variant="outlined" 
            size="small" 
            onClick={() => toasts.showSuccessWithAction(
              'File uploaded successfully!', 
              'View File', 
              () => toasts.showInfo('Navigate to file view')
            )}
          >
            Success with Action
          </Button>
          <Button 
            variant="outlined" 
            size="small" 
            onClick={() => toasts.showNetworkError()}
          >
            Network Error
          </Button>
          <Button 
            variant="outlined" 
            size="small" 
            onClick={() => toasts.showUnsavedChanges()}
          >
            Unsaved Changes
          </Button>
        </Stack>
      </Stack>
    </Box>
  );
}
