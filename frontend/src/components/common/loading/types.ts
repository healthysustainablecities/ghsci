/**
 * Shared TypeScript interfaces for loading components
 */

export interface LoadingSpinnerProps {
  /** Size of the spinner */
  size?: number | string;
  /** Loading message to display */
  message?: string;
  /** Whether to show a skeleton instead of spinner */
  variant?: 'spinner' | 'skeleton';
  /** Number of skeleton lines to show */
  skeletonLines?: number;
  /** Whether to center the loading indicator */
  centered?: boolean;
  /** Custom styling */
  sx?: object;
  /** Whether to show the loading indicator */
  visible?: boolean;
}

export interface LoadingOverlayProps {
  /** Whether the overlay is open */
  open: boolean;
  /** Loading message */
  message?: string;
  /** Progress value (0-100) */
  progress?: number;
  /** Cancel button callback */
  onCancel?: () => void;
  /** Cancel button label */
  cancelLabel?: string;
  /** Size of the spinner */
  size?: 'small' | 'medium' | 'large';
  /** Custom styling */
  sx?: object;
}
