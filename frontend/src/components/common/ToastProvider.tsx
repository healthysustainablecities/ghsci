/**
 * Simplified Toast Notification System
 * Fixed infinite loop issues with stable state management
 */
import { useState, useMemo, useRef, useCallback, useEffect } from 'react';
import type { ReactNode } from 'react';
import {
  Snackbar,
  Alert,
  Button,
} from '@mui/material';
import { ToastContext } from '../../contexts/ToastContext';

interface Toast {
  id: string;
  message: string;
  severity: 'success' | 'error' | 'warning' | 'info';
  action?: {
    label: string;
    onClick: () => void;
  };
}

interface ToastProviderProps {
  children: ReactNode;
}

export function ToastProvider({ children }: ToastProviderProps) {
  const [currentToast, setCurrentToast] = useState<Toast | null>(null);
  const timeoutRef = useRef<NodeJS.Timeout | undefined>(undefined);
  const setCurrentToastRef = useRef(setCurrentToast);

  // Keep the ref updated with the latest setter
  setCurrentToastRef.current = setCurrentToast;

  // Create stable toast function
  const showToast = useCallback((message: string, severity: Toast['severity'], options?: { action?: { label: string; onClick: () => void } }) => {
    // Clear existing timeout
    if (timeoutRef.current) {
      clearTimeout(timeoutRef.current);
    }

    const toast: Toast = {
      id: `toast_${Date.now()}_${Math.random().toString(36).substr(2, 9)}`,
      message,
      severity,
      action: options?.action,
    };
    
    setCurrentToastRef.current(toast);
    
    // Set new timeout
    timeoutRef.current = setTimeout(() => {
      setCurrentToastRef.current(null);
    }, 6000);
  }, []);

  // Memoize context value with stable functions
  const contextValue = useMemo(() => ({
    showSuccess: (message: string, options?: { action?: { label: string; onClick: () => void } }) => 
      showToast(message, 'success', options),
    showError: (message: string, options?: { action?: { label: string; onClick: () => void } }) => 
      showToast(message, 'error', options),
    showWarning: (message: string, options?: { action?: { label: string; onClick: () => void } }) => 
      showToast(message, 'warning', options),
    showInfo: (message: string, options?: { action?: { label: string; onClick: () => void } }) => 
      showToast(message, 'info', options),
  }), [showToast]);

  // Cleanup timeouts on unmount
  useEffect(() => {
    return () => {
      if (timeoutRef.current) {
        clearTimeout(timeoutRef.current);
      }
    };
  }, []);

  return (
    <ToastContext.Provider value={contextValue}>
      {children}
      
      {/* Simple Toast Display */}
      {currentToast && (
        <Snackbar
          open={true}
          anchorOrigin={{ vertical: 'bottom', horizontal: 'right' }}
          autoHideDuration={6000}
          onClose={() => setCurrentToast(null)}
        >
          <Alert
            severity={currentToast.severity}
            onClose={() => setCurrentToast(null)}
            action={
              currentToast.action && (
                <Button
                  color="inherit"
                  size="small"
                  onClick={() => {
                    currentToast.action?.onClick();
                    setCurrentToast(null);
                  }}
                >
                  {currentToast.action.label}
                </Button>
              )
            }
          >
            {currentToast.message}
          </Alert>
        </Snackbar>
      )}
    </ToastContext.Provider>
  );
}

export default ToastProvider;
