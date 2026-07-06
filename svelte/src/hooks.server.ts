import type { Handle } from '@sveltejs/kit';
import { env } from '$env/dynamic/private';
import { Agent } from 'undici';

// Single-origin proxy (Backend-for-Frontend): forward /api/* to the FastAPI
// process so the browser only ever talks to this server (no CORS, no separate
// reverse proxy locally). Mirrors the Vite dev proxy (vite.config.ts).
//
// API_INTERNAL_URL is a *web* var (bare name — NOT the backend's GHSCI_ prefix,
// which would collide with DeploymentConfig). Defaults to the local API.
const API_BASE = env.API_INTERNAL_URL ?? 'http://127.0.0.1:8000';

// undici (Node's fetch) defaults to a 300s headers/body timeout. That would sever
// long-lived SSE run-progress streams (a ~15-min apply) and slow large uploads that
// pass through this proxy. A dispatcher with the timeouts disabled keeps them alive.
const dispatcher = new Agent({ headersTimeout: 0, bodyTimeout: 0 });

export const handle: Handle = async ({ event, resolve }) => {
	if (event.url.pathname.startsWith('/api/')) {
		const target = API_BASE + event.url.pathname + event.url.search;
		const bodyless = event.request.method === 'GET' || event.request.method === 'HEAD';
		const init: RequestInit & { duplex?: 'half'; dispatcher?: unknown } = {
			method: event.request.method,
			headers: event.request.headers,
			body: bodyless ? undefined : event.request.body,
			duplex: 'half', // required by undici when streaming a request body
			dispatcher // disable undici's 300s proxy timeout (SSE + large uploads)
		};
		return fetch(target, init);
	}
	return resolve(event);
};
