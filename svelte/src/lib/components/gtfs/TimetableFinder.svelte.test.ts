// The timetable list asks the server, which reads the SAVED draft's study area,
// only once the draft is saved (the review of 2026-10-15, item o).
import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';
import { QueryClient } from '@tanstack/svelte-query';

const { get } = vi.hoisted(() => ({ get: vi.fn() }));
vi.mock('#lib/api/client.js', () => ({
	api: { GET: get, POST: vi.fn(), PUT: vi.fn().mockResolvedValue({ error: undefined }) }
}));
vi.mock('#lib/components/widgets/MapPreview.svelte', async () => ({
	default: (await import('#lib/test/MapPreviewStub.svelte')).default
}));

import Harness from '#lib/test/EditorQueryHarness.svelte';
import TimetableSettings from './TimetableSettings.svelte';
import { projectStore } from '#lib/stores/project.svelte.js';

beforeEach(() => {
	get.mockReset();
	get.mockImplementation(async (path: string) =>
		path.endsWith('/gtfs/candidates')
			? { data: { area_bbox: [9, 45, 9.3, 45.6], feeds: [], wide: [] } }
			: { data: undefined }
	);
	projectStore.id = 'p-test';
	projectStore.config.region = { kind: 'bounds', bbox: [9.04, 45.39, 9.28, 45.54] };
	projectStore.config.sources.gtfs = [];
});

const asked = () => get.mock.calls.filter(([path]) => path.endsWith('/gtfs/candidates')).length;

test('the list is asked for once the draft holding the study area is saved', async () => {
	projectStore.syncStatus = 'saving';
	await render(Harness, { editor: TimetableSettings, client: new QueryClient() });
	await new Promise((r) => setTimeout(r, 300));
	expect(asked()).toBe(0);

	projectStore.syncStatus = 'synced';
	await vi.waitFor(() => expect(asked()).toBe(1));
});
