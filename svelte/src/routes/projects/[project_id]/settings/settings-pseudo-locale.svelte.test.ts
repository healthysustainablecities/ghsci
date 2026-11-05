// Every Settings page in a pseudo-language: each catalogue message renders in
// ⟦markers⟧, and so does the project's own data, so visible text without them was
// written straight into the code and cannot be translated. Settings has none
// (plan: ghsci-i18n-translate-app-plan, slice 1), and the test keeps it so.
//
// The pseudo-language exists only here: Paraglide compiles every locale into
// each message function, so a real `en-XA` locale would ship in production.
// Toasts and errors appear only after an action and are not covered. Names the
// browser's Intl writes (languages, countries) are in the reader's language
// already, and count as translated.
import { render } from 'vitest-browser-svelte';
import { expect, test, vi } from 'vitest';
import { QueryClient } from '@tanstack/svelte-query';
import type { Component } from 'svelte';
import schema from '../../../../../../tests/fixtures/project_config_schema_baseline.json';

const { pageState } = vi.hoisted(() => ({
	pageState: { url: { pathname: '/projects/p1/settings/general' }, params: { project_id: 'p1' } }
}));
vi.mock('$app/navigation', () => ({ goto: vi.fn() }));
vi.mock('$app/state', () => ({ page: pageState }));
vi.mock('#lib/paraglide/messages.js', async (importOriginal) => {
	const real = await importOriginal<Record<string, unknown>>();
	return Object.fromEntries(
		Object.entries(real).map(([name, value]) => [
			name,
			typeof value === 'function'
				? (...args: unknown[]) => `⟦${(value as (...a: unknown[]) => string)(...args)}⟧`
				: value
		])
	);
});
// What the pages read on opening, with its words in markers too.
const SCHEMA = vi.hoisted(() => ({ value: undefined as unknown }));
const DATA = vi.hoisted(() => ({
	'/api/v1/catalog/enums': {
		countries: [
			{ code: 'IT', name: '⟦Italy⟧' },
			{ code: 'ES', name: '⟦Spain⟧' }
		]
	},
	'/api/v1/catalog/grids': {
		items: [{ name: 'g1_mollweide_100m', cell_size_m: 100, crs: 'ESRI:54009' }]
	},
	'/api/v1/projects/{project_id}/indicators': {
		ingested: true,
		network_mode: 'walking',
		items: [
			{
				// an identifier on display: marked like any other data
				slug: '⟦access_to_fresh_food⟧',
				name: '⟦Access to fresh food⟧',
				result_grain: 'grid_cell',
				computation_kind: 'accessibility',
				value_type: 'numeric',
				unit: 'percent',
				execution_order: 1,
				// one parameter, so the page lists the indicator's row
				parameters_schema: {
					type: 'object',
					properties: { distance_m: { type: 'number', title: '⟦Distance⟧', default: 500 } }
				},
				computed: false,
				result_set_id: null,
				completed_at: null,
				network_mode: 'walking'
			}
		]
	},
	'/api/v1/uploads/profiles': {
		region_boundary: { accept: '.geojson,.gpkg', max_size_bytes: 200_000_000 },
		population_raster: { accept: '.tif', max_size_bytes: 2_000_000_000 },
		osm_pbf: { accept: '.pbf', max_size_bytes: 2_000_000_000 },
		gtfs_zip: { accept: '.zip', max_size_bytes: 1_000_000_000 },
		report_image: { accept: '.jpg,.png', max_size_bytes: 20_000_000 }
	}
}));
vi.mock('#lib/api/client.js', () => ({
	api: {
		GET: vi.fn().mockImplementation((path: string) =>
			Promise.resolve({
				data:
					path === '/api/v1/config/schema' ? SCHEMA.value : (DATA as Record<string, unknown>)[path],
				error: undefined,
				response: { status: 200 }
			})
		),
		// what pages send on opening: the region preview, the annotated YAML
		POST: vi.fn().mockImplementation((path: string) =>
			Promise.resolve({
				data: path.startsWith('/api/v1/regions/')
					? {
							kind: 'place',
							crs: 'EPSG:4326',
							bbox: [7.6, 45.0, 7.75, 45.12],
							centroid: [7.68, 45.07],
							area_sqkm: 130,
							provenance: { display_name: '⟦Turin⟧' }
						}
					: path === '/api/v1/config/annotate'
						? 'name: turin\n'
						: undefined,
				error: undefined
			})
		),
		PUT: vi.fn().mockResolvedValue({ error: undefined })
	}
}));
vi.mock('#lib/components/region/RegionMap.svelte', async () => ({
	default: (await import('#lib/test/MapPreviewStub.svelte')).default
}));

import Harness from './SettingsPageTestHarness.svelte';
import { projectStore } from '#lib/stores/project.svelte.js';
import { defaultProjectDraft } from '#lib/stores/project/defaults.js';

// The schema's form sections arrive in the reader's language
// (`ghsci.api.vocabulary.FORM_SECTIONS`): their words are marked, like the
// server's other data.
const FORM_SECTIONS = ['OpenSpaceConfig', 'GreenSpaceConfig', 'UrbanHeatConfig'];
const defs = structuredClone(schema.$defs) as Record<
	string,
	{ properties: Record<string, Record<string, unknown>> }
>;
for (const model of FORM_SECTIONS)
	for (const field of Object.values(defs[model].properties)) {
		for (const part of ['title', 'description'])
			if (typeof field[part] === 'string') field[part] = `⟦${field[part]}⟧`;
		const ui = field['x-ui'] as { enumNames?: string[] } | undefined;
		if (ui?.enumNames)
			field['x-ui'] = { ...ui, enumNames: ui.enumNames.map((name) => `⟦${name}⟧`) };
	}
SCHEMA.value = { ...schema, $defs: defs };
// The browser's own names (languages, countries) are already in the reader's
// language: marked, like catalogue messages.
const RealDisplayNames = Intl.DisplayNames;
Object.defineProperty(Intl, 'DisplayNames', {
	configurable: true,
	value: class extends RealDisplayNames {
		of(code: string): string | undefined {
			const name = super.of(code);
			return name === undefined ? name : `⟦${name}⟧`;
		}
	}
});

const PAGES = import.meta.glob<{ default: Component }>('./*/+page.svelte');
const SLUGS = Object.keys(PAGES)
	.map((path) => path.split('/')[1])
	.sort();
// Names that stay as they are in every language: products, formats, the OSM
// extract providers (BBBike, OpenStreetMap France), and the project's country code.
const PROPER = new Set([
	'GHSCI',
	'OSM',
	'OpenStreetMap',
	'GTFS',
	'PDF',
	'CSV',
	'GeoJSON',
	'YAML',
	'BBBike',
	'France',
	'IT'
]);
// Elements that sit inside a sentence rather than hold one.
const INLINE = new Set(['A', 'B', 'CODE', 'EM', 'I', 'KBD', 'SPAN', 'STRONG']);
// Data on display, not interface text: the project's configuration as YAML.
const DATA_DISPLAY = '.cm-editor';

/** The text shown without markers under `root`, outside `skip`: text nodes and
 *  the attributes a reader meets (title, aria-label, placeholder, alt). A text
 *  node is read with its element's whole text, climbing out of inline elements,
 *  so a message split around a link or a code sample (`slots`) is read as the
 *  one message it is. */
function leftovers(root: Element, skip?: Element | null): string[] {
	const outside = (node: Node) =>
		!skip?.contains(node) && !node.parentElement?.closest(DATA_DISPLAY);
	const texts: string[] = [];
	const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
	const read = new Set<Element>();
	for (let node = walker.nextNode(); node; node = walker.nextNode()) {
		let element = node.parentElement;
		while (element && INLINE.has(element.tagName) && element !== root && element.parentElement)
			element = element.parentElement;
		if (!node.textContent?.trim() || !element || read.has(element) || !outside(node)) continue;
		read.add(element);
		texts.push(element.textContent ?? '');
	}
	for (const element of root.querySelectorAll('[title],[aria-label],[placeholder],[alt]')) {
		if (!outside(element)) continue;
		for (const name of ['title', 'aria-label', 'placeholder', 'alt'])
			texts.push(element.getAttribute(name) ?? '');
	}
	const found = new Set<string>();
	for (const text of texts) {
		let rest = text;
		while (/⟦[^⟦⟧]*⟧/.test(rest)) rest = rest.replace(/⟦[^⟦⟧]*⟧/g, ' ');
		rest = rest
			.replace(/\.[a-z0-9]+\b/g, ' ') // file types
			.replace(/\s+/g, ' ')
			.trim();
		const words = rest.match(/\p{L}{2,}/gu)?.filter((word) => !PROPER.has(word)) ?? [];
		if (words.length) found.add(rest);
	}
	return [...found].sort();
}

async function open(slug: string) {
	pageState.url.pathname = `/projects/p1/settings/${slug}`;
	projectStore.id = 'p1';
	projectStore.config = {
		...defaultProjectDraft(),
		name: '⟦Turin⟧',
		codename: 'turin',
		country: { code: 'IT' },
		region: { kind: 'place', query: '⟦Turin⟧', country_code: 'IT', osm_type: 'relation', osm_id: 1 }
	};
	// A project opens on its saved draft: nothing to autosave, so the pages that
	// wait for a saved draft (the timetable list) load at once, as they do in use.
	projectStore.lastSavedJson = JSON.stringify(projectStore.config);
	projectStore.syncStatus = 'synced';
	const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	const screen = await render(Harness, {
		page: (await PAGES[`./${slug}/+page.svelte`]()).default,
		client
	});
	await vi.waitFor(() => expect(client.isFetching()).toBe(0), { timeout: 8000 });
	return screen;
}

/** `read()` once the page has stopped changing: the same three reads in a row.
 *  A fixed wait passes on a quiet machine and fails on a loaded CI runner. */
async function settled(read: () => string[]): Promise<string[]> {
	let last = read();
	const deadline = Date.now() + 8000;
	for (let same = 0; same < 3 && Date.now() < deadline;) {
		await new Promise((resolve) => setTimeout(resolve, 150));
		const next = read();
		same = JSON.stringify(next) === JSON.stringify(last) ? same + 1 : 0;
		last = next;
	}
	return last;
}

test('the Settings layout reads only from the message catalogue', async () => {
	const screen = await open('general');
	const page = screen.container.querySelector('[data-testid="settings-page"]');
	expect(await settled(() => leftovers(screen.container, page))).toEqual([]);
});

test.each(SLUGS)('the %s page reads only from the message catalogue', async (slug) => {
	const screen = await open(slug);
	const page = screen.container.querySelector('[data-testid="settings-page"]')!;
	expect(await settled(() => leftovers(page))).toEqual([]);
});
