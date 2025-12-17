/**
 * Logging utility for job monitoring system
 * Provides log levels to reduce console noise in production
 */

type LogLevel = 'debug' | 'info' | 'warn' | 'error';

// Determine log level from environment
// In development, show debug logs. In production, only show warnings and errors
const LOG_LEVEL: LogLevel = import.meta.env.DEV ? 'debug' : 'warn';

const LOG_LEVELS: Record<LogLevel, number> = {
	debug: 0,
	info: 1,
	warn: 2,
	error: 3
};

const currentLevel = LOG_LEVELS[LOG_LEVEL];

function shouldLog(level: LogLevel): boolean {
	return LOG_LEVELS[level] >= currentLevel;
}

export const monitoringLogger = {
	debug: (message: string, ...args: any[]): void => {
		if (shouldLog('debug')) {
			console.log(`[JobMonitor] ${message}`, ...args);
		}
	},

	info: (message: string, ...args: any[]): void => {
		if (shouldLog('info')) {
			console.log(`[JobMonitor] ${message}`, ...args);
		}
	},

	warn: (message: string, ...args: any[]): void => {
		if (shouldLog('warn')) {
			console.warn(`[JobMonitor] ${message}`, ...args);
		}
	},

	error: (message: string, ...args: any[]): void => {
		if (shouldLog('error')) {
			console.error(`[JobMonitor] ${message}`, ...args);
		}
	}
};
