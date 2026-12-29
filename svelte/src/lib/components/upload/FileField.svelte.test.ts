import { QueryClient } from '@tanstack/svelte-query';
import type { Component } from 'svelte';
import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';

vi.mock('#lib/api/client.js', () => ({
	api: {
		GET: vi.fn().mockResolvedValue({
			data: { region_boundary: { accept: '.geojson,.gpkg', max_size_bytes: 1000 } },
			response: { status: 200 }
		})
	}
}));
const { uploadFile } = vi.hoisted(() => ({ uploadFile: vi.fn() }));
vi.mock('#lib/api/uploads.js', () => ({ uploadFile }));

import Harness from '#lib/test/EditorQueryHarness.svelte';
import FileField from './FileField.svelte';

const onfile = vi.fn();
const onremove = vi.fn();
beforeEach(() => vi.clearAllMocks());

async function open(props: Record<string, unknown> = {}) {
	const screen = await render(Harness, {
		props: {
			editor: FileField as unknown as Component,
			client: new QueryClient(),
			props: { kind: 'region_boundary', stored: null, onfile, onremove, ...props }
		}
	});
	const input = () => document.querySelector('input[type=file]') as HTMLInputElement;
	await vi.waitFor(() => expect(input().accept).toContain('.geojson'));
	return { screen, choose: (name = 'new.geojson') => chooseIn(input(), name) };
}

function chooseIn(input: HTMLInputElement, name: string): void {
	const files = new DataTransfer();
	files.items.add(new File(['x'], name));
	input.files = files.files;
	input.dispatchEvent(new Event('change', { bubbles: true }));
}

const stored = { filename: 'old.geojson', sizeBytes: 2048 };

test('a refused file is explained once, and sent nowhere', async () => {
	const { screen, choose } = await open();
	choose('boundary.txt');
	await expect.element(screen.getByText(/Unsupported file type/)).toBeVisible();
	expect(screen.getByRole('alert').elements()).toHaveLength(1);
	expect(uploadFile).not.toHaveBeenCalled();
});

test('a file shows how far it is, then goes to the page', async () => {
	let arrive!: (result: unknown) => void;
	uploadFile.mockImplementation((_file, _kind, { onprogress }) => {
		onprogress(0.4);
		return new Promise((resolve) => (arrive = resolve));
	});
	const { screen, choose } = await open();
	choose();
	await expect
		.element(screen.getByRole('progressbar', { name: 'Uploading new.geojson' }))
		.toHaveAttribute('aria-valuenow', '40');
	arrive({ path: 'x/1', filename: 'new.geojson', size_bytes: 9 });
	await vi.waitFor(() =>
		expect(onfile).toHaveBeenCalledWith({ path: 'x/1', filename: 'new.geojson', sizeBytes: 9 })
	);
});

test('a cancelled upload leaves the stored file', async () => {
	uploadFile.mockImplementation(
		(_file, _kind, { signal }) =>
			new Promise((_, reject) =>
				signal.addEventListener('abort', () => reject(new DOMException('', 'AbortError')))
			)
	);
	const { screen, choose } = await open({ stored });
	choose();
	await screen.getByRole('button', { name: 'Cancel' }).click();
	await expect.element(screen.getByText('old.geojson')).toBeVisible();
	await expect.element(screen.getByRole('alert')).not.toBeInTheDocument();
	expect(onfile).not.toHaveBeenCalled();
	expect(onremove).not.toHaveBeenCalled();
});

test('a failed upload says why and which file is still used', async () => {
	uploadFile.mockRejectedValue(new Error('No space left.'));
	const { screen, choose } = await open({ stored });
	choose();
	await expect
		.element(screen.getByRole('alert'))
		.toHaveTextContent('No space left. Still using old.geojson.');
	expect(onfile).not.toHaveBeenCalled();
});

test('a file the page cannot use is not taken', async () => {
	uploadFile.mockResolvedValue({ path: 'x/1', filename: 'new.geojson', size_bytes: 9 });
	const { screen, choose } = await open({ check: () => 'Wrong cells.' });
	choose();
	await expect.element(screen.getByRole('alert')).toHaveTextContent('Wrong cells.');
	expect(onfile).not.toHaveBeenCalled();
});

test('removing sends nothing', async () => {
	const { screen } = await open({ stored });
	await screen.getByRole('button', { name: 'Remove' }).click();
	expect(onremove).toHaveBeenCalledOnce();
	expect(uploadFile).not.toHaveBeenCalled();
});

test('the keyboard stays where the button it pressed was', async () => {
	uploadFile.mockImplementation(
		(_file, _kind, { signal }) =>
			new Promise((_, reject) =>
				signal.addEventListener('abort', () => reject(new DOMException('', 'AbortError')))
			)
	);
	const { screen, choose } = await open({ stored, id: 'file' });
	(document.activeElement as HTMLElement | null)?.blur();
	choose();
	const cancel = screen.getByRole('button', { name: 'Cancel' });
	await expect.element(cancel).toHaveFocus();
	await cancel.click();
	await expect.element(screen.getByRole('button', { name: 'Replace old.geojson' })).toHaveFocus();
});

test('a file dropped while another is sent is not opened by the browser, nor sent', async () => {
	uploadFile.mockImplementation(() => new Promise(() => {}));
	const { screen, choose } = await open();
	choose();
	const cancel = screen.getByRole('button', { name: 'Cancel' });
	await expect.element(cancel).toBeVisible();
	const drop = new DragEvent('drop', { bubbles: true, cancelable: true });
	cancel.element().dispatchEvent(drop);
	expect(drop.defaultPrevented).toBe(true);
	expect(uploadFile).toHaveBeenCalledTimes(1);
});
