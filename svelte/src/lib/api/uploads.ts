import { api } from '$lib/api/client';
import { problemMessage } from '$lib/api/submit';

// Upload-profile kinds (mirror of the backend registry; the *constraints* for
// each kind come from the server via `uploadProfilesQuery`, so only the names
// live here).
export type UploadKind = 'region_boundary' | 'osm_pbf' | 'population_raster' | 'gtfs_zip';

export interface UploadResult {
	path: string;
	filename: string;
	size_bytes: number;
	kind: string;
}

/** Upload a file under a server-enforced profile and return its server path.
 *  Multipart via the typed client; the browser streams the body. */
export async function uploadFile(file: File, kind: UploadKind): Promise<UploadResult> {
	const body = new FormData();
	body.append('file', file);
	const { data, error } = await api.POST('/api/v1/uploads', {
		params: { query: { kind } },
		body: body as never
	});
	if (error || !data) throw new Error(problemMessage(error));
	return data as UploadResult;
}
