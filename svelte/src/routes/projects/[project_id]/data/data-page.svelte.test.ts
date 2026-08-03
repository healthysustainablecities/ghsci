import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';
import { QueryClient } from '@tanstack/svelte-query';

const { get } = vi.hoisted(() => ({ get: vi.fn() }));
vi.mock('$lib/api/client', () => ({
	api: { GET: get, POST: vi.fn(), PUT: vi.fn().mockResolvedValue({ error: undefined }) }
}));
vi.mock('$app/navigation', () => ({ goto: vi.fn() }));

import Harness from './DataPageTestHarness.svelte';
import { formatBytes } from '$lib/utils';
import { projectStore } from '$lib/stores/project.svelte';

const sampleItem = {
	id: 'a1',
	zone: 'raw',
	file_name: 'es_2024_clip.tif',
	storage_uri: '/cache/population/es_2024_clip.tif',
	format: 'geotiff',
	sha256: 'ab'.repeat(32),
	size_bytes: 12345678,
	retrieved_at: '2026-06-12T10:00:00Z',
	provider: 'worldpop',
	title: 'WorldPop 100m',
	license: 'CC-BY-4.0',
	attribution: 'WorldPop',
	source_slot: 'population',
	ingestion_run_id: 'r1',
	metadata: {}
};

beforeEach(() => {
	get.mockReset();
	projectStore.id = 'p1';
	projectStore.config = { ...projectStore.config, name: 'Test City' };
});

test('renders the inventory with provenance columns', async () => {
	get.mockResolvedValue({ data: { items: [sampleItem] }, error: undefined });
	const screen = render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByText('WorldPop 100m')).toBeInTheDocument();
	await expect.element(screen.getByText('es_2024_clip.tif')).toBeInTheDocument();
	await expect.element(screen.getByText('CC-BY-4.0')).toBeInTheDocument();
	await expect.element(screen.getByText('11.8 MB')).toBeInTheDocument();
	expect(get.mock.calls[0][0]).toBe('/api/v1/projects/{project_id}/assets');
});

test('empty inventory points to the Analysis workflow', async () => {
	get.mockResolvedValue({ data: { items: [] }, error: undefined });
	const screen = render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByText(/nothing ingested yet/i)).toBeInTheDocument();
	await expect
		.element(screen.getByRole('link', { name: 'Analysis' }))
		.toHaveAttribute('href', '/projects/p1/analysis');
	expect(screen.getByRole('button', { name: /refresh sources/i }).query()).toBeNull();
});

test('formatBytes humanizes sizes', () => {
	expect(formatBytes(null)).toBe('—');
	expect(formatBytes(512)).toBe('512 B');
	expect(formatBytes(2048)).toBe('2.0 KB');
	expect(formatBytes(12345678)).toBe('11.8 MB');
});
