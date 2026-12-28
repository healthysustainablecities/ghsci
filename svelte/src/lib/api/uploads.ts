import { applyAuthStatus } from '#lib/api/client.js';
import { ApiProblemError } from '#lib/api/submit.js';
import * as m from '#lib/paraglide/messages.js';
import { getLocale } from '#lib/paraglide/runtime.js';
import type { components } from './schema';

// Upload-profile kinds (mirror of the backend registry; the *constraints* for
// each kind come from the server via `uploadProfilesQuery`, so only the names
// live here).
export type UploadKind =
	'region_boundary' | 'osm_pbf' | 'population_raster' | 'gtfs_zip' | 'report_image';

export type UploadResult = components['schemas']['UploadResponse'];

/** Upload a file under a server-enforced profile. By XMLHttpRequest: fetch cannot say how
 *  much of the file has left. */
export function uploadFile(
	file: File,
	kind: UploadKind,
	{ onprogress, signal }: { onprogress?: (share: number) => void; signal?: AbortSignal } = {}
): Promise<UploadResult> {
	const url = `/api/v1/uploads?kind=${kind}`;
	const body = new FormData();
	body.append('file', file);
	return new Promise((resolve, reject) => {
		const request = new XMLHttpRequest();
		request.responseType = 'json';
		request.upload.onprogress = ({ loaded, total }) => onprogress?.(total ? loaded / total : 0);
		request.onload = () => {
			applyAuthStatus(request.status, url);
			if (request.status < 300 && request.response) resolve(request.response as UploadResult);
			else
				reject(
					new ApiProblemError(request.response ?? undefined, request.status, m.upload_failed())
				);
		};
		request.onerror = () => reject(new Error(m.upload_failed()));
		request.onabort = () => reject(new DOMException('', 'AbortError'));
		signal?.addEventListener('abort', () => request.abort());
		request.open('POST', url);
		request.setRequestHeader('Accept-Language', getLocale());
		request.send(body);
	});
}
