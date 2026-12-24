// The dropzone shows why it refused a file; the field must not say it again.
import { render } from 'vitest-browser-svelte';
import { expect, test, vi } from 'vitest';
import { QueryClient } from '@tanstack/svelte-query';
import type { Component } from 'svelte';

vi.mock('#lib/api/client.js', () => ({
	api: {
		GET: vi.fn().mockResolvedValue({
			data: { region_boundary: { accept: '.geojson,.gpkg', max_size_bytes: 1000 } },
			error: undefined,
			response: { status: 200 }
		})
	}
}));
import Harness from '#lib/test/EditorQueryHarness.svelte';
import FileUploadField from './FileUploadField.svelte';

test('a refused file is explained once', async () => {
	const screen = await render(Harness, {
		props: {
			editor: FileUploadField as Component,
			client: new QueryClient(),
			props: { kind: 'region_boundary', onuploaded: vi.fn() }
		}
	});
	await vi.waitFor(() =>
		expect((document.querySelector('input[type=file]') as HTMLInputElement).accept).toContain(
			'.geojson'
		)
	);
	const input = document.querySelector('input[type=file]') as HTMLInputElement;
	const dt = new DataTransfer();
	dt.items.add(new File(['x'], 'boundary.txt'));
	input.files = dt.files;
	input.dispatchEvent(new Event('change', { bubbles: true }));
	await expect.element(screen.getByRole('alert').first()).toBeVisible();
	expect(
		screen
			.getByRole('alert')
			.elements()
			.map((e) => e.textContent)
	).toHaveLength(1);
});
