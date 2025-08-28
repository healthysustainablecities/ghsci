import { useCallback } from 'react';
import { useToast } from './useToast';
import type { ToastOptions } from '../components/common/toasts';

/**
 * Custom hook providing common toast actions used across the application
 * Eliminates the need to repeat common toast patterns in every component
 */
export function useCommonToasts() {
  const { showSuccess, showError, showInfo, showWarning, showToast, clearToasts } = useToast();

  // Common success patterns
  const showOperationSuccess = useCallback((operation: string, target: string, options?: ToastOptions) => {
    const message = `${operation} ${target} successfully`;
    showSuccess(message, options);
  }, [showSuccess]);

  const showSaveSuccess = useCallback((itemName?: string, options?: ToastOptions) => {
    const message = itemName ? `${itemName} saved successfully!` : 'Changes saved successfully!';
    showSuccess(message, options);
  }, [showSuccess]);

  const showDeleteSuccess = useCallback((itemName?: string, options?: ToastOptions) => {
    const message = itemName ? `${itemName} deleted successfully!` : 'Item deleted successfully!';
    showSuccess(message, options);
  }, [showSuccess]);

  // Common error patterns
  const showOperationError = useCallback((operation: string, reason: string, options?: ToastOptions) => {
    const message = `Failed to ${operation}: ${reason}`;
    showError(message, options);
  }, [showError]);

  const showNetworkError = useCallback((options?: ToastOptions) => {
    showError('Network connection failed. Please check your internet connection.', options);
  }, [showError]);

  const showValidationError = useCallback((field?: string, options?: ToastOptions) => {
    const message = field ? `Please check the ${field} field.` : 'Please check your input and try again.';
    showError(message, options);
  }, [showError]);

  // Common info patterns
  const showProcessing = useCallback((target: string, duration: number, options?: ToastOptions) => {
    const message = `Processing ${target}... (${duration}s)`;
    showInfo(message, options);
  }, [showInfo]);

  const showRedirecting = useCallback((destination: string, options?: ToastOptions) => {
    showInfo(`Redirecting to ${destination}...`, options);
  }, [showInfo]);

  // Common warning patterns
  const showUnsavedChanges = useCallback((options?: ToastOptions) => {
    showWarning('You have unsaved changes. Do you want to save before leaving?', options);
  }, [showWarning]);

  const showConfirmationRequired = useCallback((action: string, options?: ToastOptions) => {
    showWarning(`Please confirm before ${action}.`, options);
  }, [showWarning]);

  // Action toasts with common patterns
  const showSuccessWithAction = useCallback((
    message: string, 
    actionLabel: string, 
    actionCallback: () => void,
    options?: ToastOptions
  ) => {
    showSuccess(message, {
      ...options,
      action: {
        label: actionLabel,
        onClick: actionCallback,
      },
    });
  }, [showSuccess]);

  // Return stable object without unnecessary memoization
  return {
    // Base toast methods
    showToast,
    showSuccess,
    showError,
    showInfo,
    showWarning,
    clearToasts,
    
    // Common success patterns
    showOperationSuccess,
    showSaveSuccess,
    showDeleteSuccess,
    
    // Common error patterns
    showOperationError,
    showNetworkError,
    showValidationError,
    
    // Common info patterns
    showProcessing,
    showRedirecting,
    
    // Common warning patterns
    showUnsavedChanges,
    showConfirmationRequired,
    
    // Action toasts
    showSuccessWithAction,
  };
}
