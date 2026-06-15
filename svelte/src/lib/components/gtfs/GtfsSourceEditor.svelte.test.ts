import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';
import { QueryClient } from '@tanstack/svelte-query';

// Controllable GET (upload profiles, so the dropzone configures itself) + POST
// (the upload, returning a server path).
const { get, post } = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock('$lib/api/client', () => ({
	api: { GET: get, POST: post, PUT: vi.fn().mockResolvedValue({ error: undefined }) }
}));

import Harness from './GtfsEditorTestHarness.svelte';
import { projectStore, type GtfsSource } from '$lib/stores/project.svelte';

const gtfs = () => projectStore.config.sources.gtfs;

function todayYyyymmdd(): string {
	const d = new Date();
	const y = d.getFullYear();
	const m = String(d.getMonth() + 1).padStart(2, '0');
	const day = String(d.getDate()).padStart(2, '0');
	return `${y}${m}${day}`;
}

function seededFeed(over: Partial<GtfsSource> = {}): GtfsSource {
	return {
		loader: 'gtfs_loader',
		preset: null,
		params: { source_path: '/uploads/a.zip' },
		metadata: {
			title: 'TfL',
			attribution: '© TfL',
			license: 'Unknown',
			citations: ['a.zip'],
			short_name: 'a.zip'
		},
		...over
	};
}

beforeEach(() => {
	localStorage.clear();
	get.mockReset();
	post.mockReset();
	get.mockImplementation((path: string) => {
		if (path.endsWith('/uploads/profiles'))
			return Promise.resolve({
				data: { gtfs_zip: { accept: '.zip', max_size_bytes: 1073741824 } },
				error: undefined
			});
		if (path.endsWith('/region'))
			return Promise.resolve({ data: { bbox: [-0.5, 51.4, 0.1, 51.6] }, error: undefined });
		if (path.endsWith('/gtfs-feeds'))
			return Promise.resolve({
				data: {
					provider: 'mobilitydatabase',
					feeds: [
						{
							id: 'tfl',
							provider: 'mobilitydatabase',
							name: 'TfL',
							operator: 'Transport for London',
							location: 'London · GB',
							license: 'CC-BY-4.0',
							download_url: 'https://x/tfl/latest.zip'
						}
					]
				},
				error: undefined
			});
		return Promise.resolve({ data: undefined, error: undefined });
	});
	post.mockResolvedValue({
		data: { path: '/uploads/x.zip', filename: 'tfl-gtfs.zip', size_bytes: 4 },
		error: undefined
	});
	projectStore.id = 'p-test';
	// A configured (draft) region so fetch mode can derive a bbox without an apply.
	projectStore.config.region = { kind: 'bounds', bbox: [-0.5, 51.4, 0.1, 51.6] };
	// GTFS is optional — a project starts with no feeds (and must stay valid).
	projectStore.config.sources.gtfs = [];
});

function mount() {
	return render(Harness, { client: new QueryClient() });
}

test('GTFS starts empty and valid (no feeds, no blank entry)', () => {
	mount();
	expect(gtfs()).toEqual([]);
});

test('uploading a feed appends a COMPLETE entry — non-empty provenance, so the draft validates', async () => {
	const screen = mount();
	expect(gtfs()).toEqual([]);
	await screen.getByLabelText(/representative service date/i).fill('2024-05-15');
	// Drive the dropzone's hidden file input (the upload network call is mocked).
	const input = document.querySelector('input[type="file"]') as HTMLInputElement;
	const file = new File([new Uint8Array([80, 75, 3, 4])], 'tfl-gtfs.zip', {
		type: 'application/zip'
	});
	Object.defineProperty(input, 'files', { value: [file], configurable: true });
	input.dispatchEvent(new Event('change', { bubbles: true }));

	await expect.poll(() => gtfs()?.length).toBe(1);
	const f = gtfs()![0];
	expect(f.params.source_path).toBe('/uploads/x.zip');
	expect(f.params.representative_date).toBe('20240515');
	// The bug fix: every required metadata field is non-empty so SourceSelection
	// validates and the Explore map is not blocked.
	expect(f.metadata.title).toBeTruthy();
	expect(f.metadata.attribution).toBeTruthy();
	expect(f.metadata.license).toBeTruthy();
	expect(f.metadata.citations.length).toBeGreaterThan(0);
});

test('uploading a feed without editing the date uses today as the default', async () => {
	mount();
	const input = document.querySelector('input[type="file"]') as HTMLInputElement;
	const file = new File([new Uint8Array([80, 75, 3, 4])], 'tfl-gtfs.zip', {
		type: 'application/zip'
	});
	Object.defineProperty(input, 'files', { value: [file], configurable: true });
	input.dispatchEvent(new Event('change', { bubbles: true }));

	await expect.poll(() => gtfs()?.length).toBe(1);
	expect(gtfs()![0].params.representative_date).toBe(todayYyyymmdd());
});

test('editing provenance updates the feed metadata', async () => {
	projectStore.config.sources.gtfs = [seededFeed()];
	const screen = mount();
	await screen.getByLabelText('Feed name').fill('London');
	await expect.poll(() => gtfs()?.[0]?.metadata.title).toBe('London');
});

test('the shared service date writes YYYYMMDD into every feed', async () => {
	projectStore.config.sources.gtfs = [
		seededFeed({ metadata: { ...seededFeed().metadata, short_name: 'a.zip' } }),
		seededFeed({ params: { source_path: '/uploads/b.zip' } })
	];
	const screen = mount();
	await screen.getByLabelText(/representative service date/i).fill('2024-05-15');
	await expect.poll(() => gtfs()?.[0]?.params.representative_date).toBe('20240515');
	expect(gtfs()![1].params.representative_date).toBe('20240515');
});

test('Remove deletes the feed', async () => {
	projectStore.config.sources.gtfs = [seededFeed()];
	const screen = mount();
	await screen.getByRole('button', { name: /remove feed/i }).click();
	await expect.poll(() => gtfs()?.length).toBe(0);
});

test('Fetch mode lists region feeds; Add writes a complete fetch entry', async () => {
	const screen = mount();
	await screen.getByLabelText(/representative service date/i).fill('2024-05-15');
	await screen.getByRole('combobox', { name: 'Source' }).selectOptions('fetch');
	// The region bbox resolves and the discovery endpoint returns a candidate.
	await expect.element(screen.getByText('TfL')).toBeInTheDocument();
	await screen.getByRole('button', { name: /^add$/i }).click();
	await expect.poll(() => gtfs()?.length).toBe(1);
	const f = gtfs()![0];
	expect(f.params.fetch).toMatchObject({
		provider: 'mobilitydatabase',
		feed_id: 'tfl',
		download_url: 'https://x/tfl/latest.zip'
	});
	expect(f.params.representative_date).toBe('20240515');
	// Complete provenance from the candidate → the draft validates.
	expect(f.metadata.title).toBe('TfL');
	expect(f.metadata.attribution).toBeTruthy();
	expect(f.metadata.license).toBeTruthy();
	expect(f.metadata.citations.length).toBeGreaterThan(0);
});
