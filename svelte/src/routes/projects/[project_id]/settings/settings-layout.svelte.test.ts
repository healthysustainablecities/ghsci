import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';

const { goto, pageState } = vi.hoisted(() => ({
	goto: vi.fn(),
	pageState: { url: { pathname: '/projects/p1/settings/region' } }
}));
vi.mock('$app/navigation', () => ({ goto }));
vi.mock('$app/state', () => ({ page: pageState }));
// Assigning to `projectStore.config` below arms the debounced autosave, and an
// unmocked PUT reaches the real API, 401s, and the client's global handler sends
// the whole test iframe to /login mid-run. Whether that lands before the suite
// finishes is a race this file used to win by a hair.
vi.mock('#lib/api/client.js', () => ({
	api: {
		PUT: vi.fn().mockResolvedValue({ error: undefined }),
		POST: vi.fn().mockResolvedValue({ data: undefined, error: undefined }),
		GET: vi.fn().mockResolvedValue({ data: undefined, error: undefined, response: { status: 200 } })
	}
}));

import SettingsLayoutHarness from './SettingsLayoutTestHarness.svelte';
import { projectStore } from '#lib/stores/project.svelte.js';

beforeEach(() => {
	goto.mockReset();
	pageState.url.pathname = '/projects/p1/settings/region';
	projectStore.id = 'p1';
	projectStore.config = {
		...projectStore.config,
		name: 'Turin Mobility',
		codename: 'it_turin_mobility_2026_prj',
		target_year: 2026,
		country: { code: 'IT' },
		region: { kind: 'place', country_code: 'IT' },
		sources: {
			...projectStore.config.sources,
			population: {
				loader: 'raster_grid_loader',
				preset: 'ghsl_ghs_pop_r2023a',
				params: { fetch: { provider: 'ghsl' } }
			},
			osm: {
				loader: 'osm_loader',
				preset: null,
				params: { osm_extract_source: 'Geofabrik' },
				metadata: {
					title: 'OpenStreetMap',
					attribution: 'OpenStreetMap contributors',
					license: 'ODbL',
					citations: ['OpenStreetMap']
				}
			}
		}
	};
});

test('settings layout marks missing sections in nav and shows guidance above active content', async () => {
	const screen = await render(SettingsLayoutHarness);
	// The meter names what it counts. "3/4" sat above a list of twelve entries
	// with nothing saying which four were being counted.
	await expect.element(screen.getByText('3 of 4 required')).toBeInTheDocument();
	// And "Settings" is not printed a third time: the breadcrumb says it, and the
	// rail is a `nav` already labelled "Settings sections".
	expect(screen.getByRole('heading', { name: 'Settings' }).query()).toBeNull();
	await expect
		.element(screen.getByRole('link', { name: /region, required/i }))
		.toHaveAttribute('href', '/projects/p1/settings/region');
	await expect.element(screen.getByText('Study area required')).toBeInTheDocument();
	await expect
		.element(screen.getByText('Define the study area before building the map.'))
		.toBeInTheDocument();
});

test('an unset optional section says so, instead of looking finished', async () => {
	// It used to render EXACTLY like a completed one: `guidanceFor` returned an
	// empty marker for `complete` AND `optional`, so "not set, and that is fine"
	// and "done" were the same pixels. That makes the rail unreadable as a status
	// list — silence has to mean one thing.
	const screen = await render(SettingsLayoutHarness);

	await expect
		.element(screen.getByRole('link', { name: /public transport, optional/i }))
		.toBeInTheDocument();
	// And a section that IS complete stays silent.
	await expect.element(screen.getByRole('link', { name: /^population$/i })).toBeInTheDocument();
});

test('a required gap reads as a word, not a punctuation mark', async () => {
	// `*` means "required field" in every form convention, which is the opposite
	// of "you have not filled this in" — and it was drawn aria-hidden in a colour
	// that all but vanished against the rail.
	await render(SettingsLayoutHarness);

	// Queried from the DOM, not through a locator: the badge is aria-hidden on
	// purpose (the link's accessible name already carries the status), so the
	// accessibility-tree locators cannot see it — which is exactly right, and
	// exactly why the VISIBLE text needs its own assertion.
	const rail = document.querySelector('nav[aria-label="Settings sections"]') as HTMLElement;
	expect(rail.textContent).toContain('Required');
	expect(rail.textContent).not.toContain('*');
});

test('settings layout hides markers and guidance when required setup is complete', async () => {
	projectStore.config.region = {
		kind: 'place',
		query: 'Turin, Italy',
		country_code: 'IT',
		osm_type: 'relation',
		osm_id: 44880
	};
	const screen = await render(SettingsLayoutHarness);
	// The meter stands down when there is nothing left to complete. The pinned bar
	// already says "Setup complete"; a full green bar beside it is a third telling
	// and a permanent congratulation.
	await expect.element(screen.getByText(/of 4 required/)).not.toBeInTheDocument();
	await expect.element(screen.getByText(/setup complete/i)).toBeInTheDocument();
	await expect.element(screen.getByText('Study area required')).not.toBeInTheDocument();
	await expect
		.element(screen.getByRole('link', { name: /region, required/i }))
		.not.toBeInTheDocument();
});

// The footer is the shell's way OUT. Settings used to have none: ten sections, an
// autosave pill and no link back to the project or on to the analysis, so the only
// exit was the brand wordmark — which points at `/` and reaches the Overview only
// through the resume pointer.

test('the footer points at the next required section, never at the page it is on', async () => {
	pageState.url.pathname = '/projects/p1/settings/population';
	const screen = await render(SettingsLayoutHarness);
	await expect
		.element(screen.getByRole('link', { name: /project overview/i }))
		.toHaveAttribute('href', '/projects/p1');
	await expect
		.element(screen.getByTestId('settings-next-action'))
		.toHaveAttribute('href', '/projects/p1/settings/region');
	await expect.element(screen.getByText(/next: region/i)).toBeInTheDocument();
});

test('when the only gap IS this page, the footer says so instead of linking to itself', async () => {
	// Region is the single missing section and the address is Region. A forward
	// link here would point at the page the user is already standing on.
	const screen = await render(SettingsLayoutHarness);
	await expect
		.element(screen.getByText('Finish this section to complete setup.'))
		.toBeInTheDocument();
	expect(screen.getByTestId('settings-next-action').query()).toBeNull();
});

test('setup complete → the footer opens the way to Analysis', async () => {
	projectStore.config.region = {
		kind: 'place',
		query: 'Turin, Italy',
		country_code: 'IT',
		osm_type: 'relation',
		osm_id: 44880
	};
	const screen = await render(SettingsLayoutHarness);
	await expect.element(screen.getByText('Setup complete')).toBeInTheDocument();
	// "Go to Analysis", not "Run analysis". A link that reads like a command must
	// START the job — the Overview's run CTA does, via `?autorun=1` — and this one
	// only opens the page, where the command is labelled from
	// `analysis.overall_status` and planned from state this link never reads.
	await expect
		.element(screen.getByRole('link', { name: /go to analysis/i }))
		.toHaveAttribute('href', '/projects/p1/analysis');
});

test('no project open → no footer', async () => {
	projectStore.id = '';
	const screen = await render(SettingsLayoutHarness);
	expect(screen.getByTestId('settings-next-step').query()).toBeNull();
});
