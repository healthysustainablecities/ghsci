import type { StoredFile, UploadedFile } from '#lib/components/ui/file-dropzone/index.js';
import type { FileNames } from '#lib/stores/project/types.js';

export const namesOf = ({ filename, sizeBytes }: UploadedFile): Required<FileNames> => ({
	original_filename: filename,
	size_bytes: sizeBytes
});

/** The file at `path`, for its field; null with none. */
export const storedFile = (
	path: string | null | undefined,
	names: FileNames | null | undefined
): StoredFile | null =>
	path
		? {
				filename: names?.original_filename ?? path.split('/').pop() ?? path,
				sizeBytes: names?.size_bytes
			}
		: null;
