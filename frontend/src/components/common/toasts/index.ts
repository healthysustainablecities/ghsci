// ===== Toast System Exports =====

// Main Components
export { default as ToastProvider } from './ToastProvider';
export { default as ToastActions } from './ToastActions';

// Types and Interfaces
export type {
  Toast,
  ToastOptions,
  ToastSeverity,
  ToastAction,
  ToastContextValue,
  ToastActionButtonConfig,
} from './ToastTypes';

// Constants
export {
  DEFAULT_TOAST_DURATION,
  DEFAULT_TOAST_POSITION,
  TOAST_SEVERITIES,
  COMMON_TOAST_ACTIONS,
  OPERATION_TOAST_ACTIONS,
  ADVANCED_TOAST_ACTIONS,
} from './ToastTypes';

// Utility Functions
export {
  generateToastId,
  validateToastOptions,
  calculateToastDuration,
  getToastPosition,
  validateToastAction,
  addToastToQueue,
  removeToastFromQueue,
  cleanupExpiredToasts,
  getToastAriaLabel,
  getToastRole,
  formatOperationMessage,
  formatOperationErrorMessage,
  formatProcessingMessage,
  formatNetworkErrorMessage,
  formatUnsavedChangesMessage,
} from './ToastUtils';
