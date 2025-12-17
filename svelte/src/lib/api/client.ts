import type { paths } from '$lib/types/api'; // generated types
import createClient from 'openapi-fetch';

export const api = createClient<paths>({
	baseUrl: import.meta.env.VITE_API_BASE_URL ?? 'http://localhost:8000',
	headers: {
		'Content-Type': 'application/json'
	}
});
