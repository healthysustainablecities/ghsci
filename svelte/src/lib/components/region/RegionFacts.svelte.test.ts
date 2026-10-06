import { render } from 'vitest-browser-svelte';
import { expect, test } from 'vitest';

import RegionFacts from './RegionFacts.svelte';

const base = {
	kind: 'place',
	area_sqkm: 377.2,
	boundary_area_sqkm: 63.0,
	bbox: [-15.5, 28.0, -15.3, 28.2],
	centroid: [-15.4, 28.1],
	provenance: { display_name: 'Las Palmas de Gran Canaria', osm_type: 'relation', osm_id: 6543210 }
};

async function mount(summary: Record<string, unknown>, extra: Record<string, unknown> = {}) {
	return await render(RegionFacts, {
		props: { summary, aggregationHref: '/projects/p1/settings/aggregation', ...extra } as never
	});
}

/** The text of the card a label sits in. Asserting the two numbers exist
 *  somewhere on the panel passes just as happily when they are swapped — which
 *  is the exact defect this component was built to fix. */
async function cardFor(screen: Awaited<ReturnType<typeof mount>>, label: RegExp): Promise<string> {
	const el = await screen.getByText(label).element();
	return el.parentElement?.textContent ?? '';
}

test('names the study area and the acquisition footprint apart', async () => {
	// The whole point: `area_sqkm` is the BUFFERED footprint, and reporting it as
	// "area" told a Las Palmas user their 63 km² city was 377 km².
	const screen = await mount(base);

	await expect.element(screen.getByText(/study area/i)).toBeInTheDocument();
	expect(await cardFor(screen, /study area/i)).toContain('63 km²');
	expect(await cardFor(screen, /study area/i)).not.toContain('377.2');
	expect(await cardFor(screen, /data acquired over/i)).toContain('377.2 km²');
});

test('a boundary smaller than the rounding does not report zero', async () => {
	// One decimal turns a 0.04 km² campus into "0 km²", which reads as a failed
	// measurement rather than a small one.
	const screen = await mount({ ...base, area_sqkm: 0.04, boundary_area_sqkm: 0.04 });

	await expect.element(screen.getByText(/under 0.1 km²/i)).toBeInTheDocument();
	await expect.element(screen.getByText('0 km²')).not.toBeInTheDocument();
});

test('says how the boundary was defined in words, not in the wire enum', async () => {
	const screen = await mount({ ...base, kind: 'geojson' });

	await expect.element(screen.getByText(/pasted geojson/i)).toBeInTheDocument();
	await expect.element(screen.getByText('geojson', { exact: true })).not.toBeInTheDocument();
});

test('a check that never answered is not silence', async () => {
	// `gridWarning == null` means the ceiling is fine; `gridCheckFailed` means
	// nobody knows. Rendering both as an empty panel is the bug.
	const screen = await mount(base, { gridCheckFailed: true });

	await expect.element(screen.getByText(/cell count not checked/i)).toBeInTheDocument();
});

test('shows one number when there is no buffer to distinguish', async () => {
	// Two identical figures under two different labels reads as a bug, not as rigour.
	const screen = await mount({ ...base, area_sqkm: 63.0, boundary_area_sqkm: 63.0 });

	await expect.element(screen.getByText('63 km²')).toBeInTheDocument();
	await expect.element(screen.getByText(/data acquired over/i)).not.toBeInTheDocument();
});

test('falls back to the only area it was given', async () => {
	// `boundary_area_sqkm` is optional — the current-region endpoint cannot say
	// which of its two stored features it read, so it sends none.
	const screen = await mount({ ...base, boundary_area_sqkm: null });

	await expect.element(screen.getByText('377.2 km²')).toBeInTheDocument();
	await expect.element(screen.getByText(/data acquired over/i)).not.toBeInTheDocument();
});

test('the grid ceiling warning points at the tab that owns the grain', async () => {
	const screen = await mount(base, {
		gridWarning: 'a 30 m aggregation grid on this region would retain an estimated 700,000 cells'
	});

	await expect.element(screen.getByText(/too many grid cells/i)).toBeInTheDocument();
	await expect.element(screen.getByText(/700,000 cells/)).toBeInTheDocument();
	const action = screen.getByRole('link', { name: /open aggregation/i });
	expect((action.element() as HTMLAnchorElement).getAttribute('href')).toBe(
		'/projects/p1/settings/aggregation'
	);
});

test('says nothing about the grid when the pairing is fine', async () => {
	const screen = await mount(base);

	await expect.element(screen.getByText(/too many grid cells/i)).not.toBeInTheDocument();
});
