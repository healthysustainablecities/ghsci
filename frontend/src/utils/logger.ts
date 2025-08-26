/**
 * Professional logging service for frontend application
 * Provides environment-aware logging with structured output
 */

export type LogLevel = 'debug' | 'info' | 'warn' | 'error';

export interface LogContext {
  component?: string;
  action?: string;
  userId?: string;
  sessionId?: string;
  requestId?: string;
  [key: string]: unknown;
}

/**
 * Professional logger with environment awareness and structured output
 */
export class Logger {
  private static readonly isDevelopment = import.meta.env.MODE === 'development';
  private static readonly isTest = import.meta.env.MODE === 'test';

  /**
   * Debug level logging - development only
   */
  static debug(message: string, context?: LogContext | unknown): void {
    if (this.isDevelopment && !this.isTest) {
      console.log(
        `🔍 [DEBUG] ${message}`,
        context && this.formatContext(context)
      );
    }
  }

  /**
   * Info level logging - development and production
   */
  static info(message: string, context?: LogContext | unknown): void {
    if (this.isDevelopment && !this.isTest) {
      console.info(
        `ℹ️ [INFO] ${message}`,
        context && this.formatContext(context)
      );
    }
    // In production, could send to analytics service
    this.sendToAnalytics('info', message, context);
  }

  /**
   * Warning level logging - all environments
   */
  static warn(message: string, context?: LogContext | unknown): void {
    console.warn(
      `⚠️ [WARN] ${message}`,
      context && this.formatContext(context)
    );
    // In production, send to monitoring service
    this.sendToMonitoring('warn', message, context);
  }

  /**
   * Error level logging - all environments
   */
  static error(message: string, error?: Error | unknown, context?: LogContext): void {
    const errorInfo = error instanceof Error 
      ? { message: error.message, stack: error.stack, name: error.name }
      : error;

    console.error(
      `❌ [ERROR] ${message}`,
      errorInfo,
      context && this.formatContext(context)
    );

    // In production, send to error tracking service
    this.sendToErrorTracking(message, error, context);
  }

  /**
   * API request logging
   */
  static apiRequest(method: string, url: string, context?: LogContext): void {
    this.debug(`🚀 API Request: ${method.toUpperCase()} ${url}`, {
      ...context,
      type: 'api_request',
      method,
      url,
    });
  }

  /**
   * API response logging
   */
  static apiResponse(status: number, url: string, duration?: number, context?: LogContext): void {
    const emoji = status >= 400 ? '❌' : '✅';
    this.debug(`${emoji} API Response: ${status} ${url}${duration ? ` (${duration}ms)` : ''}`, {
      ...context,
      type: 'api_response',
      status,
      url,
      duration,
    });
  }

  /**
   * User interaction logging
   */
  static userAction(action: string, component: string, context?: LogContext): void {
    this.debug(`👤 User Action: ${action} in ${component}`, {
      ...context,
      type: 'user_action',
      action,
      component,
    });
  }

  /**
   * Performance logging
   */
  static performance(operation: string, duration: number, context?: LogContext): void {
    const level = duration > 1000 ? 'warn' : 'debug';
    const message = `⚡ Performance: ${operation} took ${duration}ms`;
    
    if (level === 'warn') {
      this.warn(message, { ...context, type: 'performance', operation, duration });
    } else {
      this.debug(message, { ...context, type: 'performance', operation, duration });
    }
  }

  /**
   * Component lifecycle logging
   */
  static lifecycle(component: string, event: 'mount' | 'unmount' | 'update', context?: LogContext): void {
    this.debug(`🔄 ${component} ${event}`, {
      ...context,
      type: 'lifecycle',
      component,
      event,
    });
  }

  /**
   * Format context for structured logging
   */
  private static formatContext(context: LogContext | unknown): LogContext | unknown {
    if (!context || typeof context !== 'object') {
      return context;
    }

    return {
      timestamp: new Date().toISOString(),
      url: window.location.pathname,
      userAgent: navigator.userAgent,
      ...context,
    };
  }

  /**
   * Send analytics data (placeholder for future implementation)
   */
  private static sendToAnalytics(_level: LogLevel, _message: string, _context?: LogContext | unknown): void {
    // TODO: Implement analytics service integration
    // Example: analyticsService.track(level, message, context);
  }

  /**
   * Send monitoring data (placeholder for future implementation)
   */
  private static sendToMonitoring(_level: LogLevel, _message: string, _context?: LogContext | unknown): void {
    // TODO: Implement monitoring service integration
    // Example: monitoringService.log(level, message, context);
  }

  /**
   * Send error tracking data (placeholder for future implementation)
   */
  private static sendToErrorTracking(_message: string, _error?: Error | unknown, _context?: LogContext): void {
    // TODO: Implement error tracking service integration
    // Example: errorTrackingService.captureException(error, { extra: context });
  }
}

// Convenience exports for common logging patterns
export const logger = Logger;

/**
 * Performance measurement utility
 */
export function measurePerformance<T>(
  operation: string,
  fn: () => T,
  context?: LogContext
): T {
  const start = performance.now();
  try {
    const result = fn();
    const duration = performance.now() - start;
    Logger.performance(operation, duration, context);
    return result;
  } catch (error) {
    const duration = performance.now() - start;
    Logger.error(`Performance measurement failed for ${operation}`, error, {
      ...context,
      duration,
    });
    throw error;
  }
}

/**
 * Async performance measurement utility
 */
export async function measureAsyncPerformance<T>(
  operation: string,
  fn: () => Promise<T>,
  context?: LogContext
): Promise<T> {
  const start = performance.now();
  try {
    const result = await fn();
    const duration = performance.now() - start;
    Logger.performance(operation, duration, context);
    return result;
  } catch (error) {
    const duration = performance.now() - start;
    Logger.error(`Async performance measurement failed for ${operation}`, error, {
      ...context,
      duration,
    });
    throw error;
  }
}

// Default export
export default Logger;
