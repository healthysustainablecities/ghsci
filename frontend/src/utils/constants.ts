// App-wide constants and configuration

// App Configuration
export const APP_CONFIG = {
  NAME: 'Frontend App',
  VERSION: '1.0.0',
  DESCRIPTION: 'A modern React application built with best practices',
};

// Theme Configuration
export const THEME_CONFIG = {
  DEFAULT_MODE: 'dark' as const,
  TRANSITION_DURATION: 300, // milliseconds
};

// Routing Configuration
export const ROUTES = {
  HOME: '/',
  ABOUT: '/about',
  // Add more routes as needed
} as const;

// Local Storage Keys
export const STORAGE_KEYS = {
  THEME_MODE: 'theme_mode',
  USER_PREFERENCES: 'user_preferences',
} as const;

// Validation Rules
export const VALIDATION_RULES = {
  EMAIL: /^[^\s@]+@[^\s@]+\.[^\s@]+$/,
  PASSWORD_MIN_LENGTH: 8,
  USERNAME_MIN_LENGTH: 3,
  USERNAME_MAX_LENGTH: 20,
} as const;

// Error Messages
export const ERROR_MESSAGES = {
  GENERIC: 'Something went wrong. Please try again.',
  NETWORK_ERROR: 'Network error. Please check your connection.',
  VALIDATION_ERROR: 'Please check your input and try again.',
  UNAUTHORIZED: 'You are not authorized to perform this action.',
  NOT_FOUND: 'The requested resource was not found.',
} as const;

// Success Messages
export const SUCCESS_MESSAGES = {
  SAVE_SUCCESS: 'Successfully saved!',
  DELETE_SUCCESS: 'Successfully deleted!',
  UPDATE_SUCCESS: 'Successfully updated!',
} as const;

// Pagination
export const PAGINATION = {
  DEFAULT_PAGE_SIZE: 10,
  MAX_PAGE_SIZE: 100,
  PAGE_SIZE_OPTIONS: [10, 25, 50, 100],
} as const;

// Utility functions
export const formatUnixTimestamp = (timestamp: number): string => {
  return new Date(timestamp * 1000).toLocaleString();
};

export const formatUnixTimestampRelative = (timestamp: number): string => {
  const now = Date.now() / 1000;
  const diff = now - timestamp;
  
  if (diff < 60) return 'Just now';
  if (diff < 3600) return `${Math.floor(diff / 60)}m ago`;
  if (diff < 86400) return `${Math.floor(diff / 3600)}h ago`;
  if (diff < 2592000) return `${Math.floor(diff / 86400)}d ago`;
  
  return new Date(timestamp * 1000).toLocaleDateString();
};
