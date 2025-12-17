import { api } from '../../../api/client';
import type { JobResponse, RunIndicatorRequest } from '../../../generated/api';
import { buildRunRequest } from '../../../services/IndicatorRequestBuilder';
import {
    jobStreamService,
    type JobStreamMessage
} from '../../../services/job-stream.service';

export interface JobExecutionOptions {
	indicatorId: string;
	parameters: Record<string, any>;
	settings: Record<string, unknown>;
}

type JobUpdateEventPayload = Extract<JobStreamMessage, { type: 'event' }>['payload'];

export const jobStreamStatus = jobStreamService.status;

type TrackedJob = JobResponse & {
	step?: string | null;
	message?: string | null;
	lastUpdate?: string | null;
	events?: JobUpdateEventPayload[];
};

// Simplified reactive store using Svelte 5 runes
let jobs = $state<TrackedJob[]>([]);
let activeJobId = $state<string | null>(null);
let isLoading = $state(false);
let error = $state<string | null>(null);
let pendingJobRequests = $state(0);
const DEBUG_SSE = true;

// Job history management
const MAX_JOB_HISTORY = 100; // Keep maximum 100 jobs in memory

// Bulk operation state
let isBulkOperationRunning = $state(false);

// Monitoring initialization state
let isMonitoringInitialized = $state(false);

// Derived reactive state
const activeJob = $derived(jobs.find((job) => job.id === activeJobId));
const hasActiveJobs = $derived(
	jobs.some((job) => job.status === 'running' || job.status === 'queued')
);

// SSE stream subscription management
let streamUnsubscribe: (() => void) | null = null;

export function initializeJobMonitoring(): void {
	const needsSnapshot = !isMonitoringInitialized;
	attachStreamSubscription();

	if (needsSnapshot) {
		refreshJobs();
	}
}

export function cleanupJobMonitoring(): void {
	detachStreamIfIdle();
}

export function resetJobMonitoring(): void {
	if (streamUnsubscribe) {
		streamUnsubscribe();
		streamUnsubscribe = null;
	}
	jobStreamService.disconnect();
	jobs = [];
	activeJobId = null;
	isMonitoringInitialized = false;
	syncActiveJobsFlag();
}

function attachStreamSubscription(): void {
	if (streamUnsubscribe) {
		return;
	}

	streamUnsubscribe = jobStreamService.subscribe(handleStreamMessage);
	isMonitoringInitialized = true;
	syncActiveJobsFlag(true);
}

function detachStreamIfIdle(workInFlight?: boolean): void {
	if (!streamUnsubscribe) {
		return;
	}

	const shouldStayConnected =
		workInFlight ?? (hasActiveJobs || pendingJobRequests > 0 || isBulkOperationRunning);

	if (shouldStayConnected) {
		return;
	}

	streamUnsubscribe();
	streamUnsubscribe = null;
	jobStreamService.disconnect();
	isMonitoringInitialized = false;
}

function handleStreamMessage(message: JobStreamMessage): void {
	if (DEBUG_SSE) {
		console.groupCollapsed('[JobMonitor::SSE]', message.type);
		console.log('payload:', message.payload);
		console.log('activeJobId:', activeJobId, 'pendingJobRequests:', pendingJobRequests);
		console.log('jobs length:', jobs.length, 'hasActiveJobs:', hasActiveJobs);
		console.groupEnd();
	}

	switch (message.type) {
		case 'event':
			applyJobEvent(message.payload);
			break;
		case 'snapshot':
			applyJobsSnapshot(message.payload);
			break;
		case 'error':
			error = message.payload.message;
			break;
	}
}

/**
 * Run an indicator with the given parameters and settings
 */
export async function runJob(options: JobExecutionOptions): Promise<string> {
	const { indicatorId, parameters, settings } = options;

	attachStreamSubscription();
	await jobStreamService.ensureConnected(true);

	startJobRequest();
	error = null;

	try {
		// Build the request using the existing IndicatorRequestBuilder
		// This automatically resolves layer configurations from settings
		const request: RunIndicatorRequest = await buildRunRequest({
			indicatorId,
			settings,
			overrides: {
				parameters,
				allow_duplicate: true
			}
		});

		// Use the Svelte API client
		const response = await api.POST('/api/v1/indicators/{indicator_id}/run', {
			params: {
				path: {
					indicator_id: indicatorId
				}
			},
			body: request
		});

		if (response.error) {
			throw new Error(response.error.message || 'Failed to run indicator');
		}

		if (!response.data?.jobId) {
			throw new Error('No job ID returned from server');
		}

		const jobId = response.data.jobId;

		// Optimistic update - add job to local state
		const optimisticJob: TrackedJob = {
			id: jobId,
			indicator_id: indicatorId,
			param_hash: '', // Will be filled by SSE/server
			status: 'queued',
			progress: 0,
			createdAt: new Date().toISOString(),
			startedAt: null,
			finishedAt: null,
			error: null,
			outputs: {},
		project_id: null, // Will be filled by server
		events: []
		};

		jobs.unshift(optimisticJob);
		enforceJobHistoryLimit();
		activeJobId = jobId;
		syncActiveJobsFlag();

		return jobId;
	} catch (err) {
		error = err instanceof Error ? err.message : 'Failed to run indicator';
		throw err;
	} finally {
		endJobRequest();
	}
}

/**
 * Cancel a running job
 */
export async function cancelJob(jobId: string): Promise<boolean> {
	try {
		const response = await api.DELETE('/api/v1/jobs/{job_id}', {
			params: {
				path: {
					job_id: jobId
				}
			}
		});

		if (response.error) {
			throw new Error(response.error.message || 'Failed to cancel job');
		}

		// Update local state optimistically
		updateJobStatus(jobId, 'cancelled');

		return true;
	} catch (error) {
		console.error('Failed to cancel job:', error);
		return false;
	}
}

/**
 * Select a job as active for monitoring
 */
export function selectJob(jobId: string | null): void {
	activeJobId = jobId;
}

/**
 * Enforce maximum job history limit by removing oldest completed jobs
 */
function enforceJobHistoryLimit(): void {
	const activeJobs = jobs.filter((job) => job.status === 'running' || job.status === 'queued');
	const completedJobs = jobs.filter(
		(job) => job.status === 'completed' || job.status === 'failed' || job.status === 'cancelled'
	);

	// Sort completed jobs by creation date (newest first)
	completedJobs.sort((a, b) => new Date(b.createdAt).getTime() - new Date(a.createdAt).getTime());

	// Keep only the most recent completed jobs up to the limit
	const maxCompletedJobs = MAX_JOB_HISTORY - activeJobs.length;
	const recentCompletedJobs = completedJobs.slice(0, Math.max(0, maxCompletedJobs));

	// Combine active and recent completed jobs
	jobs = [...activeJobs, ...recentCompletedJobs];
}

/**
 * Clear all completed jobs
 */
export function clearCompletedJobs(): void {
	jobs = jobs.filter((job) => job.status === 'running' || job.status === 'queued');

	// Clear active job if it was completed
	if (activeJob && ['completed', 'failed', 'cancelled'].includes(activeJob.status)) {
		activeJobId = null;
	}

	syncActiveJobsFlag();
}

/**
 * Refresh jobs list from server
 */
export async function refreshJobs(): Promise<void> {
	try {
		const response = await api.GET('/api/v1/jobs');

		if (response.error) {
			throw new Error(response.error.message || 'Failed to refresh jobs');
		}

		if (response.data) {
			applyJobsSnapshot(response.data);
		}
	} catch (error) {
		console.error('Failed to refresh jobs:', error);
	}
}

// Private helper functions

function updateJob(update: Partial<TrackedJob> & { id: string }): void {
	const index = jobs.findIndex((job) => job.id === update.id);
	if (index >= 0) {
		jobs[index] = { ...jobs[index], ...update };
	} else {
		jobs.unshift({
			id: update.id,
			indicator_id: update.indicator_id || 'unknown',
			param_hash: update.param_hash || '',
			status: update.status || 'queued',
			project_id: update.project_id,
			createdAt: update.createdAt || new Date().toISOString(),
			startedAt: update.startedAt ?? null,
			finishedAt: update.finishedAt ?? null,
			error: update.error ?? null,
			outputs: update.outputs ?? {},
			progress: update.progress ?? 0,
			context: update.context ?? null,
			step: update.step,
			message: update.message,
			lastUpdate: update.lastUpdate ?? null,
			events: update.events ?? []
		});
	}

	enforceJobHistoryLimit();
	syncActiveJobsFlag();
}

export function updateJobsList(newJobs: JobResponse[]): void {
	// Create a Map to deduplicate jobs by ID
	// Server jobs take precedence over optimistic jobs
	const jobMap = new Map<string, JobResponse>();

	// First, add server jobs
	newJobs.forEach((job) => jobMap.set(job.id, job));

	// Then add any optimistic jobs that aren't in server response
	jobs.forEach((localJob) => {
		if (!jobMap.has(localJob.id)) {
			jobMap.set(localJob.id, localJob);
		}
	});

	// Convert back to array
	const existingJobs = jobs;
	jobs = Array.from(jobMap.values()).map((job) => {
		const existing = existingJobs.find((localJob) => localJob.id === job.id);
		return {
			...job,
			step: existing?.step,
			message: existing?.message,
			lastUpdate: existing?.lastUpdate,
			events: existing?.events ?? []
		};
	});
	enforceJobHistoryLimit();
	syncActiveJobsFlag();
}

function updateJobStatus(jobId: string, status: string): void {
	const job = jobs.find((j) => j.id === jobId);
	if (job) {
		job.status = status;
		if (['completed', 'failed', 'cancelled'].includes(status)) {
			job.finishedAt = new Date().toISOString();
		}
	}
	syncActiveJobsFlag();
}

function applyJobEvent(event: JobUpdateEventPayload): void {
	const existing = jobs.find((job) => job.id === event.job_id);

	const message =
		event.message && event.message.trim().length > 0
			? event.message
			: existing?.message ?? null;

	const timeline = [...(existing?.events ?? [])];
	if (!timeline.length || timeline[timeline.length - 1]?.timestamp !== event.timestamp) {
		timeline.push(event);
		if (timeline.length > 50) {
			timeline.shift();
		}
	}

	const update: Partial<TrackedJob> & { id: string } = {
		id: event.job_id,
		indicator_id: event.indicator_id ?? existing?.indicator_id ?? 'unknown',
		status: event.status ?? existing?.status ?? 'running',
		progress: typeof event.progress === 'number' ? event.progress : existing?.progress,
		project_id: event.project_id ?? existing?.project_id ?? null,
		step: event.step ?? existing?.step,
		message,
		error: event.error ?? existing?.error ?? null,
		outputs: event.outputs ?? existing?.outputs ?? {},
		startedAt: event.startedAt ?? existing?.startedAt ?? null,
		finishedAt: event.finishedAt ?? existing?.finishedAt ?? null,
		lastUpdate: event.timestamp ?? existing?.lastUpdate ?? null,
		events: timeline
	};

	updateJob(update);
}

function applyJobsSnapshot(snapshot: JobResponse[]): void {
	updateJobsList(snapshot ?? []);
}

function syncActiveJobsFlag(force = false): void {
	const workInFlight = hasActiveJobs || pendingJobRequests > 0 || isBulkOperationRunning;
	jobStreamService.setHasActiveJobs(workInFlight);

	if (force || workInFlight) {
		jobStreamService.ensureConnected(force);
	}

	detachStreamIfIdle(workInFlight);
}

function startJobRequest(): void {
	pendingJobRequests += 1;
	updateLoadingFlag();
}

function endJobRequest(): void {
	pendingJobRequests = Math.max(0, pendingJobRequests - 1);
	updateLoadingFlag();
}

function updateLoadingFlag(): void {
	isLoading = pendingJobRequests > 0 || isBulkOperationRunning;
}

/**
 * Run multiple indicators simultaneously with shared settings and per-indicator parameters
 */
export async function runBulkIndicators(
	indicatorIds: string[],
	sharedSettings: Record<string, unknown>,
	parametersMap?: Record<string, Record<string, unknown>>
): Promise<string[]> {
	if (indicatorIds.length === 0) return [];

	// DON'T reset monitoring - this causes race conditions
	// Instead, we'll subscribe to new jobs incrementally via runJob()

	// Prevent concurrent bulk operations
	if (isBulkOperationRunning) {
		throw new Error('A bulk operation is already running. Please wait for it to complete.');
	}

	isBulkOperationRunning = true;
	updateLoadingFlag();
	error = null;

	try {
		// Run all indicators in parallel
		const jobPromises = indicatorIds.map((indicatorId) =>
			runJob({
				indicatorId,
				parameters: parametersMap?.[indicatorId] || {}, // Use per-indicator parameters if available
				settings: sharedSettings
			})
		);

		const jobIds = await Promise.all(jobPromises);

		// All jobs are now subscribed via runJob() - no need to re-initialize
		// The individual runJob() calls handle subscriptions idempotently

		return jobIds;
	} catch (err) {
		error = err instanceof Error ? err.message : 'Failed to start bulk execution';
		throw err;
	} finally {
		isBulkOperationRunning = false;
	updateLoadingFlag();
	}
}

/**
 * Get aggregate progress information for a bulk operation
 */
export function getBulkProgress(jobIds: string[]) {
	if (jobIds.length === 0) {
		return { completed: 0, total: 0, progress: 0, hasActiveJobs: false };
	}

	const bulkJobs = jobIds
		.map((id) => jobs.find((job) => job.id === id))
		.filter((job): job is TrackedJob => Boolean(job));

	const completed = bulkJobs.filter((job) => job.status === 'completed').length;

	const failed = bulkJobs.filter(
		(job) => job.status === 'failed' || job.status === 'cancelled'
	).length;

	const total = bulkJobs.length;
	const activeJobs = bulkJobs.filter((job) => job.status === 'running' || job.status === 'queued');

	// Calculate weighted progress
	const totalProgress = bulkJobs.reduce((sum, job) => {
		if (job.status === 'completed') return sum + 1;
		if (job.status === 'failed' || job.status === 'cancelled') return sum + 1; // Count as complete for progress
		return sum + (job.progress || 0);
	}, 0);

	const progress = totalProgress / total;

	return {
		completed,
		failed,
		total,
		progress: Math.max(0, Math.min(1, progress)),
		hasActiveJobs: activeJobs.length > 0,
		allComplete: completed + failed === total
	};
}

// Export reactive state accessors (functions to get current state values)
export function getJobs() {
	return jobs;
}

export function getActiveJob() {
	return activeJob;
}

export function getHasActiveJobs() {
	return hasActiveJobs;
}

export function getIsLoading() {
	return isLoading;
}

export function getError() {
	return error;
}

export function getIsBulkOperationRunning() {
	return isBulkOperationRunning;
}

/**
 * Clear the current error state
 */
export function clearError(): void {
	error = null;
}

export function useJobsState() {
	return jobs;
}

export function useActiveJobState() {
	return activeJob;
}

export function useHasActiveJobsState() {
	return hasActiveJobs;
}

export function useIsLoadingState() {
	return isLoading;
}

export function useJobErrorState() {
	return error;
}

export function useBulkRunningState() {
	return isBulkOperationRunning;
}
