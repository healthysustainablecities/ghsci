import { render } from 'vitest-browser-svelte';
import { expect, test, vi } from 'vitest';
import type { AddressLookupResponse } from '#lib/api/addressLookup.js';
import { FOUND } from '#lib/test/addressLookup.js';
import AddressCard from './AddressCard.svelte';
import { MINUTE_RAMP } from './profile.js';

const mount = (over: Partial<AddressLookupResponse> = {}) =>
	render(AddressCard, { result: { ...FOUND, ...over }, city: 'Las Palmas', onclose: vi.fn() });

const texts = (selector: string) =>
	[...document.querySelectorAll(selector)].map((el) => el.textContent!.replace(/\s+/g, ' ').trim());
const bars = () => [...document.querySelectorAll<HTMLElement>('[data-testid="walk-bar"]')];

/** `#rrggbb` as the browser reports it. */
const rgb = (hex: string) =>
	`rgb(${[1, 3, 5].map((at) => parseInt(hex.slice(at, at + 2), 16)).join(', ')})`;

test('says how far the address is from each place, in metres and minutes', async () => {
	const screen = await mount();

	await expect
		.element(screen.getByRole('heading', { level: 2, name: 'Calle Mayor de Triana 50' }))
		.toBeVisible();
	await expect.element(screen.getByText('Nearest street point 14 m away')).toBeVisible();
	expect(texts('[data-testid="longest-walk"]')).toEqual(['3 min · longest walk to a daily need']);
	const describedBy = document.querySelector('h2')!.getAttribute('aria-describedby')!;
	expect(document.getElementById(describedBy)?.textContent).toContain('longest walk');
	expect(texts('h3')).toEqual(['Daily needs', 'Also nearby']);
	const [daily, nearby] = [...document.querySelectorAll('ul')].map((list) =>
		[...list.querySelectorAll('li')].map((row) => row.textContent!.replace(/\s+/g, ' ').trim())
	);
	expect(daily).toEqual([
		'Fresh food market 230 m · 3 min',
		'Convenience store 184 m · 2 min',
		'Any transport stop 155 m · 2 min'
	]);
	expect(nearby).toEqual([
		'Stop, ≤ 20 min service 165 m · 2 min',
		'Public open space 38 m · <1 min',
		'Large green space 889 m · 11 min'
	]);
	await expect
		.element(
			screen.getByText(
				'Along streets, at 4.8 km/h. Address looked up with OpenStreetMap, not stored.'
			)
		)
		.toBeVisible();
});

test('bars run to 1.2 km in the map’s band colours, marked at 500 m', async () => {
	await mount({
		rows: [
			{ key: 'convenience', distance_m: 399, horizon_m: 2000 },
			{ key: 'fresh_food_market', distance_m: 400, horizon_m: 2000 },
			{ key: 'pt_any', distance_m: 2400, horizon_m: 2000 }
		]
	});
	const [food, store, stop] = bars();
	const fill = (bar: HTMLElement) => bar.querySelector<HTMLElement>('[data-fill]')!;
	expect(parseFloat(fill(food).style.width)).toBeCloseTo(33.3, 1);
	expect(fill(stop).style.width).toBe('100%');
	expect(fill(store).style.backgroundColor).toBe(rgb(MINUTE_RAMP[0]));
	expect(fill(food).style.backgroundColor).toBe(rgb(MINUTE_RAMP[1]));
	expect(fill(stop).style.backgroundColor).toBe(rgb(MINUTE_RAMP[5]));
	const mark = food.querySelector<HTMLElement>('[data-mark]')!;
	expect(parseFloat(mark.style.left)).toBeCloseTo(41.7, 1);
	// The row's text carries the number.
	for (const bar of bars()) expect(bar.getAttribute('aria-hidden')).toBe('true');
});

test('a place the search did not reach says so, and no longest walk is claimed', async () => {
	await mount({
		rows: [
			{ key: 'fresh_food_market', distance_m: null, horizon_m: 1500 },
			{ key: 'convenience', distance_m: 184, horizon_m: 2000 }
		],
		longest_daily_m: null
	});
	expect(texts('li')).toEqual([
		'Fresh food market No result within the 1.5 km search',
		'Convenience store 184 m · 2 min'
	]);
	expect(bars()).toHaveLength(1);
	expect(texts('[data-testid="longest-walk"]')).toEqual([]);
	// The title is described by the longest walk, so by nothing here.
	expect(document.querySelector('h2')!.hasAttribute('aria-describedby')).toBe(false);
	// Nothing nearby was computed: no empty group.
	expect(texts('h3')).toEqual(['Daily needs']);
});

for (const [status, message, label] of [
	['outside', 'Outside the study area of Las Palmas', 'Calle Lejos 1'],
	['no_street_point', 'No street point near this address', 'Calle Sola 2'],
	['not_found', 'Address not found', null]
] as const) {
	test(`${status}: a plain message, and no figures`, async () => {
		const screen = await mount({
			status,
			label,
			rows: [],
			snap_m: null,
			longest_daily_m: null
		});
		await expect.element(screen.getByText(message)).toBeVisible();
		if (label) await expect.element(screen.getByRole('heading', { name: label })).toBeVisible();
		const describedBy = document.querySelector('h2')!.getAttribute('aria-describedby');
		expect(describedBy && document.getElementById(describedBy)?.textContent).toBe(
			label ? message : null
		);
		expect(texts('li, h3')).toEqual([]);
		expect(screen.getByText(/Nearest street point/).query()).toBeNull();
		expect(screen.getByText(/Along streets/).query()).toBeNull();
	});
}
