/**
 * API Response Types
 *
 * Defines proper interfaces for API responses to replace unsafe type assertions
 */

export interface RunIndicatorResponse {
  jobId?: string;
  status?: string;
  message?: string;
  [key: string]: unknown;
}

export interface CancelJobResponse {
  success: boolean;
  message?: string;
  [key: string]: unknown;
}

/**
 * Type guard functions for API responses
 */
export function isRunIndicatorResponse(value: unknown): value is RunIndicatorResponse {
  return (
    typeof value === 'object' &&
    value !== null &&
    ('jobId' in value || 'status' in value || 'message' in value)
  );
}

export function isCancelJobResponse(value: unknown): value is CancelJobResponse {
  return (
    typeof value === 'object' &&
    value !== null &&
    'success' in value &&
    typeof (value as Record<string, unknown>).success === 'boolean'
  );
}

/**
 * Generic API response wrapper
 */
export interface ApiResponse<T = unknown> {
  data?: T;
  success: boolean;
  message?: string;
  error?: string;
}

/**
 * Type guard for generic API response
 */
export function isApiResponse<T = unknown>(value: unknown): value is ApiResponse<T> {
  return (
    typeof value === 'object' &&
    value !== null &&
    'success' in value &&
    typeof (value as Record<string, unknown>).success === 'boolean'
  );
}
