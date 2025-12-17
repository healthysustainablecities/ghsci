import type { JobStatusType, JobStatusUtils } from '../types/local.types';

/**
 * Job status utilities for UI display and logic
 */
export const jobStatusUtils: JobStatusUtils = {
	/**
	 * Get the status type for Carbon UI components
	 */
	getStatusType: (status: string): JobStatusType => {
		switch (status?.toLowerCase()) {
			case 'completed':
				return 'success';
			case 'failed':
			case 'cancelled':
				return 'error';
			case 'running':
				return 'info';
			case 'queued':
				return 'warning';
			default:
				return 'info';
		}
	},

	/**
	 * Get a human-readable status label
	 */
	getStatusLabel: (status: string): string => {
		if (!status) return 'Unknown';

		// Capitalize first letter
		return status.charAt(0).toUpperCase() + status.slice(1).toLowerCase();
	},

	/**
	 * Check if a job is in a terminal state (finished)
	 */
	isTerminal: (status: string): boolean => {
		const terminalStates = ['completed', 'failed', 'cancelled'];
		return terminalStates.includes(status?.toLowerCase());
	},

	/**
	 * Check if a job can be cancelled
	 */
	canCancel: (status: string): boolean => {
		const cancellableStates = ['queued', 'running'];
		return cancellableStates.includes(status?.toLowerCase());
	}
};

/**
 * Format a date string for display
 */
export function formatDate(dateString: string | null): string {
	if (!dateString) return 'Never';

	try {
		const date = new Date(dateString);
		return date.toLocaleString();
	} catch {
		return 'Invalid Date';
	}
}

/**
 * Format duration between two dates
 */
export function formatDuration(startDate: string | null, endDate: string | null): string {
	if (!startDate) return 'Not started';

	try {
		const start = new Date(startDate);
		const end = endDate ? new Date(endDate) : new Date();
		const durationMs = end.getTime() - start.getTime();

		if (durationMs < 1000) {
			return '< 1s';
		} else if (durationMs < 60000) {
			return `${Math.round(durationMs / 1000)}s`;
		} else if (durationMs < 3600000) {
			return `${Math.round(durationMs / 60000)}m ${Math.round((durationMs % 60000) / 1000)}s`;
		} else {
			const hours = Math.floor(durationMs / 3600000);
			const minutes = Math.round((durationMs % 3600000) / 60000);
			return `${hours}h ${minutes}m`;
		}
	} catch {
		return 'Unknown';
	}
}

/**
 * Get a CSS class for job status
 */
export function getJobStatusClass(status: string): string {
	return `job-status-${status?.toLowerCase() || 'unknown'}`;
}

/**
 * Sort jobs by creation date (newest first)
 */
export function sortJobsByDate<T extends { createdAt?: string }>(jobs: T[]): T[] {
	return [...jobs].sort((a, b) => {
		const aTime = new Date(a.createdAt || 0).getTime();
		const bTime = new Date(b.createdAt || 0).getTime();
		return bTime - aTime; // Newest first
	});
}
