/**
 * Unified Loading Components
 *
 * Barrel export file for all loading components
 * Replaces multiple conflicting loading component files
 */

// Main components - only export what's actually used in the application
export { LoadingOverlay } from './LoadingOverlay';
export { LoadingSpinner } from './LoadingSpinner';

// Types - only export what's actually used
export type {
    LoadingOverlayProps, LoadingSpinnerProps,
} from './types';
