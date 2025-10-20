/**
 * Error formatting utilities for consistent error handling across the application
 */

import { messageFactory } from './messageFactory';

export interface ErrorContext {
  action?: string;
  resource?: string;
  field?: string;
  component?: string;
  userId?: string;
  sessionId?: string;
  [key: string]: unknown;
}

/**
 * Formats an error into a user-friendly message
 */
export function formatErrorMessage(error: unknown, action: string, context?: ErrorContext): string {
  if (error instanceof Error) {
    const message = error.message.toLowerCase();

    // Network-related errors
    if (message.includes('network') || message.includes('fetch') || message.includes('connection')) {
      return messageFactory.error.network();
    }

    // Authentication errors
    if (message.includes('unauthorized') || message.includes('401')) {
      return messageFactory.error.unauthorized();
    }

    // Authorization errors
    if (message.includes('forbidden') || message.includes('403')) {
      return messageFactory.error.forbidden();
    }

    // Not found errors
    if (message.includes('not found') || message.includes('404')) {
      return messageFactory.error.notFound(context?.resource || 'Resource');
    }

    // Timeout errors
    if (message.includes('timeout')) {
      return messageFactory.error.timeout();
    }

    // Validation errors
    if (message.includes('validation') || message.includes('invalid')) {
      return messageFactory.error.validation(context?.field);
    }

    // Offline errors
    if (message.includes('offline')) {
      return messageFactory.error.offline();
    }

    // Server errors
    if (message.includes('500') || message.includes('internal server error')) {
      return messageFactory.error.serverError();
    }

    // Return the original error message if it's user-friendly
    if (message.length < 100 && !message.includes('stack') && !message.includes('at ')) {
      return `Failed to ${action}: ${error.message}`;
    }
  }

  if (typeof error === 'string') {
    return `Failed to ${action}: ${error}`;
  }

  return `Failed to ${action}. Please try again.`;
}

/**
 * Gets a user-friendly error message for common scenarios
 */
export function getErrorMessage(error: unknown, context?: ErrorContext): string {
  if (error instanceof Error) {
    return formatErrorMessage(error, context?.action || 'perform action', context);
  }

  if (typeof error === 'string') {
    return error;
  }

  return messageFactory.error.unknown();
}

/**
 * Checks if an error is retryable (network issues, timeouts, etc.)
 */
export function isRetryableError(error: unknown): boolean {
  if (error instanceof Error) {
    const message = error.message.toLowerCase();
    return (
      message.includes('network') ||
      message.includes('timeout') ||
      message.includes('connection') ||
      message.includes('fetch') ||
      message.includes('offline')
    );
  }

  return false;
}

/**
 * Checks if an error is a validation error
 */
export function isValidationError(error: unknown): boolean {
  if (error instanceof Error) {
    const message = error.message.toLowerCase();
    return (
      message.includes('validation') ||
      message.includes('invalid') ||
      message.includes('required') ||
      message.includes('format')
    );
  }

  return false;
}

/**
 * Checks if an error is an authentication error
 */
export function isAuthenticationError(error: unknown): boolean {
  if (error instanceof Error) {
    const message = error.message.toLowerCase();
    return (
      message.includes('unauthorized') ||
      message.includes('401') ||
      message.includes('authentication') ||
      message.includes('login')
    );
  }

  return false;
}

/**
 * Checks if an error is an authorization error
 */
export function isAuthorizationError(error: unknown): boolean {
  if (error instanceof Error) {
    const message = error.message.toLowerCase();
    return (
      message.includes('forbidden') ||
      message.includes('403') ||
      message.includes('permission') ||
      message.includes('access denied')
    );
  }

  return false;
}

/**
 * Extracts error details for logging purposes
 */
export function extractErrorDetails(error: unknown): {
  message: string;
  stack?: string;
  name?: string;
  code?: string | number;
  status?: number;
  type: 'Error' | 'String' | 'Unknown';
} {
  if (error instanceof Error) {
    return {
      message: error.message,
      stack: error.stack,
      name: error.name,
      type: 'Error',
    };
  }

  if (typeof error === 'string') {
    return {
      message: error,
      type: 'String',
    };
  }

  return {
    message: 'Unknown error',
    type: 'Unknown',
  };
}

/**
 * Creates a standardized error object for consistent error handling
 */
export function createStandardError(
  message: string,
  context?: ErrorContext,
  originalError?: unknown
): Error {
  const error = new Error(message);

  // Add context as properties for debugging
  if (context) {
    Object.assign(error, context);
  }

  // Add original error for debugging
  if (originalError) {
    (error as any).originalError = originalError;
  }

  return error;
}
