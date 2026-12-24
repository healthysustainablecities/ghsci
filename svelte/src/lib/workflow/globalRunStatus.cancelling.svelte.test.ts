import { render } from 'vitest-browser-svelte';
import { expect, test, vi } from 'vitest';
import { page } from 'vitest/browser';
import { QueryClient } from '@tanstack/svelte-query';

vi.mock('$app/navigation', () => ({ goto: vi.fn() }));
// What the server answers between the Cancel press and the worker's end: the
// workflow is `cancelling`, its phase still `running` (up to 30 s).
const part = { status: 'missing', reason_codes: [] };
const analysis = {
	overall_status: 'running',
	reasons: [],
	map_layers: part,
	indicators: part,
	results: part,
	reports: part
};
const workflow = {
	id: 'w1',
	project_id: 'p1',
	status: 'cancelling',
	waiting_reason: null,
	phases: [
		{
			phase_key: 'data_preparation',
			status: 'running',
			freshness: 'missing',
			steps_total: 15,
			steps_done: 3,
			warning_count: 0,
			error: null,
			started_at: '2026-12-24T00:00:00Z',
			completed_at: null
		}
	]
};
vi.mock('#lib/api/client.js', () => ({
	api: {
		GET: vi.fn(async (path: string) => ({
			data: path.endsWith('/workflow-state') ? workflow : analysis,
			error: undefined,
			response: new Response()
		})),
		POST: vi.fn(),
		PUT: vi.fn()
	}
}));

import EditorQueryHarness from '#lib/test/EditorQueryHarness.svelte';
import GlobalRunChipHarness from './GlobalRunChipHarness.svelte';

test('a run the server is stopping reads as cancelling and cannot be cancelled twice', async () => {
	render(EditorQueryHarness, {
		client: new QueryClient(),
		editor: GlobalRunChipHarness
	});
	await expect.element(page.getByText('Cancelling the run').first()).toBeInTheDocument();
	await expect.element(page.getByRole('button', { name: 'Cancel', exact: true })).toBeDisabled();
});
