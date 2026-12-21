import { render } from 'vitest-browser-svelte';
import { expect, test } from 'vitest';
import DistributionChart from './DistributionChart.svelte';

const props = {
	bars: [
		{ low: null, high: 5700, color: '#440154', share: 0.2 },
		{ low: 5700, high: 6700, color: '#21918c', share: 0.3 },
		{ low: 6700, high: null, color: '#fde725', share: 0.5 }
	],
	target: 5700 as number | null,
	format: (v: number) => v.toLocaleString('en'),
	label: 'How residents are spread: Density',
	size: 'full' as 'small' | 'full'
};
/** The test browser's real mouse stays wherever an earlier test left it, and a bar
 *  drawn under it is entered mid-test. Pointer tests draw the chart off-screen,
 *  where no mouse can be. */
function offScreen() {
	const container = document.createElement('div');
	container.style.cssText = 'position: fixed; left: -10000px; top: 0; width: 600px';
	return document.body.appendChild(container);
}
const bars = () => [...document.querySelectorAll<SVGRectElement>('[data-bar]')];

test('the full chart is also a table of ranges and shares', async () => {
	const screen = await render(DistributionChart, { props });
	const table = screen.getByRole('table', { name: 'How residents are spread: Density' });
	const rows = [...table.element().querySelectorAll('tbody tr')].map((row) =>
		[...row.children].map((cell) => cell.textContent?.trim())
	);
	expect(rows).toEqual([
		['Under 5,700', '20%'],
		['5,700 to 6,700', '30%'],
		['6,700 or more', '50%']
	]);
});

test('the bars are as tall as their shares', async () => {
	await render(DistributionChart, { props });
	const heights = bars().map((bar) => Number(bar.getAttribute('height')));
	expect(heights[0] / heights[2]).toBeCloseTo(0.4);
	expect(heights[1] / heights[2]).toBeCloseTo(0.6);
});

test('the target stands between the bars it divides, and is named', async () => {
	const screen = await render(DistributionChart, { props });
	const line = document.querySelector('[data-target]')!;
	expect(Number(line.getAttribute('x1'))).toBe(Number(bars()[1].getAttribute('x')));
	await expect.element(screen.getByText('Walking target: 5,700')).toBeVisible();
});

test('pointing at a bar reads its range and share', async () => {
	await render(DistributionChart, { props, target: offScreen() });
	document
		.querySelectorAll('[data-hit]')[1]
		.dispatchEvent(new PointerEvent('pointerenter', { bubbles: false }));
	await expect
		.poll(() => document.querySelector('[data-readout]')?.textContent?.replace(/\s+/g, ' ').trim())
		.toBe('5,700 to 6,700 · 30%');
});

test('a tapped bar is still read once the finger is up; a mouse that leaves is not', async () => {
	await render(DistributionChart, { props, target: offScreen() });
	const hit = document.querySelectorAll('[data-hit]')[1];
	const send = (type: string, pointerType: string) =>
		hit.dispatchEvent(new PointerEvent(type, { bubbles: false, pointerType }));
	const readout = () => document.querySelector('[data-readout]')?.textContent;
	send('pointerenter', 'touch');
	send('pointerleave', 'touch');
	await new Promise((done) => setTimeout(done, 50));
	expect(readout()).toContain('30%');
	send('pointerleave', 'mouse');
	await expect.poll(readout).toContain('Walking target');
});

test('no target, no mark', async () => {
	await render(DistributionChart, { props: { ...props, target: null } });
	expect(document.querySelector('[data-target]')).toBeNull();
});

test('the small chart is one named image, with its two end limits beneath', async () => {
	const screen = await render(DistributionChart, { props: { ...props, size: 'small' } });
	await expect
		.element(screen.getByRole('img', { name: 'How residents are spread: Density' }))
		.toBeInTheDocument();
	expect(bars()).toHaveLength(3);
	expect(document.querySelector('[data-target]')).not.toBeNull();
	expect(document.querySelector('table')).toBeNull();
	const ends = [...document.querySelectorAll<HTMLElement>('[data-end]')];
	expect(ends.map((end) => end.textContent?.trim())).toEqual(['5,700', '6,700']);
	expect(parseFloat(ends[0].style.left)).toBeCloseTo(100 / 3);
	expect(parseFloat(ends[1].style.left)).toBeCloseTo(200 / 3);
	expect(ends[0].closest('[aria-hidden="true"]')).not.toBeNull();
});
