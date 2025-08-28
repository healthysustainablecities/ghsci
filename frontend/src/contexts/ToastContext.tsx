import { createContext } from 'react';
import type { ToastContextValue } from '../components/common/toasts';

export const ToastContext = createContext<ToastContextValue | undefined>(undefined);

// Re-export the type for backward compatibility
export type ToastContextType = ToastContextValue;
