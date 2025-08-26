import { createContext } from 'react';

export interface ToastContextType {
  showSuccess: (message: string, options?: { action?: { label: string; onClick: () => void } }) => void;
  showError: (message: string, options?: { action?: { label: string; onClick: () => void } }) => void;
  showWarning: (message: string, options?: { action?: { label: string; onClick: () => void } }) => void;
  showInfo: (message: string, options?: { action?: { label: string; onClick: () => void } }) => void;
}

export const ToastContext = createContext<ToastContextType | undefined>(undefined);
