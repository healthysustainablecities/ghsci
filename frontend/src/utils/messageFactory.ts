/**
 * Centralized message factory for consistent error messages and user feedback
 * Provides standardized messages across the application
 */

export const messageFactory = {
  project: {
    opened: (name: string) => `Project '${name}' opened successfully`,
    created: (name: string) => `Project '${name}' created and activated`,
    closed: () => 'Project closed successfully',
    switchFailed: (name: string) => `Failed to switch to project '${name}'`,
    createFailed: (name: string) => `Failed to create project '${name}'`,
    closeFailed: () => 'Failed to close project',
  },

  settings: {
    saved: () => 'Settings saved successfully!',
    saveFailed: () => 'Failed to save settings',
    loadFailed: () => 'Failed to load settings',
    validationFailed: (field?: string) =>
      `Settings validation failed${field ? ` in ${field}` : ''}`,
  },

  tasks: {
    started: (name: string) => `Task '${name}' started successfully`,
    completed: (name: string) => `Task '${name}' completed successfully`,
    failed: (name: string) => `Task '${name}' failed`,
    cancelled: (name: string) => `Task '${name}' cancelled`,
    startFailed: (name: string) => `Failed to start task '${name}'`,
    cancelFailed: (name: string) => `Failed to cancel task '${name}'`,
  },

  files: {
    uploaded: (name: string) => `File '${name}' uploaded successfully`,
    uploadFailed: (name: string) => `Failed to upload file '${name}'`,
    deleted: (name: string) => `File '${name}' deleted successfully`,
    deleteFailed: (name: string) => `Failed to delete file '${name}'`,
    invalidType: (allowedTypes: string) =>
      `Invalid file type. Allowed types: ${allowedTypes}`,
    tooLarge: (maxSize: string) => `File too large. Maximum size: ${maxSize}`,
    notFound: (name: string) => `File '${name}' not found`,
  },

  geocoding: {
    searchFailed: (query: string) => `Failed to search for '${query}'`,
    detailsFailed: (place: string) => `Failed to get details for '${place}'`,
    noResults: (query: string) => `No results found for '${query}'`,
    invalidQuery: () => 'Invalid search query',
  },

  map: {
    loadFailed: () => 'Failed to load map',
    renderFailed: () => 'Failed to render map data',
    boundsInvalid: () => 'Invalid map bounds',
    styleLoadFailed: () => 'Failed to load map style',
  },

  indicators: {
    runFailed: (name: string) => `Failed to run indicator '${name}'`,
    runSuccess: (name: string) => `Indicator '${name}' completed successfully`,
    loadFailed: () => 'Failed to load indicators',
    invalidConfig: (name: string) => `Invalid configuration for indicator '${name}'`,
  },

  results: {
    loadFailed: () => 'Failed to load results',
    renderFailed: () => 'Failed to render results',
    exportFailed: (format: string) => `Failed to export results as ${format}`,
    exportSuccess: (format: string) => `Results exported as ${format} successfully`,
  },

  error: {
    network: () => 'Network error. Please check your connection and try again.',
    unauthorized: () => 'You do not have permission to perform this action',
    forbidden: () => 'Access denied. You do not have permission for this resource',
    notFound: (resource: string) => `${resource} not found`,
    serverError: () => 'Server error. Please try again later.',
    validation: (field?: string) =>
      `Validation error${field ? ` in ${field}` : ''}. Please check your input.`,
    timeout: () => 'Request timed out. Please try again.',
    unknown: () => 'An unexpected error occurred. Please try again.',
    offline: () => 'You appear to be offline. Please check your connection.',
  },

  loading: {
    default: () => 'Loading...',
    saving: () => 'Saving...',
    uploading: () => 'Uploading...',
    processing: () => 'Processing...',
    connecting: () => 'Connecting...',
    disconnecting: () => 'Disconnecting...',
  },

  confirmation: {
    deleteProject: (name: string) =>
      `Are you sure you want to delete project '${name}'? This action cannot be undone.`,
    deleteFile: (name: string) =>
      `Are you sure you want to delete file '${name}'? This action cannot be undone.`,
    cancelTask: (name: string) =>
      `Are you sure you want to cancel task '${name}'?`,
    closeProject: () =>
      'Are you sure you want to close the current project? Any unsaved changes will be lost.',
    reloadPage: () =>
      'Are you sure you want to reload the page? Any unsaved changes will be lost.',
  },

  info: {
    noProjects: () => 'No projects found. Create a new project to get started.',
    noTasks: () => 'No tasks found. Run an indicator to see tasks here.',
    noResults: () => 'No results available. Run an indicator to generate results.',
    noFiles: () => 'No files found. Upload a file to get started.',
    noIndicators: () => 'No indicators available.',
    projectSwitched: (name: string) => `Switched to project '${name}'`,
    settingsChanged: () => 'Settings have been modified. Remember to save your changes.',
    autoSave: () => 'Changes saved automatically',
  },

  warnings: {
    unsavedChanges: () => 'You have unsaved changes. Save before leaving?',
    largeFile: (size: string) => `Large file detected (${size}). Upload may take a while.`,
    slowConnection: () => 'Slow connection detected. Some features may be slower than usual.',
    browserNotSupported: () => 'Your browser may not support all features. Consider updating.',
    experimentalFeature: (feature: string) =>
      `'${feature}' is an experimental feature and may not work as expected.`,
  },
} as const;

/**
 * Helper function to format error messages with context
 */
export function formatErrorMessage(error: unknown, action: string, context?: Record<string, unknown>): string {
  if (error instanceof Error) {
    const message = error.message.toLowerCase();

    if (message.includes('network') || message.includes('fetch')) {
      return messageFactory.error.network();
    }

    if (message.includes('unauthorized') || message.includes('401')) {
      return messageFactory.error.unauthorized();
    }

    if (message.includes('forbidden') || message.includes('403')) {
      return messageFactory.error.forbidden();
    }

    if (message.includes('not found') || message.includes('404')) {
      return messageFactory.error.notFound(context?.resource as string || 'Resource');
    }

    if (message.includes('timeout')) {
      return messageFactory.error.timeout();
    }

    if (message.includes('validation') || message.includes('invalid')) {
      return messageFactory.error.validation(context?.field as string);
    }

    if (message.includes('offline')) {
      return messageFactory.error.offline();
    }

    // Return the original error message if it's user-friendly
    if (message.length < 100 && !message.includes('stack')) {
      return `Failed to ${action}: ${error.message}`;
    }
  }

  if (typeof error === 'string') {
    return `Failed to ${action}: ${error}`;
  }

  return `Failed to ${action}. Please try again.`;
}

/**
 * Helper function to get user-friendly error messages for common scenarios
 */
export function getErrorMessage(error: unknown, context?: {
  action?: string;
  resource?: string;
  field?: string;
}): string {
  if (error instanceof Error) {
    return formatErrorMessage(error, context?.action || 'perform action', context);
  }

  if (typeof error === 'string') {
    return error;
  }

  return messageFactory.error.unknown();
}
