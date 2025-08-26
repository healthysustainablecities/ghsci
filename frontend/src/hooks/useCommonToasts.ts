import { useCallback } from 'react';
import { useToast } from './useToast';

/**
 * Custom hook providing common toast actions used across the application
 * Eliminates the need to repeat common toast patterns in every component
 */
export function useCommonToasts() {
  const { showSuccess, showError, showInfo, showWarning } = useToast();

  // Common success patterns
  const showOperationSuccess = useCallback((operation: string, details?: string) => {
    const message = details ? `${operation} completed successfully: ${details}` : `${operation} completed successfully!`;
    showSuccess(message);
  }, [showSuccess]);

  const showSaveSuccess = useCallback((itemName?: string) => {
    const message = itemName ? `${itemName} saved successfully!` : 'Changes saved successfully!';
    showSuccess(message);
  }, [showSuccess]);

  const showDeleteSuccess = useCallback((itemName?: string) => {
    const message = itemName ? `${itemName} deleted successfully!` : 'Item deleted successfully!';
    showSuccess(message);
  }, [showSuccess]);

  // Common error patterns
  const showOperationError = useCallback((operation: string, details?: string) => {
    const message = details ? `Failed to ${operation}: ${details}` : `Failed to ${operation}. Please try again.`;
    showError(message);
  }, [showError]);

  const showNetworkError = useCallback(() => {
    showError('Network error. Please check your connection and try again.');
  }, [showError]);

  const showValidationError = useCallback((field?: string) => {
    const message = field ? `Please check the ${field} field.` : 'Please check your input and try again.';
    showError(message);
  }, [showError]);

  // Common info patterns
  const showProcessing = useCallback((operation: string, count?: number) => {
    const message = count ? `Processing ${count} ${operation}...` : `Processing ${operation}...`;
    showInfo(message);
  }, [showInfo]);

  const showRedirecting = useCallback((destination: string) => {
    showInfo(`Redirecting to ${destination}...`);
  }, [showInfo]);

  // Common warning patterns
  const showUnsavedChanges = useCallback(() => {
    showWarning('You have unsaved changes. Please save before leaving.');
  }, [showWarning]);

  const showConfirmationRequired = useCallback((action: string) => {
    showWarning(`Please confirm before ${action}.`);
  }, [showWarning]);

  // Action toasts with common patterns
  const showSuccessWithAction = useCallback((
    message: string, 
    actionLabel: string, 
    actionOnClick: () => void
  ) => {
    showSuccess(message, {
      action: {
        label: actionLabel,
        onClick: actionOnClick
      }
    });
  }, [showSuccess]);

  // Return stable object without unnecessary memoization
  return {
    // Base toast methods
    showSuccess,
    showError,
    showInfo,
    showWarning,
    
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
