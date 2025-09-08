/**
 * Enhanced Toast Notification System
 * Features: Toast queuing, better state management, MUI theme integration
 */
import { Alert, Box, Button, Snackbar, useTheme } from '@mui/material';
import type { ReactNode } from 'react';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { ToastContext } from '../../../contexts/ToastContext';
import type {
  Toast,
  ToastContextValue,
  ToastOptions,
  ToastSeverity,
} from './ToastTypes';
import {
  cleanupExpiredToasts,
  formatNetworkErrorMessage,
  formatOperationErrorMessage,
  formatOperationMessage,
  formatProcessingMessage,
  formatUnsavedChangesMessage,
  generateToastId,
  getToastAriaLabel,
  getToastPosition,
  getToastRole,
  validateToastAction,
  validateToastOptions,
} from './ToastUtils';

interface ToastProviderProps {
  children: ReactNode;
  maxToastAge?: number;
}

export function ToastProvider({
  children,
  maxToastAge = 30000,
}: ToastProviderProps) {
  const theme = useTheme();
  const [toastQueue, setToastQueue] = useState<Toast[]>([]);
  const [currentToast, setCurrentToast] = useState<Toast | null>(null);
  const timeoutRef = useRef<NodeJS.Timeout | undefined>(undefined);
  const cleanupIntervalRef = useRef<NodeJS.Timeout | undefined>(undefined);

  // ===== Toast Management Functions =====
  const showToast = useCallback(
    (message: string, severity: ToastSeverity, options?: ToastOptions) => {
      const validatedOptions = validateToastOptions(options);

      const toast: Toast = {
        id: generateToastId(),
        message,
        severity,
        options: validatedOptions,
        timestamp: Date.now(),
      };

      // Show immediately and auto-hide after 2s; drop any queued items for snappy UX
      if (timeoutRef.current) clearTimeout(timeoutRef.current);
      setToastQueue([]);
      setCurrentToast(toast);
      timeoutRef.current = setTimeout(() => {
        setCurrentToast(null);
      }, 2000);
    },
    []
  );

  const showNextToast = useCallback(() => {
    // Simple: just clear; next toast will set itself
    setCurrentToast(null);
  }, []);

  const clearToasts = useCallback(() => {
    setToastQueue([]);
    setCurrentToast(null);
    if (timeoutRef.current) {
      clearTimeout(timeoutRef.current);
    }
  }, []);

  // ===== Toast Context Methods =====
  const contextValue: ToastContextValue = useMemo(
    () => ({
      showToast,
      showSuccess: (message: string, options?: ToastOptions) =>
        showToast(message, 'success', options),
      showError: (message: string, options?: ToastOptions) =>
        showToast(message, 'error', options),
      showWarning: (message: string, options?: ToastOptions) =>
        showToast(message, 'warning', options),
      showInfo: (message: string, options?: ToastOptions) =>
        showToast(message, 'info', options),
      showOperationSuccess: (
        operation: string,
        target: string,
        options?: ToastOptions
      ) =>
        showToast(
          formatOperationMessage(operation, target),
          'success',
          options
        ),
      showOperationError: (
        operation: string,
        reason: string,
        options?: ToastOptions
      ) =>
        showToast(
          formatOperationErrorMessage(operation, reason),
          'error',
          options
        ),
      showProcessing: (
        target: string,
        duration: number,
        options?: ToastOptions
      ) =>
        showToast(formatProcessingMessage(target, duration), 'info', options),
      showSuccessWithAction: (
        message: string,
        actionLabel: string,
        actionCallback: () => void,
        options?: ToastOptions
      ) =>
        showToast(message, 'success', {
          ...options,
          action: {
            label: actionLabel,
            onClick: actionCallback,
          },
        }),
      showNetworkError: (options?: ToastOptions) =>
        showToast(formatNetworkErrorMessage(), 'error', options),
      showUnsavedChanges: (options?: ToastOptions) =>
        showToast(formatUnsavedChangesMessage(), 'warning', options),
      clearToasts,
    }),
    [showToast, clearToasts]
  );

  // ===== Toast Close Handler =====
  const handleToastClose = useCallback(() => {
    if (timeoutRef.current) {
      clearTimeout(timeoutRef.current);
    }
    showNextToast();
  }, [showNextToast]);

  // ===== Toast Action Handler =====
  const handleToastAction = useCallback(
    (action: NonNullable<ToastOptions['action']>) => {
      action.onClick();
      handleToastClose();
    },
    [handleToastClose]
  );

  // ===== Effects =====
  // Cleanup expired toasts periodically
  useEffect(() => {
    cleanupIntervalRef.current = setInterval(() => {
      setToastQueue(prevQueue => cleanupExpiredToasts(prevQueue, maxToastAge));
    }, 10000); // Check every 10 seconds

    return () => {
      if (cleanupIntervalRef.current) {
        clearInterval(cleanupIntervalRef.current);
      }
    };
  }, [maxToastAge]);

  // Show next toast when current one is removed
  useEffect(() => {
    if (!currentToast && toastQueue.length > 0) {
      showNextToast();
    }
  }, [currentToast, toastQueue.length, showNextToast]);

  // Cleanup on unmount
  useEffect(() => {
    return () => {
      if (timeoutRef.current) {
        clearTimeout(timeoutRef.current);
      }
      if (cleanupIntervalRef.current) {
        clearInterval(cleanupIntervalRef.current);
      }
    };
  }, []);

  // ===== Render =====
  return (
    <ToastContext.Provider value={contextValue}>
      {children}

      {/* Toast Display */}
      {currentToast && (
        <Snackbar
          open={true}
          anchorOrigin={getToastPosition(currentToast.options)}
          autoHideDuration={currentToast.options?.persistent ? undefined : 2000}
          onClose={handleToastClose}
          sx={{
            zIndex: theme.zIndex.snackbar,
          }}
          slotProps={{
            clickAwayListener: {
              onClickAway: event => {
                // Prevent click away for persistent toasts
                if (currentToast.options?.persistent) {
                  event.preventDefault();
                }
              },
            },
          }}
        >
          <Alert
            severity={currentToast.severity}
            onClose={handleToastClose}
            action={
              currentToast.options?.action &&
              validateToastAction(currentToast.options.action) ? (
                <Button
                  color="inherit"
                  size="small"
                  onClick={() =>
                    handleToastAction(currentToast.options!.action!)
                  }
                  sx={{
                    minWidth: 'auto',
                    px: theme.spacing(1),
                    py: theme.spacing(0.5),
                  }}
                  aria-label={`${currentToast.options.action.label} action`}
                >
                  {currentToast.options.action.label}
                </Button>
              ) : undefined
            }
            sx={{
              minWidth: theme.spacing(30),
              '& .MuiAlert-message': {
                wordBreak: 'break-word',
              },
            }}
            role={getToastRole(currentToast.severity)}
            aria-label={getToastAriaLabel(
              currentToast.severity,
              currentToast.message
            )}
            variant="filled"
          >
            {currentToast.message}
          </Alert>
        </Snackbar>
      )}

      {/* Toast Queue Indicator (optional) */}
      {toastQueue.length > 0 && (
        <Box
          sx={{
            position: 'fixed',
            bottom: theme.spacing(2),
            left: theme.spacing(2),
            zIndex: theme.zIndex.snackbar - 1,
            backgroundColor: theme.vars.palette.background.paper,
            border: `1px solid ${theme.palette.divider}`,
            borderRadius: theme.shape.borderRadius,
            px: theme.spacing(1),
            py: theme.spacing(0.5),
            fontSize: theme.typography.caption.fontSize,
            color: theme.palette.text.secondary,
            boxShadow: theme.shadows[1],
          }}
          role="status"
          aria-live="polite"
          aria-label={`${toastQueue.length} more notification${toastQueue.length !== 1 ? 's' : ''} pending`}
        >
          {toastQueue.length} more notification
          {toastQueue.length !== 1 ? 's' : ''}
        </Box>
      )}
    </ToastContext.Provider>
  );
}

export default ToastProvider;
