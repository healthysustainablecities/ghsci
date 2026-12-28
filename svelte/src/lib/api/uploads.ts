import { api } from '#lib/api/client.js';
import { unwrap } from '#lib/api/submit.js';

// Upload-profile kinds (mirror of the backend registry; the *constraints* for
// each kind come from the server via `uploadProfilesQuery`, so only the names
// live here).
export type UploadKind =
	'region_boundary' | 'osm_pbf' | 'population_raster' | 'gtfs_zip' | 'report_image';

/** Upload a file under a server-enforced profile and return its server path.
 *  Multipart via the typed client; the browser streams the body. */
export async function uploadFile(file: File, kind: UploadKind) {
	const body = new FormData();
	body.append('file', file);
	return unwrap(
		await api.POST('/api/v1/uploads', {
			params: { query: { kind } },
			body: body as never
		})
	);
}
