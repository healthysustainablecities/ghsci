/**
 * Application Constants
 *
 * Centralized constants and configuration values used throughout the application
 */

// API Configuration
export const API_CONFIG = {
  TIMEOUT: 300000, // 5 minutes
  RETRY_ATTEMPTS: 3,
  RETRY_DELAY: 1000,
} as const;

// SSE Configuration
export const SSE_CONFIG = {
  RECONNECT_DELAY: 1000,
  MAX_RECONNECT_DELAY: 10000,
  MAX_RECONNECT_ATTEMPTS: 20,
  HEARTBEAT_TIMEOUT: 60000,
  CONNECTION_TIMEOUT: 15000,
} as const;

// UI Configuration
export const UI_CONFIG = {
  TOAST_DURATION: 5000,
  LOADING_DEBOUNCE: 300,
  ANIMATION_DURATION: 200,
  SIDEBAR_WIDTH: 240,
  HEADER_HEIGHT: 64,
} as const;

// File Upload Configuration
export const FILE_CONFIG = {
  MAX_SIZE: 10 * 1024 * 1024, // 10MB
  ALLOWED_EXTENSIONS: {
    CSV: ['.csv'],
    GEOJSON: ['.geojson', '.json'],
    SHAPEFILE: ['.shp', '.shx', '.dbf', '.prj'],
    RASTER: ['.tif', '.tiff', '.geotiff'],
  },
  MIME_TYPES: {
    CSV: 'text/csv',
    GEOJSON: 'application/geo+json',
    SHAPEFILE: 'application/octet-stream',
    RASTER: 'image/tiff',
  },
} as const;

// Map Configuration
export const MAP_CONFIG = {
  DEFAULT_ZOOM: 11,
  MIN_ZOOM: 1,
  MAX_ZOOM: 20,
  DEFAULT_CENTER: [0, 0] as [number, number],
  DEFAULT_PITCH: 0,
  DEFAULT_BEARING: 0,
  FIT_BOUNDS_PADDING: 24,
  ANIMATION_DURATION: 1000,
} as const;

// Task Configuration
export const TASK_CONFIG = {
  MAX_DISPLAY_TASKS: 4,
  POLLING_INTERVAL: 2000,
  TIMEOUT_WARNING: 300000, // 5 minutes
  TIMEOUT_ERROR: 600000, // 10 minutes
} as const;

// Project Configuration
export const PROJECT_CONFIG = {
  MAX_NAME_LENGTH: 100,
  MIN_NAME_LENGTH: 3,
  ALLOWED_CHARACTERS: /^[a-zA-Z0-9_-]+$/,
  DEFAULT_REGION: 'turin',
} as const;

// Error Messages
export const ERROR_MESSAGES = {
  NETWORK: 'Network connection failed. Please check your internet connection.',
  VALIDATION: 'Please check your input and try again.',
  PERMISSION: 'You do not have permission to perform this action.',
  NOT_FOUND: 'The requested resource was not found.',
  SERVER_ERROR: 'An internal server error occurred. Please try again later.',
  TIMEOUT: 'The request timed out. Please try again.',
  UPLOAD_FAILED: 'File upload failed. Please check the file format and try again.',
  DOWNLOAD_FAILED: 'File download failed. Please try again.',
  SAVE_FAILED: 'Failed to save changes. Please try again.',
  DELETE_FAILED: 'Failed to delete item. Please try again.',
  CREATE_FAILED: 'Failed to create item. Please check your input and try again.',
  UPDATE_FAILED: 'Failed to update item. Please try again.',
} as const;

// Success Messages
export const SUCCESS_MESSAGES = {
  SAVED: 'Changes saved successfully!',
  CREATED: 'Item created successfully!',
  UPDATED: 'Item updated successfully!',
  DELETED: 'Item deleted successfully!',
  UPLOADED: 'File uploaded successfully!',
  DOWNLOADED: 'File downloaded successfully!',
  TASK_STARTED: 'Task started successfully!',
  TASK_COMPLETED: 'Task completed successfully!',
  PROJECT_CREATED: 'Project created successfully!',
  PROJECT_SWITCHED: 'Project switched successfully!',
  PROJECT_DELETED: 'Project deleted successfully!',
} as const;

// Warning Messages
export const WARNING_MESSAGES = {
  UNSAVED_CHANGES: 'You have unsaved changes. Do you want to save before leaving?',
  DATA_LOSS: 'This action may result in data loss. Are you sure you want to continue?',
  DEPRECATED_FEATURE: 'This feature is deprecated and may be removed in future versions.',
  CONFIRMATION_REQUIRED: 'Please confirm this action.',
  LARGE_FILE: 'The file is large and may take time to process.',
  NETWORK_SLOW: 'Your network connection seems slow. This may take longer than usual.',
} as const;

// Info Messages
export const INFO_MESSAGES = {
  LOADING: 'Loading...',
  PROCESSING: 'Processing...',
  REDIRECTING: 'Redirecting...',
  MAINTENANCE: 'Scheduled maintenance is in progress. Some features may be unavailable.',
  FEATURE_COMING_SOON: 'This feature is coming soon!',
  NO_DATA: 'No data available.',
  SEARCHING: 'Searching...',
  UPLOADING: 'Uploading file...',
  DOWNLOADING: 'Downloading file...',
} as const;

// Validation Messages
export const VALIDATION_MESSAGES = {
  REQUIRED: 'This field is required.',
  EMAIL: 'Please enter a valid email address.',
  URL: 'Please enter a valid URL.',
  NUMBER: 'Please enter a valid number.',
  POSITIVE_NUMBER: 'Please enter a positive number.',
  MIN_LENGTH: (min: number) => `Must be at least ${min} characters long.`,
  MAX_LENGTH: (max: number) => `Must be no more than ${max} characters long.`,
  MIN_VALUE: (min: number) => `Must be at least ${min}.`,
  MAX_VALUE: (max: number) => `Must be no more than ${max}.`,
  PATTERN: 'Please enter a valid format.',
  FILE_SIZE: (maxSize: string) => `File size must be less than ${maxSize}.`,
  FILE_TYPE: (allowedTypes: string[]) => `File type must be one of: ${allowedTypes.join(', ')}.`,
} as const;

// Route Paths
export const ROUTES = {
  HOME: '/',
  INDICATORS: '/indicators',
  RESULTS: '/results',
  SETTINGS: '/settings',
  PROJECTS: '/projects',
  TASKS: '/tasks',
  DEBUG: '/debug',
} as const;

// Query Keys
export const QUERY_KEYS = {
  PROJECTS: 'projects',
  INDICATORS: 'indicators',
  TASKS: 'tasks',
  RESULTS: 'results',
  SETTINGS: 'settings',
  REGIONS: 'regions',
  POIS: 'pois',
  POPULATION: 'population',
} as const;

// Local Storage Keys
export const STORAGE_KEYS = {
  THEME: 'ghsci-theme',
  PROJECT: 'ghsci-active-project',
  SETTINGS: 'ghsci-settings',
  USER_PREFERENCES: 'ghsci-user-preferences',
} as const;

// Feature Flags
export const FEATURES = {
  NEW_TOASTS: true,
  DEBUG_LOGGING: process.env.NODE_ENV === 'development',
  EXPERIMENTAL_FEATURES: false,
  BETA_FEATURES: false,
} as const;

// Color Themes
export const THEMES = {
  LIGHT: 'light',
  DARK: 'dark',
  SYSTEM: 'system',
} as const;

// Task Status
export const TASK_STATUS = {
  PENDING: 'pending',
  QUEUED: 'queued',
  RUNNING: 'running',
  COMPLETED: 'completed',
  FAILED: 'failed',
  CANCELLED: 'cancelled',
  ERROR: 'error',
} as const;

// Indicator Types
export const INDICATOR_TYPES = {
  ACCESSIBILITY: 'accessibility',
  DENSITY: 'density',
  DIVERSITY: 'diversity',
  PROXIMITY: 'proximity',
  QUALITY: 'quality',
} as const;

// Map Layer Types
export const LAYER_TYPES = {
  RASTER: 'raster',
  VECTOR: 'vector',
  POINT: 'point',
  LINE: 'line',
  POLYGON: 'polygon',
} as const;

// Coordinate Reference Systems
export const CRS = {
  WGS84: 'EPSG:4326',
  WEB_MERCATOR: 'EPSG:3857',
  UTM_ZONE_32N: 'EPSG:32632',
  UTM_ZONE_33N: 'EPSG:32633',
} as const;

// Default Values
export const DEFAULTS = {
  PROJECT_NAME: 'New Project',
  REGION_NAME: 'Turin',
  INDICATOR_NAME: 'Accessibility',
  TASK_NAME: 'New Task',
  MAP_STYLE: 'https://demotiles.maplibre.org/style.json',
  COLORMAP: 'viridis',
  OPACITY: 1.0,
} as const;
