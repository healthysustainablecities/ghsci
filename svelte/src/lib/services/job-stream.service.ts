import { api } from '$lib/api/client';
import type { components } from '$lib/types/api';
import { monitoringLogger } from '$lib/utils/monitoring-logger';
import { writable, type Readable } from 'svelte/store';

type JobResponse = components['schemas']['JobResponse'];

type JobUpdateEvent = components['schemas']['JobUpdateEvent'];

export type JobStreamStatus = 'idle' | 'connecting' | 'connected' | 'error';

export type JobStreamMessage =
	| { type: 'event'; payload: JobUpdateEvent }
	| { type: 'snapshot'; payload: JobResponse[] }
	| { type: 'error'; payload: Error };

export type JobStreamSubscriber = (message: JobStreamMessage) => void;

const WATCHDOG_TIMEOUT = 30_000;

function buildStreamUrl(): string {
	const base =
		typeof window === 'undefined'
			? ''
			: (import.meta.env.VITE_API_BASE_URL ?? window.location.origin).replace(/\/$/, '');
	return `${base}/api/v1/sse/jobs/stream?job_id=all`;
}

class JobStreamService {
	private eventSource: EventSource | null = null;
	private statusStore = writable<JobStreamStatus>('idle');
	private subscribers = new Set<JobStreamSubscriber>();
	private hasActiveJobs = false;
	private watchdogTimer: ReturnType<typeof setTimeout> | null = null;
	private isConnecting = false;

	get status(): Readable<JobStreamStatus> {
		return this.statusStore;
	}

	setHasActiveJobs(active: boolean): void {
		this.hasActiveJobs = active;
		if (!active) {
			this.maybeDisconnect();
		}
	}

	subscribe(handler: JobStreamSubscriber): () => void {
		this.subscribers.add(handler);
		this.ensureConnected();

		return () => {
			this.subscribers.delete(handler);
			this.maybeDisconnect();
		};
	}

	subscribeJob(jobId: string, handler: (event: JobUpdateEvent) => void): () => void {
		return this.subscribe((message) => {
			if (message.type === 'event' && message.payload.job_id === jobId) {
				handler(message.payload);
			}
		});
	}

	async ensureConnected(force = false): Promise<void> {
		if (this.eventSource || this.isConnecting) {
			return;
		}

		if (typeof window === 'undefined') {
			return;
		}

		if (!force && !this.hasListeners()) {
			return;
		}

		this.isConnecting = true;
		this.statusStore.set('connecting');

		try {
			const streamUrl = buildStreamUrl();
			const source = new EventSource(streamUrl, { withCredentials: true });
			this.eventSource = source;

			source.onopen = () => {
				monitoringLogger.info('SSE connection established');
				this.statusStore.set('connected');
				this.resetWatchdog();
			};

			source.onmessage = (event) => {
				this.resetWatchdog();

				try {
					const payload: JobUpdateEvent = JSON.parse(event.data);
					this.dispatch({ type: 'event', payload });
				} catch (err) {
					monitoringLogger.error('Failed to parse SSE payload', err);
				}
			};

			source.onerror = (err) => {
				monitoringLogger.warn('SSE error encountered', err);
				this.statusStore.set('error');
			};
		} catch (error) {
			monitoringLogger.error('Failed to initialize SSE connection', error);
			this.statusStore.set('error');
		} finally {
			this.isConnecting = false;
		}
	}

	disconnect(): void {
		if (this.eventSource) {
			monitoringLogger.info('Closing SSE connection');
			this.eventSource.close();
			this.eventSource = null;
		}
		this.clearWatchdog();
		this.statusStore.set('idle');
	}

	private hasListeners(): boolean {
		return this.subscribers.size > 0;
	}

	private maybeDisconnect(): void {
		if (!this.hasListeners() && !this.hasActiveJobs) {
			this.disconnect();
		}
	}

	private dispatch(message: JobStreamMessage): void {
		this.subscribers.forEach((subscriber) => {
			try {
				subscriber(message);
			} catch (error) {
				monitoringLogger.error('Job stream subscriber error', error);
			}
		});
	}

	private resetWatchdog(): void {
		if (this.watchdogTimer) {
			clearTimeout(this.watchdogTimer);
		}

		if (!this.hasListeners()) {
			return;
		}

		this.watchdogTimer = setTimeout(() => this.handleWatchdogTimeout(), WATCHDOG_TIMEOUT);
	}

	private clearWatchdog(): void {
		if (this.watchdogTimer) {
			clearTimeout(this.watchdogTimer);
			this.watchdogTimer = null;
		}
	}

	private async handleWatchdogTimeout(): Promise<void> {
		this.watchdogTimer = null;

		if (!this.hasListeners()) {
			this.disconnect();
			return;
		}

		if (!this.hasActiveJobs) {
			this.disconnect();
			return;
		}

		try {
			monitoringLogger.warn('SSE watchdog triggered — falling back to /api/v1/jobs');
			const snapshot = await this.fetchJobsSnapshot();
			this.dispatch({ type: 'snapshot', payload: snapshot });
		} catch (error) {
			monitoringLogger.error('Watchdog snapshot fetch failed', error);
			this.dispatch({
				type: 'error',
				payload: error instanceof Error ? error : new Error('Unknown snapshot error')
			});
		} finally {
			this.resetWatchdog();
		}
	}

	private async fetchJobsSnapshot(): Promise<JobResponse[]> {
		const response = await api.GET('/api/v1/jobs');
		return response.data ?? [];
	}
}

export const jobStreamService = new JobStreamService();
