import { render } from 'vitest-browser-svelte';
import { QueryClient } from '@tanstack/svelte-query';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';

type Card = {
	project_id: string;
	codename: string;
	name: string;
	created_at: string;
	origin_template_id?: string | null;
	country_code: string | null;
	target_year: number | null;
	status: string;
	missing_data: boolean;
	last_run_at: string | null;
	area_km2: number | null;
	outline_path: string | null;
};

const card = (id: string, name: string, more: Partial<Card>): Card => ({
	project_id: id,
	codename: id,
	name,
	created_at: '2026-10-01T09:00:00Z',
	origin_template_id: null,
	country_code: 'IT',
	target_year: 2026,
	status: 'current',
	missing_data: false,
	last_run_at: '2026-10-13T09:00:00Z',
	area_km2: 260.8,
	outline_path: 'M0 0L10 0L10 10Z',
	...more
});

// In the server's order (most recent activity first): the page keeps it.
const SIX: Card[] = [
	card('p-mex', 'Mexico City', { country_code: 'MX', status: 'running', last_run_at: null }),
	card('p-par', 'Parma', {}),
	card('p-flo', 'Florence', { status: 'failed' }),
	card('p-rom', 'Rome', { status: 'stale' }),
	card('p-tur', 'Turin', { status: 'incomplete', area_km2: null, outline_path: null }),
	card('p-mal', 'Málaga', { country_code: 'ES', status: 'missing', last_run_at: null })
];

const mocks = vi.hoisted(() => ({
	cards: [] as unknown[],
	loading: false,
	error: false,
	refetch: vi.fn(),
	templates: [
		{
			id: 'las-palmas',
			version: '7',
			name: 'Las Palmas de Gran Canaria',
			description: 'A complete worked example.',
			config_hash: 'abc123',
			country_code: 'ES',
			target_year: 2026
		}
	],
	renameProject: vi.fn(),
	duplicateProject: vi.fn(),
	pinPlace: vi.fn()
}));

vi.mock('#lib/api/queries.js', () => ({
	projectCardsQuery: () => ({
		get data() {
			return mocks.cards;
		},
		get isLoading() {
			return mocks.loading;
		},
		get isError() {
			return mocks.error;
		},
		isFetching: false,
		refetch: mocks.refetch
	}),
	catalogEnumsQuery: () => ({
		data: {
			countries: [
				{ code: 'IT', name: 'Italy' },
				{ code: 'ES', name: 'Spain' },
				{ code: 'US', name: 'United States' }
			]
		}
	}),
	templatesQuery: () => ({ data: mocks.templates, isLoading: false }),
	placeSearchQuery: () => ({
		data: {
			candidates: [
				{
					display_name: 'Parma, Emilia-Romagna, Italia',
					osm_type: 'relation',
					osm_id: 43452,
					country_code: 'IT',
					place_type: 'city',
					area_sqkm: 261
				}
			],
			filtered_out: 0
		},
		isFetching: false,
		error: undefined
	})
}));
vi.mock('#lib/api/projectActions.js', () => ({
	renameProject: mocks.renameProject,
	duplicateProject: mocks.duplicateProject
}));
vi.mock('#lib/region/place.js', () => ({
	// A stand-in for the assembly, which `region/place.test.ts` covers.
	placeRegion: (candidate: Record<string, unknown>, bufferM: number) => ({
		kind: 'place',
		query: candidate.display_name,
		country_code: candidate.country_code,
		osm_type: candidate.osm_type,
		osm_id: candidate.osm_id,
		buffer_m: bufferM
	}),
	pinPlace: mocks.pinPlace
}));
vi.mock('$app/state', () => ({
	get page() {
		return pageStateMock;
	}
}));
vi.mock('$app/navigation', () => ({
	goto: vi.fn(),
	pushState: (url: string, state: App.PageState) => pushStateMock(url, state),
	replaceState: (url: string, state: App.PageState) => replaceStateMock(url, state)
}));

import Harness from '#lib/test/EditorQueryHarness.svelte';
import { onboardingStore } from '#lib/stores/onboarding.svelte.js';
import { pageStateMock, pushStateMock, replaceStateMock } from '#lib/test/pageStateMock.svelte.js';
import ProjectSelector from './ProjectSelector.svelte';

beforeEach(() => {
	mocks.cards = SIX;
	mocks.loading = false;
	mocks.error = false;
	mocks.refetch.mockReset();
	mocks.renameProject.mockReset().mockResolvedValue(undefined);
	mocks.duplicateProject.mockReset().mockResolvedValue('p-copy');
	mocks.pinPlace.mockReset().mockResolvedValue({
		region: { kind: 'place', query: 'Parma, Emilia-Romagna, Italia', country_code: 'IT' },
		countryCode: 'IT',
		resolved: {}
	});
	onboardingStore.reset();
	pageStateMock.state = {};
	// Closing the shallow-routed dialog goes Back; the test's own history must not.
	vi.spyOn(history, 'back').mockImplementation(() => (pageStateMock.state = {}));
});

afterEach(() => vi.restoreAllMocks());

async function mount() {
	const handlers = {
		onCreateProject: vi.fn(),
		onInstantiateTemplate: vi.fn(),
		onDeleteProject: vi.fn()
	};
	const screen = await render(Harness, {
		props: {
			client: new QueryClient(),
			editor: ProjectSelector as never,
			props: handlers
		}
	});
	return { screen, ...handlers };
}

function cardNames(): string[] {
	return [...document.querySelectorAll('ul > li a')].map((a) => a.textContent?.trim() ?? '');
}

test('cards keep the server order and say each project state in the Overview’s words', async () => {
	const { screen } = await mount();

	expect(cardNames()).toEqual(['Mexico City', 'Parma', 'Florence', 'Rome', 'Turin', 'Málaga']);
	await expect
		.element(screen.getByRole('link', { name: 'Parma' }))
		.toHaveAttribute('href', '/projects/p-par');
	// A draft that is not yet a project is not set up, never "Out of date".
	await expect.element(screen.getByText('Not set up')).toBeVisible();
	await expect.element(screen.getByText('Italy · 2026 · 261 km²').first()).toBeVisible();
});

test('the status filter counts each bucket and keeps only its projects', async () => {
	const { screen } = await mount();

	await expect.element(screen.getByRole('radio', { name: /All\s*6/ })).toBeVisible();
	await expect.element(screen.getByRole('radio', { name: /Up to date\s*1/ })).toBeVisible();
	await expect.element(screen.getByRole('radio', { name: /Running\s*1/ })).toBeVisible();
	await screen.getByRole('radio', { name: /Needs attention\s*2/ }).click();

	expect(cardNames()).toEqual(['Florence', 'Rome']);
	await expect.element(screen.getByText('2 of 6')).toBeVisible();
});

test('a project up to date with data missing says so, and needs attention', async () => {
	mocks.cards = [card('p-par', 'Parma', { missing_data: true })];
	const { screen } = await mount();

	await expect.element(screen.getByText('Results incomplete')).toBeVisible();
	await expect.element(screen.getByRole('radio', { name: /Up to date\s*0/ })).toBeVisible();
	await expect.element(screen.getByRole('radio', { name: /Needs attention\s*1/ })).toBeVisible();
});

test('search matches the name and the country, accents aside; nothing found says so', async () => {
	const { screen } = await mount();
	const search = screen.getByRole('searchbox', { name: 'Search projects' });

	await search.fill('malaga');
	expect(cardNames()).toEqual(['Málaga']);
	await search.fill('spain');
	expect(cardNames()).toEqual(['Málaga']);

	await search.fill('xyz');
	await expect.element(screen.getByText('No projects match “xyz”')).toBeVisible();
	await screen.getByRole('button', { name: 'Clear filters' }).click();
	expect(cardNames()).toHaveLength(6);
});

test('the example row can be hidden, and stays hidden', async () => {
	const { screen } = await mount();

	await screen.getByRole('button', { name: 'Hide the example' }).click();

	await expect
		.element(screen.getByRole('button', { name: 'Hide the example' }))
		.not.toBeInTheDocument();
	expect(onboardingStore.exampleHidden).toBe(true);
});

test('an example already copied opens that copy instead of making another', async () => {
	mocks.cards = [...SIX, card('p-mine', 'Las Palmas', { origin_template_id: 'las-palmas' })];
	const { screen } = await mount();

	await expect
		.element(screen.getByRole('link', { name: 'Open your copy' }))
		.toHaveAttribute('href', '/projects/p-mine');
});

test('a retried copy of the example reuses its idempotency key', async () => {
	const { screen, onInstantiateTemplate } = await mount();
	onInstantiateTemplate.mockRejectedValueOnce(new Error('timeout'));

	await screen.getByRole('button', { name: 'Use the example' }).click();
	await expect.poll(() => onInstantiateTemplate.mock.calls.length).toBe(1);
	await screen.getByRole('button', { name: 'Use the example' }).click();
	await expect.poll(() => onInstantiateTemplate.mock.calls.length).toBe(2);

	const [first, second] = onInstantiateTemplate.mock.calls.map(([input]) => input);
	expect(first).toMatchObject({
		templateId: 'las-palmas',
		projectName: 'Las Palmas de Gran Canaria'
	});
	expect(second.idempotencyKey).toBe(first.idempotencyKey);
});

test('with no projects the form and the example are the page, usable without a click', async () => {
	mocks.cards = [];
	const { screen } = await mount();

	await expect
		.element(screen.getByRole('heading', { name: 'Start your first project' }))
		.toBeVisible();
	await expect.element(screen.getByLabelText('City or area')).toBeVisible();
	await expect.element(screen.getByRole('button', { name: 'Use the example' })).toBeVisible();
	await expect
		.element(screen.getByRole('radiogroup', { name: 'Filter by status' }))
		.not.toBeInTheDocument();
});

test('a picked place names the project and creates it with that study area', async () => {
	mocks.cards = [];
	const { screen, onCreateProject } = await mount();

	await screen.getByLabelText('City or area').fill('Parma');
	await screen.getByRole('option', { name: /Parma/ }).click();
	await expect.element(screen.getByLabelText('Project name')).toHaveValue('Parma');
	await screen.getByRole('button', { name: 'Create project' }).click();

	await expect.poll(() => onCreateProject.mock.calls.length).toBe(1);
	expect(mocks.pinPlace).toHaveBeenCalledWith(
		expect.objectContaining({ kind: 'place', osm_id: 43452, country_code: 'IT' })
	);
	expect(onCreateProject).toHaveBeenCalledWith(
		{
			name: 'Parma',
			targetYear: new Date().getFullYear(),
			countryCode: 'IT',
			region: expect.objectContaining({ kind: 'place' })
		},
		{ drawBoundary: false }
	);
});

test('creating with nothing filled in says what is missing', async () => {
	mocks.cards = [];
	const { screen, onCreateProject } = await mount();

	await screen.getByRole('button', { name: 'Create project' }).click();

	await expect.element(screen.getByText('Choose a city or area from the list.')).toBeVisible();
	await expect.element(screen.getByText('Enter a name for the project.')).toBeVisible();
	for (const [field, error] of [
		['City or area', 'Choose a city or area from the list.'],
		['Project name', 'Enter a name for the project.']
	]) {
		const input = screen.getByLabelText(field);
		await expect.element(input).toHaveAttribute('aria-invalid', 'true');
		await expect.element(input).toHaveAccessibleDescription(error);
	}
	expect(onCreateProject).not.toHaveBeenCalled();
});

test('drawing the boundary instead asks for a country and goes to Region settings', async () => {
	mocks.cards = [];
	const { screen, onCreateProject } = await mount();

	await screen.getByRole('button', { name: 'Draw or upload a boundary instead' }).click();
	await screen.getByLabelText('Project name').fill('Boston');
	await screen.getByRole('button', { name: 'Create and draw the boundary' }).click();

	await expect.poll(() => onCreateProject.mock.calls.length).toBe(1);
	const [input, options] = onCreateProject.mock.calls[0];
	expect(input).toMatchObject({ name: 'Boston' });
	expect(input.region).toBeUndefined();
	expect(options).toEqual({ drawBoundary: true });
});

test('New project opens the dialog, and the example is one of its choices', async () => {
	const { screen } = await mount();

	await screen.getByRole('button', { name: 'New project' }).click();

	expect(pageStateMock.state.newProject).toBe(true);
	const dialog = screen.getByRole('dialog', { name: 'New project' });
	await expect.element(dialog.getByLabelText('City or area')).toBeVisible();
	await dialog.getByRole('radio', { name: /The example/ }).click();
	await expect.element(dialog.getByRole('button', { name: 'Use the example' })).toBeVisible();
});

test('a card’s menu renames the project', async () => {
	const { screen } = await mount();

	await screen.getByRole('button', { name: 'Actions for Parma' }).click();
	await screen.getByRole('menuitem', { name: 'Rename' }).click();
	const name = screen
		.getByRole('dialog', { name: 'Rename project' })
		.getByLabelText('Project name');
	await name.fill('Parma 2026');
	await screen.getByRole('button', { name: 'Rename', exact: true }).click();
	await expect
		.poll(() => mocks.renameProject.mock.calls[0]?.slice(0, 2))
		.toEqual(['p-par', 'Parma 2026']);
});

test('a card’s menu duplicates the project', async () => {
	const { screen } = await mount();

	await screen.getByRole('button', { name: 'Actions for Rome' }).click();
	await screen.getByRole('menuitem', { name: 'Duplicate' }).click();
	await expect
		.poll(() => mocks.duplicateProject.mock.calls[0]?.slice(0, 2))
		.toEqual(['p-rom', 'Rome (copy)']);
});

test('a card’s menu deletes the project, once confirmed', async () => {
	const { screen, onDeleteProject } = await mount();

	await screen.getByRole('button', { name: 'Actions for Turin' }).click();
	await screen.getByRole('menuitem', { name: 'Delete…' }).click();
	await screen.getByRole('button', { name: 'Delete' }).click();
	await expect.poll(() => onDeleteProject.mock.calls[0]).toEqual(['p-tur', 'Turin']);
});
