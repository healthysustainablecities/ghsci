import type { IndicatorSchema, JobResponse } from '../../../generated/api';

/**
 * Props for the IndicatorRunner component
 */
export interface IndicatorRunnerProps {
	/** The indicator schema to run */
	indicator: IndicatorSchema;
	/** Parameters for the indicator run */
	parameters: Record<string, any>;
	/** Callback when a job completes */
	onJobComplete?: (job: JobResponse) => void;
	/** Callback when a job is selected */
	onJobSelect?: (jobId: string | null) => void;
	/** Whether to show compact version for bulk operations */
	compact?: boolean;
}

/**
 * Props for the LayerPreview component
 */
export interface LayerPreviewProps {
	/** The indicator schema to show layers for */
	indicator: IndicatorSchema;
	/** Project settings containing layer configurations */
	settings: Record<string, unknown>;
}

/**
 * Props for the JobProgressMonitor component
 */
export interface JobProgressMonitorProps {
	/** The job to monitor */
	job: JobResponse & {
		step?: string | null;
		message?: string | null;
		lastUpdate?: string | null;
		events?: JobTimelineEvent[];
	};
	/** Callback when job completes */
	onComplete?: (job: JobResponse) => void;
	/** Callback when job is cancelled */
	onCancel?: (jobId: string) => void;
	/** Callback when results are viewed */
	onViewResults?: (jobId: string) => void;
}

/**
 * Resolved layer information for display
 */
export interface ResolvedLayer {
	/** Layer name/key */
	name: string;
	/** Human-readable description */
	description: string;
	/** Source type (file, service, database) */
	sourceType: 'file' | 'service' | 'database';
	/** Additional context (service URL, file path, etc.) */
	details?: string;
}

export interface JobTimelineEvent {
	step?: string | null;
	message?: string | null;
	status?: string | null;
	timestamp?: string | null;
	progress?: number | null;
}

/**
 * Job status types for UI display
 */
export type JobStatusType = 'success' | 'warning' | 'error' | 'info';

/**
 * Utility functions for job status handling
 */
export interface JobStatusUtils {
	/** Get the status type for UI components */
	getStatusType: (status: string) => JobStatusType;
	/** Get a human-readable status label */
	getStatusLabel: (status: string) => string;
	/** Check if a job is in a terminal state */
	isTerminal: (status: string) => boolean;
	/** Check if a job can be cancelled */
	canCancel: (status: string) => boolean;
}
