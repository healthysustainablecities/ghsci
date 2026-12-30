// Real styles: one test measures the bar on a phone.
import '../../../app.css';
import { render } from 'vitest-browser-svelte';
import { afterEach, expect, test, vi } from 'vitest';
import { page, userEvent } from 'vitest/browser';
import type { AccessController } from '#lib/analysis/accessController.svelte.js';
import type { AccessMode, AccessView } from '#lib/api/access.js';
import { walkingBars, walkingScale } from '#lib/choropleth/index.js';
import AccessDistanceControl from './AccessDistanceControl.svelte';

const view = (horizon_m = 2000) =>
	({
		destination: 'bar',
		horizon_m,
		published: { threshold_m: 500, statistic: 'share_within' },
		groups: [{ feature_id: 'r', name: null, value: 80.5 }]
	}) as unknown as AccessView;
function answered(mode: AccessMode, horizon = 2000): AccessController {
	return {
		value: 500,
		failed: false,
		current: { mode, threshold: 500, view: view(horizon), areaGroups: null },
		set: vi.fn()
	} as unknown as AccessController;
}
/** A tenth of the residents in the first bar, the rest in the last. */
const tally = (horizon = 2000) => {
	const breaks = walkingBars(horizon);
	return {
		breaks,
		cells: [...breaks, 0].map(() => 1),
		population: [10, ...breaks.slice(1).map(() => 0), 90]
	};
};
const props = (mode: AccessMode, horizon = 2000) => ({
	access: answered(mode, horizon),
	mode,
	onMode: vi.fn(),
	view: view(horizon),
	tally: mode === 'distance' ? tally(horizon) : null
});
const bars = () => [...document.querySelectorAll('[role="img"] [data-bar]')];

afterEach(() => page.viewport(1280, 800));

test('Within shows the slider and the city’s share', async () => {
	const given = props('within');
	const screen = await render(AccessDistanceControl, given);
	const show = screen.getByRole('radiogroup', { name: 'Show' });
	await expect.element(show.getByRole('radio', { name: 'Within' })).toBeChecked();
	await expect.element(screen.getByRole('slider')).toHaveAttribute('aria-valuenow', '500');
	await expect.element(screen.getByRole('button', { name: '80.5%' })).toBeVisible();
	expect(bars()).toEqual([]);
	await show.getByRole('radio', { name: 'Distance' }).click();
	expect(given.onMode).toHaveBeenCalledExactlyOnceWith('distance');
});

test('Distance shows the small chart in the map’s colours, and Residents opens the full one', async () => {
	const screen = await render(AccessDistanceControl, props('distance'));
	await expect.element(screen.getByRole('radio', { name: 'Distance' })).toBeChecked();
	await expect.element(screen.getByRole('img', { name: 'Walk to the nearest bar' })).toBeVisible();
	expect(screen.getByRole('slider').query()).toBeNull();
	const { colors } = walkingScale(2000);
	expect(bars()).toHaveLength(17);
	expect(bars()[0].getAttribute('fill')).toBe(colors[0]);
	expect(bars()[16].getAttribute('fill')).toBe(colors[5]);

	await screen.getByRole('button', { name: 'Residents' }).click();
	await expect.element(screen.getByText('Share of residents at each distance')).toBeVisible();
	const table = screen.getByRole('table', { name: 'Walk to the nearest bar' });
	const rows = [...(await table.findElement()).querySelectorAll('tbody tr')].map((row) =>
		[...row.children].map((cell) => cell.textContent?.trim())
	);
	expect(rows[0]).toEqual(['Under 125 m', '10%']);
	// Limits as they are, not rounded: 1.1 km to 1.3 km would be another bar.
	expect(rows[9][0]).toBe('1,125 m to 1,250 m');
	expect(rows[16]).toEqual(['2,000 m or more', '90%']);
	expect(document.body.textContent).not.toMatch(/median|half|typical/i);
});

test('a short search has no bar past it', async () => {
	const screen = await render(AccessDistanceControl, props('distance', 1000));
	await expect.element(screen.getByRole('img')).toBeVisible();
	expect(bars()).toHaveLength(9);
	expect(bars()[8].getAttribute('fill')).toBe(walkingScale(1000).colors.at(-1));
});

test('until the walking distance answers, Distance is chosen and nothing is claimed', async () => {
	const access = answered('within');
	const screen = await render(AccessDistanceControl, {
		...props('distance'),
		access,
		tally: null
	});
	await expect.element(screen.getByRole('radio', { name: 'Distance' })).toBeChecked();
	expect(screen.getByText('80.5%').query()).toBeNull();
	expect(screen.getByRole('button', { name: 'Residents' }).query()).toBeNull();
	expect(bars()).toEqual([]);

	// It could not be read: the wait is over.
	await screen.rerender({ access: { ...access, failed: true } as AccessController });
	await expect.element(screen.getByText('—')).toBeVisible();
});

test('the arrow keys change the view and keep the focus on the choice', async () => {
	const given = props('within');
	const screen = await render(AccessDistanceControl, given);
	given.onMode.mockImplementation((mode: AccessMode) =>
		screen.rerender({
			mode,
			access: answered(mode),
			tally: mode === 'distance' ? tally() : null
		})
	);
	(screen.getByRole('radio', { name: 'Within' }).element() as HTMLElement).focus();
	await userEvent.keyboard('{ArrowRight}');
	await expect.element(screen.getByRole('img')).toBeVisible();
	await expect.element(screen.getByRole('radio', { name: 'Distance' })).toHaveFocus();
	await userEvent.keyboard('{ArrowLeft}');
	await expect.element(screen.getByRole('slider')).toBeVisible();
	await expect.element(screen.getByRole('radio', { name: 'Within' })).toHaveFocus();
});

test('in a phone’s sheet: the switch and the stepper on one row, the slider with the details', async () => {
	await page.viewport(375, 812);
	const given = { ...props('within'), access: { ...answered('within'), value: 2000 }, sheet: true };
	const screen = await render(AccessDistanceControl, given);
	(screen.container as HTMLElement).style.width = '347px';
	const box = (selector: string) =>
		document.querySelector<HTMLElement>(selector)!.getBoundingClientRect();
	const show = screen.getByRole('radiogroup', { name: 'Show' });
	await expect.element(show.getByRole('radio', { name: 'Within' })).toBeChecked();
	const stepper = screen.getByRole('group', { name: 'Walking distance: 2,000 m' });
	await expect.element(stepper.getByText('2,000 m', { exact: true })).toBeVisible();
	const [within, distance] = show
		.getByRole('radio')
		.elements()
		.map((one) => one.getBoundingClientRect());
	expect(within.height).toBeGreaterThanOrEqual(44);
	expect(within.width).toBeCloseTo(distance.width, 0);
	expect(stepper.element().getBoundingClientRect().top).toBeCloseTo(within.top, 0);
	expect(stepper.element().getBoundingClientRect().right).toBeLessThanOrEqual(347);
	expect(document.querySelector('[data-slot="map-range-control"]')!.clientHeight).toBe(44);
	// The sheet says the figure.
	expect(screen.getByText('80.5%').query()).toBeNull();
	expect(screen.getByRole('slider').query()).toBeNull();

	await screen.rerender({ open: true });
	await expect.element(screen.getByRole('slider')).toHaveAttribute('aria-valuenow', '2000');
	expect(box('[data-slot="slider"]').height).toBeGreaterThanOrEqual(44);
	expect(box('[data-slot="slider"]').top).toBeGreaterThanOrEqual(within.bottom);
	// At its end the thumb stays in the sheet.
	expect(box('[role="slider"]').right).toBeLessThanOrEqual(347);
});

test('in a phone’s sheet Distance keeps the row’s height, and its chart comes with the details', async () => {
	await page.viewport(375, 812);
	const screen = await render(AccessDistanceControl, { ...props('distance'), sheet: true });
	await expect.element(screen.getByRole('radio', { name: 'Distance' })).toBeChecked();
	expect(document.querySelector('[data-slot="access-distance"]')!.clientHeight).toBe(44);
	expect(screen.getByRole('button').elements()).toEqual([]);
	expect(document.querySelector('[data-bar]')).toBeNull();
	await screen.rerender({ open: true });
	await expect
		.element(screen.getByRole('table', { name: 'Walk to the nearest bar' }))
		.toBeInTheDocument();
	expect(document.querySelectorAll('[data-bar]')).toHaveLength(17);
});

test('from 640 px up the bar is one line', async () => {
	await page.viewport(640, 812);
	for (const mode of ['within', 'distance'] as const) {
		const screen = await render(AccessDistanceControl, props(mode));
		await expect.element(screen.getByRole('radio', { name: 'Distance' })).toBeVisible();
		const [bar, show] = ['[data-slot]', '[role="radiogroup"]'].map((selector) =>
			document.querySelector(selector)!.getBoundingClientRect()
		);
		expect(bar.height).toBe(40);
		expect(show.top + show.height / 2).toBeCloseTo(bar.top + 20, 0);
		await screen.unmount();
	}
});

test('in a phone’s sheet a button moves the distance one step, and the slider with it', async () => {
	await page.viewport(375, 812);
	const given = { ...props('within'), sheet: true, open: true };
	const screen = await render(AccessDistanceControl, given);
	await screen.getByRole('button', { name: '50 m more' }).click();
	expect(given.access.set).toHaveBeenLastCalledWith(550);
	await expect.element(screen.getByRole('slider')).toHaveAttribute('aria-valuenow', '550');
	await screen.getByRole('button', { name: '50 m less' }).click();
	expect(given.access.set).toHaveBeenLastCalledWith(500);
});

test('the step buttons stop at the ends of the slider', async () => {
	await page.viewport(375, 812);
	const at = (value: number) => ({
		...props('within'),
		sheet: true,
		access: { ...answered('within'), value } as AccessController
	});
	const screen = await render(AccessDistanceControl, at(100));
	await expect.element(screen.getByRole('button', { name: '50 m less' })).toBeDisabled();
	await expect.element(screen.getByRole('button', { name: '50 m more' })).toBeEnabled();
	await screen.rerender(at(2000));
	await expect.element(screen.getByRole('button', { name: '50 m more' })).toBeDisabled();
	await expect.element(screen.getByRole('button', { name: '50 m less' })).toBeEnabled();
});

test('a mouse on a wide screen has the slider alone', async () => {
	const screen = await render(AccessDistanceControl, props('within'));
	await expect.element(screen.getByRole('slider')).toBeVisible();
	expect(screen.getByRole('button', { name: '50 m more' }).query()).toBeNull();
});
