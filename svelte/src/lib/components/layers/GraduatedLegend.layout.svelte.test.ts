// Layout guards for the legend: they need REAL styles (app.css), since every other
// component test runs unstyled, where `truncate` and `pointer-coarse:` are inert.
import '../../../app.css';
import type { ComponentProps } from 'svelte';
import { render } from 'vitest-browser-svelte';
import { expect, onTestFinished, test } from 'vitest';
import { cdp, page } from 'vitest/browser';
import GraduatedLegend from './GraduatedLegend.svelte';
import { kilometres, kilometresText, walkingScale } from '#lib/choropleth/index.js';

/** The legend with every button it can have, in the analysis page's card. */
async function open(
	title: string,
	more: Partial<ComponentProps<typeof GraduatedLegend>> = {
		opacity: 0.8,
		onOpacity: () => {},
		onToggleVisible: () => {}
	}
) {
	const screen = await render(GraduatedLegend, {
		scale: walkingScale(2000),
		title,
		fullName: 'Walk to the nearest bar',
		about: { summary: 'What it says.' },
		format: kilometres,
		formatUnit: kilometresText,
		...more
	});
	(screen.container as HTMLElement).className = 'w-60 border p-2.5';
	await expect.element(screen.getByText(title, { exact: true })).toBeVisible();
	return screen;
}
const box = (one: Element) => one.getBoundingClientRect();

test('a long title wraps inside the legend instead of being cut off', async () => {
	const title = 'Neighbourhood population density relative to 25 cities (relative score)';
	const screen = await open(title);
	const el = screen.getByText(title, { exact: true }).element() as HTMLElement;
	expect(el.scrollWidth).toBeLessThanOrEqual(el.clientWidth);
	// More than one line: it wrapped rather than overflowed.
	expect(box(el).height).toBeGreaterThan(20);
});

test('one joined bar with a line at each end, each limit under its joint', async () => {
	const screen = await open('Walking distance (km)');
	const bar = screen.container.querySelector('[data-testid="legend-bar"]')!;
	const swatches = [...bar.children].map(box);
	expect(swatches).toHaveLength(6);
	// No gap before the last class either.
	swatches.slice(1).forEach((one, i) => expect(one.left).toBeCloseTo(swatches[i].right, 1));
	expect(getComputedStyle(bar).outlineStyle).toBe('solid');

	const [left, right] = [...screen.container.querySelectorAll('[data-legend-end]')].map(box);
	expect(left.left).toBeCloseTo(box(bar).left, 0);
	expect(right.right).toBeCloseTo(box(bar).right, 0);
	for (const line of [left, right]) {
		expect(line.width).toBeCloseTo(1, 1);
		expect(line.top).toBeLessThan(box(bar).top);
		expect(line.bottom).toBeGreaterThan(box(bar).bottom);
	}

	const limits = [...screen.container.querySelectorAll('[data-legend-limit]')].map(box);
	expect(limits[0].left).toBeCloseTo(box(bar).left, 0);
	expect(limits[6].right).toBeCloseTo(box(bar).right, 0);
	const middle = (one: DOMRect) => (one.left + one.right) / 2;
	expect(middle(limits[5])).toBeCloseTo(swatches[4].right, 0);
	limits.slice(1).forEach((one, i) => expect(one.left).toBeGreaterThan(limits[i].right));
});

/** The contrast (WCAG) of a colour with the card it lies on. */
function contrastWithCard(colour: string): number {
	const context = document.createElement('canvas').getContext('2d', { willReadFrequently: true })!;
	const luminance = (...layers: string[]) => {
		for (const layer of layers) {
			context.fillStyle = layer;
			context.fillRect(0, 0, 1, 1);
		}
		const [r, g, b] = [...context.getImageData(0, 0, 1, 1).data].map((channel) => {
			const c = channel / 255;
			return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
		});
		return 0.2126 * r + 0.7152 * g + 0.0722 * b;
	};
	const card = getComputedStyle(document.documentElement).getPropertyValue('--card');
	// Drawn over the card: a token can be see-through.
	const [low, high] = [luminance(card), luminance(card, colour)].sort((a, b) => a - b);
	return (high + 0.05) / (low + 0.05);
}

test.each(['light', 'dark'])('the outlines of the colours show on a %s card', async (theme) => {
	document.documentElement.classList.toggle('dark', theme === 'dark');
	onTestFinished(() => document.documentElement.classList.remove('dark'));
	const screen = await open('Walking distance (km)');
	const bar = screen.container.querySelector('[data-testid="legend-bar"]')!;
	expect(contrastWithCard(getComputedStyle(bar).outlineColor)).toBeGreaterThanOrEqual(3);
	const swatches = [...screen.container.querySelectorAll('tbody span[style]')];
	expect(swatches).toHaveLength(6);
	for (const one of swatches)
		expect(contrastWithCard(getComputedStyle(one).borderTopColor)).toBeGreaterThanOrEqual(3);
});

async function touchScreen() {
	await cdp().send('Emulation.setTouchEmulationEnabled', { enabled: true, maxTouchPoints: 5 });
	onTestFinished(async () => {
		await cdp().send('Emulation.setTouchEmulationEnabled', { enabled: false });
	});
	await expect.poll(() => matchMedia('(pointer: coarse)').matches).toBe(true);
}

test('on a touch screen the Overview’s button stays beside a short title, Classes under the bar', async () => {
	await touchScreen();
	const screen = await open('Walking distance (km)', {});
	const classes = box(screen.getByRole('button', { name: 'Classes' }).element());
	expect(classes.height).toBeGreaterThanOrEqual(43.9);
	expect(classes.top).toBeGreaterThanOrEqual(
		box(screen.getByTestId('legend-bar').element()).bottom
	);
	const buttons = [box(screen.getByRole('button', { name: /^About/ }).element())];
	const title = box(screen.getByText('Walking distance (km)', { exact: true }).element());
	for (const one of buttons) {
		expect(one.height).toBeGreaterThanOrEqual(43.9);
		// Beside the title, which adds nothing to their height.
		expect(one.top).toBeLessThanOrEqual(title.top);
		expect(one.bottom).toBeGreaterThanOrEqual(title.bottom);
		expect(one.left).toBeGreaterThanOrEqual(title.right);
	}
});

test('on a touch screen a layer’s buttons are one Layer menu, and the title keeps its room', async () => {
	await touchScreen();
	const screen = await open('Residents within 1,500 m (%)');
	const buttons = screen.getByRole('button').elements();
	// The classes open from their word under the bar, on every screen.
	expect(buttons.map((one) => one.textContent!.trim())).toEqual(['Layer', 'Classes']);
	expect(box(buttons[0]).width).toBeGreaterThanOrEqual(43.9);
	expect(box(buttons[0]).height).toBeGreaterThanOrEqual(43.9);
	expect(box(buttons[0]).right).toBeLessThanOrEqual(box(screen.container).right);
	const title = screen.getByText('Residents within 1,500 m (%)', { exact: true }).element();
	// At most two lines, which add nothing to the button's height.
	expect(box(title).height).toBeLessThan(44);
	await screen.getByRole('button', { name: 'Layer' }).click();
	expect(page.getByRole('menuitem').elements()).toHaveLength(3);
});
