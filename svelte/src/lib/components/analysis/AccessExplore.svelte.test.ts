// The access card's method: every figure is the endpoint's, the server's
// `exploratory` is shown as it says, a project not recomputed asks for a run, and
// a methodology without views gives its reason instead of the controls.
import { page } from 'vitest/browser';
import { render } from 'vitest-browser-svelte';
import { expect, test, vi } from 'vitest';
import type { AccessView, AccessViewQuery } from '#lib/api/access.js';

const mocks = vi.hoisted(() => ({
	answer: (_q: AccessViewQuery): AccessView | null => null,
	queries: [] as AccessViewQuery[]
}));

vi.mock('#lib/api/access.js', () => ({
	fetchAccessView: async (_p: string, _k: string, q: AccessViewQuery) => {
		mocks.queries.push(q);
		return mocks.answer(q);
	}
}));

import AccessExplore from './AccessExplore.svelte';

const view = (over: Partial<AccessView> = {}): AccessView => ({
	key: 'bar',
	unit: 'region',
	published: { threshold_m: 500, scoring: 'binary', slope: null, statistic: 'share_within' },
	exploratory: false,
	views_available: true,
	reason: null,
	horizon_m: 1500,
	area_files: [],
	groups: [{ feature_id: 'f1', name: 'Las Palmas', value: 62.5 }],
	...over
});

test('published: the stored figure with the basis note, no exploratory tag', async () => {
	mocks.answer = () => view();
	render(AccessExplore, {
		projectId: 'p',
		accessKey: 'bar',
		basisNote: 'Per person.',
		onThreshold: () => {}
	});
	await expect.element(page.getByText('62.5 %')).toBeVisible();
	await expect.element(page.getByText('Per person.')).toBeVisible();
	await expect.element(page.getByText('Exploratory')).not.toBeInTheDocument();
	expect(mocks.queries.at(-1)).toEqual({ unit: 'region' });
});

test('explore: asks at the published threshold, then tags what the server calls exploratory', async () => {
	mocks.queries = [];
	mocks.answer = (q) =>
		q.statistic === 'median_distance'
			? view({ exploratory: true, groups: [{ feature_id: 'f1', name: 'Las Palmas', value: null }] })
			: view();
	const thresholds: (number | null)[] = [];
	render(AccessExplore, {
		projectId: 'p',
		accessKey: 'bar',
		onThreshold: (t: number | null) => thresholds.push(t)
	});
	await page.getByRole('radio', { name: 'Explore' }).click();
	await expect.element(page.getByText('Walking distance: 500 m').first()).toBeVisible();
	await expect.element(page.getByText('Zoom in to apply the threshold on the map.')).toBeVisible();
	expect(thresholds.at(-1)).toBe(500);
	await page.getByRole('combobox', { name: 'Figure' }).selectOptions('median_distance');
	await expect.element(page.getByText('more than 1,500 m')).toBeVisible();
	await expect.element(page.getByText('Exploratory')).toBeVisible();
	expect(mocks.queries.at(-1)).toEqual({
		unit: 'region',
		statistic: 'median_distance',
		threshold_m: 500,
		scoring: 'binary'
	});
});

test('not recomputed since the change: run the analysis, not an error', async () => {
	mocks.answer = () => null;
	render(AccessExplore, { projectId: 'p', accessKey: 'bar', onThreshold: () => {} });
	await expect.element(page.getByText('Run the analysis to explore this access.')).toBeVisible();
});

test('no views under this methodology: the reason instead of the method switch', async () => {
	mocks.answer = () => view({ views_available: false, reason: 'Not under this method.' });
	render(AccessExplore, { projectId: 'p', accessKey: 'bar', onThreshold: () => {} });
	await expect.element(page.getByText('Not under this method.')).toBeVisible();
	await expect.element(page.getByRole('radio', { name: 'Explore' })).not.toBeInTheDocument();
});

test('an area file: its unit and the note that its figures depend on the file', async () => {
	mocks.answer = (q) =>
		view({
			unit: q.unit ?? 'region',
			exploratory: q.unit !== 'region',
			area_files: [{ source_id: 's1', name: 'districts.gpkg' }],
			groups:
				q.unit === 'region'
					? [{ feature_id: 'f1', name: 'Las Palmas', value: 62.5 }]
					: [{ feature_id: 'a1', name: 'Centro', value: 80 }]
		});
	render(AccessExplore, { projectId: 'p', accessKey: 'bar', onThreshold: () => {} });
	await page.getByRole('radio', { name: 'Explore' }).click();
	await page.getByRole('combobox', { name: 'For' }).selectOptions('area:s1');
	await expect.element(page.getByText('Centro')).toBeVisible();
	await expect
		.element(page.getByText('Area figures depend on where the uploaded file draws its boundaries.'))
		.toBeVisible();
});

test('a 409 in Explore keeps the controls, and Published brings the figures back', async () => {
	mocks.answer = (q) => (q.statistic === 'median_distance' ? null : view());
	const thresholds: (number | null)[] = [];
	render(AccessExplore, {
		projectId: 'p',
		accessKey: 'bar',
		onThreshold: (t: number | null) => thresholds.push(t)
	});
	await page.getByRole('radio', { name: 'Explore' }).click();
	await page.getByRole('combobox', { name: 'Figure' }).selectOptions('median_distance');
	await expect.element(page.getByText('Run the analysis to explore this access.')).toBeVisible();
	await expect.element(page.getByRole('combobox', { name: 'Figure' })).toBeVisible();
	await expect.element(page.getByText('62.5 %')).not.toBeInTheDocument();
	await page.getByRole('radio', { name: 'Published' }).click();
	await expect.element(page.getByText('62.5 %')).toBeVisible();
	await expect
		.element(page.getByText('Run the analysis to explore this access.'))
		.not.toBeInTheDocument();
	expect(thresholds.at(-1)).toBeNull();
});
