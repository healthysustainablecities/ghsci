/**
 * Feature Flags Configuration
 *
 * Centralized feature flags for development and production environments
 */

/**
 * Feature flags for the application
 */
export const FEATURES = {
  // Debug components - only show in development
  DEBUG_MONITORS: import.meta.env.DEV,
  PERFORMANCE_MONITORING: import.meta.env.DEV,
  SSE_MONITOR: import.meta.env.DEV,
} as const;
