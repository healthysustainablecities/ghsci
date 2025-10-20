import { useCallback } from 'react';
import type { ToastOptions } from '../components/common/toasts';
import { messageFactory } from '../utils/messageFactory';
import { useToast } from './useToast';

/**
 * Custom hook providing common toast actions used across the application
 * Eliminates the need to repeat common toast patterns in every component
 */
export function useCommonToasts() {
  const { showSuccess, showError, showInfo, showWarning, showToast, clearToasts } = useToast();

  // Helper function to convert MessageFactory messages to toast calls
  const showMessage = useCallback((message: any, severity: 'success' | 'error' | 'warning' | 'info', options?: ToastOptions) => {
    const toastOptions = {
      ...options,
      description: message.description,
      action: message.action,
    };

    switch (severity) {
      case 'success':
        showSuccess(message.title, toastOptions);
        break;
      case 'error':
        showError(message.title, toastOptions);
        break;
      case 'warning':
        showWarning(message.title, toastOptions);
        break;
      case 'info':
        showInfo(message.title, toastOptions);
        break;
    }
  }, [showSuccess, showError, showWarning, showInfo]);

  // Common success patterns using MessageFactory
  const showOperationSuccess = useCallback((operation: string, target: string, options?: ToastOptions & MessageOptions) => {
    const message = MessageFactory.success.operation({ operation, target, ...options });
    showMessage(message, 'success', options);
  }, [showMessage]);

  const showSaveSuccess = useCallback((itemName?: string, options?: ToastOptions & MessageOptions) => {
    const message = MessageFactory.success.save({ itemName, ...options });
    showMessage(message, 'success', options);
  }, [showMessage]);

  const showDeleteSuccess = useCallback((itemName?: string, options?: ToastOptions & MessageOptions) => {
    const message = MessageFactory.success.delete({ itemName, ...options });
    showMessage(message, 'success', options);
  }, [showMessage]);

  // Common error patterns using MessageFactory
  const showOperationError = useCallback((operation: string, reason: string, options?: ToastOptions & MessageOptions) => {
    const message = MessageFactory.error.operation({ operation, target: reason, ...options });
    showMessage(message, 'error', options);
  }, [showMessage]);

  const showNetworkError = useCallback((options?: ToastOptions & MessageOptions) => {
    const message = MessageFactory.error.network({ ...options });
    showMessage(message, 'error', options);
  }, [showMessage]);

  const showValidationError = useCallback((field?: string, options?: ToastOptions & MessageOptions) => {
    const message = MessageFactory.error.validation({ details: field, ...options });
    showMessage(message, 'error', options);
  }, [showMessage]);

  // Common info patterns using MessageFactory
  const showProcessing = useCallback((target: string, duration: number, options?: ToastOptions & MessageOptions) => {
    const message = MessageFactory.info.processing({
      operation: `Processing ${target}... (${duration}s)`,
      ...options,
    });
    showMessage(message, 'info', options);
  }, [showMessage]);

  const showRedirecting = useCallback((destination: string, options?: ToastOptions & MessageOptions) => {
    const message = MessageFactory.info.loading({
      operation: `Redirecting to ${destination}...`,
      ...options,
    });
    showMessage(message, 'info', options);
  }, [showMessage]);

  // Common warning patterns using MessageFactory
  const showUnsavedChanges = useCallback((options?: ToastOptions & MessageOptions) => {
    const message = MessageFactory.warning.unsavedChanges({ ...options });
    showMessage(message, 'warning', options);
  }, [showMessage]);

  const showConfirmationRequired = useCallback((action: string, options?: ToastOptions & MessageOptions) => {
    const message = MessageFactory.warning.dataLoss({
      details: `Please confirm before ${action}.`,
      ...options,
    });
    showMessage(message, 'warning', options);
  }, [showMessage]);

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
