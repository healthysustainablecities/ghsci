import { render } from 'vitest-browser-svelte';
import { expect, test, vi } from 'vitest';
import FileDropzone from './FileDropzone.svelte';

function selectFile(file: File): void {
	const input = document.querySelector('input[type=file]') as HTMLInputElement;
	const dt = new DataTransfer();
	dt.items.add(file);
	input.files = dt.files;
	input.dispatchEvent(new Event('change', { bubbles: true }));
}

test('emits the file when type + size are valid', async () => {
	const onselect = vi.fn();
	await render(FileDropzone, { accept: '.geojson', onselect });
	selectFile(new File(['{}'], 'boundary.geojson'));
	expect(onselect).toHaveBeenCalledTimes(1);
	expect((onselect.mock.calls[0][0] as File).name).toBe('boundary.geojson');
});

test('rejects a disallowed extension and shows an error', async () => {
	const onselect = vi.fn();
	const onreject = vi.fn();
	const screen = await render(FileDropzone, { accept: '.geojson,.gpkg', onselect, onreject });
	selectFile(new File(['x'], 'boundary.txt'));
	expect(onselect).not.toHaveBeenCalled();
	expect(onreject).toHaveBeenCalledTimes(1);
	await expect.element(screen.getByRole('alert')).toBeInTheDocument();
});

test('rejects a file over the size limit', async () => {
	const onselect = vi.fn();
	const onreject = vi.fn();
	await render(FileDropzone, { accept: '.geojson', maxSizeBytes: 10, onselect, onreject });
	selectFile(new File(['x'.repeat(50)], 'big.geojson'));
	expect(onselect).not.toHaveBeenCalled();
	expect(onreject).toHaveBeenCalledTimes(1);
});
