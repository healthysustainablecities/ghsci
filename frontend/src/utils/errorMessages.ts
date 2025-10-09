/**
 * Error message utilities for user-friendly error handling
 */

export interface ErrorDetails {
  title: string;
  message: string;
  suggestion?: string;
}

/**
 * Parse error object and return user-friendly message
 */
export function parseError(error: unknown): ErrorDetails {
  // Network error
  if (error instanceof Error && error.message.includes('Network Error')) {
    return {
      title: 'Connection Error',
      message: 'Unable to connect to the server.',
      suggestion: 'Please check your internet connection and ensure the server is running.',
    };
  }

  // Axios error with response
  if (typeof error === 'object' && error !== null && 'response' in error) {
    const axiosError = error as any;
    const status = axiosError.response?.status;
    const detail = axiosError.response?.data?.detail || axiosError.response?.data?.message;

    switch (status) {
      case 400:
        return {
          title: 'Invalid Request',
          message: detail || 'The request contains invalid data.',
          suggestion: 'Please check your input and try again.',
        };

      case 403:
        return {
          title: 'Permission Denied',
          message: detail || 'You do not have permission to perform this action.',
          suggestion: 'Please contact an administrator if you believe this is an error.',
        };

      case 404:
        return {
          title: 'Not Found',
          message: detail || 'The requested resource could not be found.',
          suggestion: 'Please check that the project still exists and try again.',
        };

      case 409:
        return {
          title: 'Conflict',
          message: detail || 'The request conflicts with existing data.',
          suggestion: 'A project with this name may already exist. Please choose a different name.',
        };

      case 500:
        return {
          title: 'Server Error',
          message: detail || 'An unexpected error occurred on the server.',
          suggestion: 'Please try again later. If the problem persists, contact support.',
        };

      default:
        return {
          title: 'Error',
          message: detail || 'An unexpected error occurred.',
          suggestion: 'Please try again.',
        };
    }
  }

  // Generic error
  if (error instanceof Error) {
    return {
      title: 'Error',
      message: error.message,
      suggestion: 'Please try again.',
    };
  }

  // Unknown error
  return {
    title: 'Unknown Error',
    message: 'An unexpected error occurred.',
    suggestion: 'Please try again or contact support if the problem persists.',
  };
}

/**
 * Format error for display
 */
export function formatErrorMessage(error: unknown): string {
  const details = parseError(error);
  let message = details.message;
  if (details.suggestion) {
    message += ` ${details.suggestion}`;
  }
  return message;
}

/**
 * Specific error messages for project operations
 */
export const ProjectErrors = {
  DELETE_ACTIVE: {
    title: 'Cannot Delete Active Project',
    message: 'You cannot delete the currently active project.',
    suggestion: 'Please switch to another project first, then try deleting this one.',
  },

  CREATE_EXISTS: {
    title: 'Project Already Exists',
    message: 'A project with this name already exists.',
    suggestion: 'Please choose a different name or delete the existing project first.',
  },

  INVALID_NAME: {
    title: 'Invalid Project Name',
    message: 'The project name contains invalid characters.',
    suggestion: 'Use only lowercase letters, numbers, and hyphens. Name must be 2-50 characters.',
  },

  NOT_FOUND: {
    title: 'Project Not Found',
    message: 'The requested project does not exist.',
    suggestion: 'The project may have been deleted. Please refresh the project list.',
  },

  NETWORK_ERROR: {
    title: 'Connection Error',
    message: 'Unable to communicate with the server.',
    suggestion: 'Check your internet connection and ensure the server is running.',
  },
};
