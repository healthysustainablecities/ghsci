/**
 * Environment Configuration
 *
 * Centralized environment variable validation and configuration
 * for the GHSCI frontend application.
 */

export interface EnvironmentConfig {
  API_BASE_URL: string;
  APP_ENV: 'development' | 'production' | 'test';
  DEBUG: boolean;
  LOG_LEVEL: 'debug' | 'info' | 'warn' | 'error';
}

/**
 * Validates and loads environment configuration
 * @throws Error if required environment variables are missing in production
 */
function validateEnvironment(): EnvironmentConfig {
  const apiBaseUrl = import.meta.env.VITE_API_BASE_URL;
  const appEnv = (import.meta.env.MODE || 'development') as EnvironmentConfig['APP_ENV'];

  // Validate required environment variables in production
  if (!apiBaseUrl && appEnv === 'production') {
    throw new Error('VITE_API_BASE_URL is required in production environment');
  }

  // Validate API_BASE_URL format if provided and not empty
  if (apiBaseUrl && apiBaseUrl.trim() !== '') {
    try {
      new URL(apiBaseUrl);
    } catch {
      throw new Error(`Invalid VITE_API_BASE_URL format: ${apiBaseUrl}`);
    }
  }

  return {
    API_BASE_URL: apiBaseUrl || 'http://localhost:8000/api/v1',
    APP_ENV: appEnv,
    DEBUG: appEnv === 'development',
    LOG_LEVEL: appEnv === 'development' ? 'debug' : 'warn',
  };
}

/**
 * Validated environment configuration
 * This will throw an error on import if environment is invalid
 */
export const environment = validateEnvironment();

/**
 * Helper function to check if we're in development mode
 */
export const isDevelopment = environment.APP_ENV === 'development';

/**
 * Helper function to check if we're in production mode
 */
export const isProduction = environment.APP_ENV === 'production';

/**
 * Helper function to check if we're in test mode
 */
export const isTest = environment.APP_ENV === 'test';
