import type { AlertColor } from '@mui/material';

// ===== Toast Severity Types =====
export type ToastSeverity = AlertColor;

// ===== Toast Action Interface =====
export interface ToastAction {
  label: string;
  onClick: () => void;
  color?: 'inherit' | 'primary' | 'secondary' | 'error' | 'info' | 'success' | 'warning';
}

// ===== Toast Options Interface =====
export interface ToastOptions {
  action?: ToastAction;
  autoHideDuration?: number;
  persistent?: boolean;
  position?: {
    vertical: 'top' | 'bottom';
    horizontal: 'left' | 'center' | 'right';
  };
}

// ===== Toast Interface =====
export interface Toast {
  id: string;
  message: string;
  severity: ToastSeverity;
  options?: ToastOptions;
  timestamp: number;
}

// ===== Toast Context Interface =====
export interface ToastContextValue {
  showToast: (message: string, severity: ToastSeverity, options?: ToastOptions) => void;
  showSuccess: (message: string, options?: ToastOptions) => void;
  showError: (message: string, options?: ToastOptions) => void;
  showWarning: (message: string, options?: ToastOptions) => void;
  showInfo: (message: string, options?: ToastOptions) => void;
  showOperationSuccess: (operation: string, target: string, options?: ToastOptions) => void;
  showOperationError: (operation: string, reason: string, options?: ToastOptions) => void;
  showProcessing: (target: string, duration: number, options?: ToastOptions) => void;
  showSuccessWithAction: (message: string, actionLabel: string, actionCallback: () => void, options?: ToastOptions) => void;
  showNetworkError: (options?: ToastOptions) => void;
  showUnsavedChanges: (options?: ToastOptions) => void;
  clearToasts: () => void;
}

// ===== Default Constants =====
export const DEFAULT_TOAST_DURATION = 2000;
export const DEFAULT_TOAST_POSITION = {
  vertical: 'bottom' as const,
  horizontal: 'right' as const,
};

export const TOAST_SEVERITIES: ToastSeverity[] = ['success', 'error', 'warning', 'info'];

// ===== Toast Action Button Configurations =====
export interface ToastActionButtonConfig {
  label: string;
  severity: ToastSeverity;
  message: string;
  options?: ToastOptions;
}

export const COMMON_TOAST_ACTIONS: ToastActionButtonConfig[] = [
  {
    label: 'Success',
    severity: 'success',
    message: 'This is a success message!',
  },
  {
    label: 'Error',
    severity: 'error',
    message: 'This is an error message!',
  },
  {
    label: 'Info',
    severity: 'info',
    message: 'This is an info message!',
  },
  {
    label: 'Warning',
    severity: 'warning',
    message: 'This is a warning message!',
  },
];

export const OPERATION_TOAST_ACTIONS: ToastActionButtonConfig[] = [
  {
    label: 'Save Success',
    severity: 'success',
    message: 'Operation completed successfully',
    options: {
      action: {
        label: 'View',
        onClick: () => console.log('View action clicked'),
      },
    },
  },
  {
    label: 'Operation Error',
    severity: 'error',
    message: 'Operation failed',
    options: {
      action: {
        label: 'Retry',
        onClick: () => console.log('Retry action clicked'),
      },
    },
  },
  {
    label: 'Processing',
    severity: 'info',
    message: 'Processing in progress...',
    options: {
      persistent: true,
      autoHideDuration: 0,
    },
  },
];

export const ADVANCED_TOAST_ACTIONS: ToastActionButtonConfig[] = [
  {
    label: 'Success with Action',
    severity: 'success',
    message: 'File uploaded successfully!',
    options: {
      action: {
        label: 'View File',
        onClick: () => console.log('Navigate to file view'),
      },
    },
  },
  {
    label: 'Network Error',
    severity: 'error',
    message: 'Network connection failed. Please check your internet connection.',
    options: {
      action: {
        label: 'Retry',
        onClick: () => console.log('Retry network operation'),
      },
    },
  },
  {
    label: 'Unsaved Changes',
    severity: 'warning',
    message: 'You have unsaved changes. Do you want to save before leaving?',
    options: {
      persistent: true,
      action: {
        label: 'Save',
        onClick: () => console.log('Save changes'),
      },
    },
  },
];
