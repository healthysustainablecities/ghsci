import type { Toast, ToastOptions, ToastSeverity } from './ToastTypes';

// ===== Toast ID Generation =====
export function generateToastId(): string {
  return `toast_${Date.now()}_${Math.random().toString(36).substr(2, 9)}`;
}

// ===== Toast Validation =====
export function validateToastOptions(options?: ToastOptions): ToastOptions {
  if (!options) {
    return {};
  }

  const validated: ToastOptions = { ...options };

  // Validate autoHideDuration
  if (validated.autoHideDuration !== undefined && validated.autoHideDuration < 0) {
    validated.autoHideDuration = 5000; // Default fallback
  }

  // Validate position
  if (validated.position) {
    const { vertical, horizontal } = validated.position;
    if (!['top', 'bottom'].includes(vertical)) {
      validated.position.vertical = 'bottom';
    }
    if (!['left', 'center', 'right'].includes(horizontal)) {
      validated.position.horizontal = 'right';
    }
  }

  return validated;
}

// ===== Toast Message Formatting =====
export function formatOperationMessage(operation: string, target: string): string {
  return `${operation} ${target} successfully`;
}

export function formatOperationErrorMessage(operation: string, reason: string): string {
  return `Failed to ${operation}: ${reason}`;
}

export function formatProcessingMessage(target: string, duration: number): string {
  return `Processing ${target}... (${duration}s)`;
}

export function formatNetworkErrorMessage(): string {
  return 'Network connection failed. Please check your internet connection.';
}

export function formatUnsavedChangesMessage(): string {
  return 'You have unsaved changes. Do you want to save before leaving?';
}

// ===== Toast Duration Calculation =====
export function calculateToastDuration(
  severity: ToastSeverity,
  options?: ToastOptions
): number {
  // Custom duration takes precedence
  if (options?.autoHideDuration !== undefined) {
    return options.autoHideDuration;
  }

  // Persistent toasts don't auto-hide
  if (options?.persistent) {
    return 0;
  }
  // Global default: 2s for all severities
  return 2000;
}

// ===== Toast Position Calculation =====
export function getToastPosition(options?: ToastOptions) {
  return options?.position || { vertical: 'bottom', horizontal: 'right' };
}

// ===== Toast Action Validation =====
export function validateToastAction(action?: unknown): action is NonNullable<ToastOptions['action']> {
  if (!action || typeof action !== 'object' || action === null) {
    return false;
  }
  
  const actionObj = action as Record<string, unknown>;
  return (
    typeof actionObj.label === 'string' &&
    typeof actionObj.onClick === 'function'
  );
}

// ===== Toast Queue Management =====
export function addToastToQueue(
  queue: Toast[],
  toast: Toast,
  maxQueueSize: number = 5
): Toast[] {
  const newQueue = [...queue, toast];
  
  // Remove oldest toasts if queue exceeds max size
  if (newQueue.length > maxQueueSize) {
    return newQueue.slice(-maxQueueSize);
  }
  
  return newQueue;
}

export function removeToastFromQueue(
  queue: Toast[],
  toastId: string
): Toast[] {
  return queue.filter(toast => toast.id !== toastId);
}

// ===== Toast Cleanup =====
export function cleanupExpiredToasts(
  queue: Toast[],
  maxAge: number = 30000 // 30 seconds
): Toast[] {
  const now = Date.now();
  return queue.filter(toast => now - toast.timestamp < maxAge);
}

// ===== Toast Accessibility Helpers =====
export function getToastAriaLabel(severity: ToastSeverity, message: string): string {
  return `${severity} notification: ${message}`;
}

export function getToastRole(severity: ToastSeverity): string {
  switch (severity) {
    case 'error':
      return 'alert';
    case 'warning':
      return 'alert';
    case 'success':
    case 'info':
    default:
      return 'status';
  }
}
