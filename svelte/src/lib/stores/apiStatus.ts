import { api } from '$lib/api/client';
import { writable } from 'svelte/store';

export interface ApiStatusState {
	online: boolean;
	lastChecked: number | null;
	error: string | null;
}

const DEFAULT_STATE: ApiStatusState = {
	online: false,
	lastChecked: null,
	error: null
};

function createApiStatusStore(pollMs = 10000) {
	const { subscribe, set, update } = writable<ApiStatusState>(DEFAULT_STATE);
	let intervalId: ReturnType<typeof setInterval> | null = null;
	let isPolling = false;

	async function checkOnce(): Promise<void> {
		try {
			const res = await api.GET('/api/v1/status');
			if (res.data) {
				set({
					online: true,
					lastChecked: Date.now(),
					error: null
				});
			} else {
				const errMsg =
					typeof (res as any).error?.message === 'string'
						? (res as any).error.message
						: 'Unknown API error';
				set({
					online: false,
					lastChecked: Date.now(),
					error: errMsg
				});
			}
		} catch (e) {
			const msg = e instanceof Error ? e.message : 'Network error';
			set({
				online: false,
				lastChecked: Date.now(),
				error: msg
			});
		}
	}

	function start(): void {
		if (isPolling || typeof window === 'undefined') return;
		isPolling = true;
		checkOnce();
		intervalId = setInterval(checkOnce, pollMs);
	}

	function stop(): void {
		if (!isPolling) return;
		isPolling = false;
		if (intervalId) {
			clearInterval(intervalId);
			intervalId = null;
		}
	}

	return { subscribe, start, stop, checkOnce, set, update };
}

export const apiStatus = createApiStatusStore();
