// How far one street address is from what the city profile counts
// (`POST …/address-lookup`). A plain call, not a cached query or mutation: the address
// is someone's own, so it goes in the body and stays in no key, cache or URL.
import { api } from '#lib/api/client.js';
import type { components } from '#lib/api/schema.js';
import { unwrap } from '#lib/api/submit.js';

export type AddressLookupResponse = components['schemas']['AddressLookupResponse'];

export async function lookupAddress(
	projectId: string,
	address: string,
	signal?: AbortSignal
): Promise<AddressLookupResponse> {
	return unwrap(
		await api.POST('/api/v1/projects/{project_id}/address-lookup', {
			params: { path: { project_id: projectId } },
			body: { address },
			signal
		})
	);
}
