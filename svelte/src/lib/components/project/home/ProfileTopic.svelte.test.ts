import { QueryClient } from '@tanstack/svelte-query';
import { render } from 'vitest-browser-svelte';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import { page } from 'vitest/browser';

const { get } = vi.hoisted(() => ({ get: vi.fn() }));
vi.mock('#lib/api/client.js', () => ({ api: { GET: get } }));
vi.mock('#lib/components/project/home/ProfileMap.svelte', async () => ({
	default: (await import('#lib/test/ProfileMapStub.svelte')).default
}));

import { defaultProjectDraft } from '#lib/stores/project/defaults.js';
import Harness from '#lib/test/EditorQueryHarness.svelte';
import ProfileTopic from './ProfileTopic.svelte';
import { topicViews } from './topics.js';

const TOPICS = topicViews({
	metrics: [],
	figures: [
		{ slug: 'pop_pct_nh_population_density_meets_threshold', value: 88.04 },
		{ slug: 'pop_pct_access_500m_pt_any_score', value: 94.2 },
		{ slug: 'pop_pct_access_500m_pt_gtfs_freq_20_score', value: 75 },
		{ slug: 'pop_pct_urban_heat_guhvi_class_5_most_vulnerable', value: 33 },
		{ slug: 'pop_urban_heat_land_surface_temp_c', value: 37.72 }
	],
	heatWindow: ['2026-05-01', '2026-08-31'],
	config: defaultProjectDraft(),
	outdated: false
});
const VIEWPORT = [window.innerWidth, window.innerHeight] as const;
const topic = (id: string) => TOPICS.find((each) => each.id === id)!;
const props = {
	projectId: 'p1',
	name: 'Parma',
	topic: topic('transport'),
	version: 'rs-1',
	region: { type: 'Point', coordinates: [10, 44] },
	analysisHref: '/projects/p1/analysis'
};
const mount = (over: Record<string, unknown> = {}) =>
	render(Harness, {
		props: {
			client: new QueryClient({ defaultOptions: { queries: { retry: false } } }),
			editor: ProfileTopic as never,
			props: { ...props, ...over }
		}
	});
const refused = (code: string) => ({
	data: undefined,
	error: { status: 409, code },
	response: new Response(null, { status: 409 })
});

beforeEach(() => {
	get.mockReset();
	get.mockResolvedValue({
		data: { distance_raster_key: 'walk', no_result_raster_key: 'none', horizon_m: 1500 },
		response: new Response()
	});
});
afterEach(async () => {
	document.body.removeAttribute('style');
	await page.viewport(...VIEWPORT);
});

test('a topic: its figures, its walking map, its definition and its way into Analysis', async () => {
	const screen = await mount();

	await expect
		.element(screen.getByRole('heading', { level: 2, name: 'Public transport access' }))
		.toBeVisible();
	await expect.element(screen.getByText('94.2%')).toBeVisible();
	await expect
		.element(
			screen.getByText('within a 500 m walk of a stop with average service every 20 min or less')
		)
		.toBeVisible();
	const map = screen.getByTestId('profile-map');
	await expect
		.element(map)
		.toHaveAttribute('data-value-raster', '/api/v1/projects/p1/rasters/walk.json');
	await expect
		.element(map)
		.toHaveAttribute('data-no-result-raster', '/api/v1/projects/p1/rasters/none.json');
	await expect.element(map).toHaveAttribute('data-breaks', '400,800,1200,1600,2000');
	await expect.element(map).toHaveAttribute('aria-label', expect.stringContaining('Parma'));
	expect(get.mock.calls[0][1].params.path).toEqual({ project_id: 'p1', key: 'pt_gtfs_freq_20' });
	await expect
		.element(screen.getByText('Walk to a stop with average service every 20 min or less'))
		.toBeVisible();
	await expect.element(screen.getByText('No result within the 1.5 km search')).toBeVisible();

	await expect
		.element(screen.getByRole('link', { name: 'Explore in Analysis' }))
		.toHaveAttribute('href', '/projects/p1/analysis?metric=sp_access_pt_gtfs_freq_20_score');
	expect(document.querySelector('[data-role="next-action"]')).toBeNull();

	const panel = document.querySelector('details')!;
	expect(panel.open).toBe(false);
	await screen.getByText('How this is measured').click();
	expect(panel.open).toBe(true);
	await expect.element(screen.getByText(/^Average scheduled interval/)).toBeVisible();
});

test('a map of results: the raster it is given, classes named, no request', async () => {
	const screen = await mount({
		topic: topic('heat'),
		gridRaster: { url: '/api/v1/projects/p1/rasters/heat.json', state: 'ready' }
	});
	const map = screen.getByTestId('profile-map');
	await expect
		.element(map)
		.toHaveAttribute('data-value-raster', '/api/v1/projects/p1/rasters/heat.json');
	await expect.element(map).not.toHaveAttribute('data-no-result-raster');
	await expect.element(screen.getByText('37.7 °C')).toBeVisible();
	for (const name of ['1', '2', '3', '4', '5'])
		await expect.element(screen.getByText(name, { exact: true })).toBeVisible();
	expect(screen.getByText(/No result within/).query()).toBeNull();
	expect(get).not.toHaveBeenCalled();
});

test('wide, the figures stand on a card over the map, and in the page without one', async () => {
	await page.viewport(1280, 800);
	const card = () => getComputedStyle(document.querySelector('h2')!.parentElement!).position;
	const heat = (url: string | null) => ({
		topic: topic('heat'),
		gridRaster: { url, state: 'ready' }
	});
	let screen = await mount(heat('/api/v1/projects/p1/rasters/heat.json'));
	await expect.element(screen.getByTestId('profile-map')).toBeInTheDocument();
	expect(card()).toBe('absolute');
	await screen.unmount();

	screen = await mount(heat(null));
	await expect.element(screen.getByTestId('profile-map')).toBeInTheDocument();
	expect(card()).toBe('static');
});

test('a map below the fold is asked for and drawn only when the reader nears it', async () => {
	document.body.style.paddingTop = '6000px';
	const screen = await mount();
	await expect.element(screen.getByText('94.2%')).toBeInTheDocument();
	await new Promise((resolve) => setTimeout(resolve, 100));
	expect(get).not.toHaveBeenCalled();
	expect(screen.getByTestId('profile-map').query()).toBeNull();

	document.querySelector('h2')!.scrollIntoView();
	await expect.element(screen.getByTestId('profile-map')).toBeInTheDocument();
	expect(get).toHaveBeenCalledOnce();
});

test('a map the run withholds says so; one these results lack is missing', async () => {
	get.mockResolvedValue(refused('pipeline_running'));
	let screen = await mount({ unsettled: true });
	await expect
		.element(screen.getByTestId('profile-map'))
		.toHaveAttribute('data-missing', expect.stringMatching(/cannot be read while the run/));
	await screen.unmount();

	get.mockResolvedValue(refused('precondition_failed'));
	screen = await mount({ unsettled: true });
	await expect.element(screen.getByTestId('profile-map')).toBeInTheDocument();
	await expect.element(screen.getByTestId('profile-map')).not.toHaveAttribute('data-missing');
	await screen.unmount();

	screen = await mount({ topic: topic('walkability'), gridRaster: { url: null, state: 'busy' } });
	await expect
		.element(screen.getByTestId('profile-map'))
		.toHaveAttribute('data-missing', expect.stringMatching(/cannot be read while the run/));
});

test('a topic without a map has none, and asks for none', async () => {
	const screen = await mount({ topic: { ...topic('transport'), map: null } });
	await expect.element(screen.getByText('94.2%')).toBeVisible();
	expect(document.querySelector('figure')).toBeNull();
	expect(screen.getByTestId('profile-map').query()).toBeNull();
	expect(document.querySelectorAll('[data-slot="skeleton"]')).toHaveLength(0);
	expect(get).not.toHaveBeenCalled();
});
