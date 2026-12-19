// Layout guard for the walking-distance control: needs REAL styles (app.css),
// since every other component test runs unstyled.
//
// What it catches: the slider took whatever room the distance and the share
// left, and both change width as you drag ("500 m · 6 min" vs "1,950 m · 24
// min"; a spinner vs "100.0 %"), so the track resized under the finger and
// the whole control flickered.
import '../../../app.css';
import { render } from 'vitest-browser-svelte';
import { expect, test } from 'vitest';
import MapRangeControl from './MapRangeControl.svelte';

const base = {
	value: 500,
	min: 100,
	max: 2000,
	step: 50,
	stops: [400, 800, 1200, 1600, 2000],
	format: (v: number) => `${v.toLocaleString('en')} m · ${Math.round(v / 80)} min`,
	readout: '7.5 %' as string | null,
	widestReadout: '100.0 %',
	explanation: null,
	onCommit: () => {},
	ariaLabel: 'Walking distance'
};

test('the slider keeps its width whatever the distance and the share read', async () => {
	const screen = await render(MapRangeControl, base);
	const track = () =>
		document.querySelector<HTMLElement>('[data-slot="slider"]')!.getBoundingClientRect().width;
	const control = () => document.querySelector<HTMLElement>('[data-slot="map-range-control"]')!;
	const width = track();
	expect(width).toBeGreaterThan(0);

	for (const over of [
		{ value: 1950, readout: '100.0 %' },
		{ value: 1950, readout: null }, // reading the new distance
		{ value: 100, readout: '—' }
	]) {
		await screen.rerender({ ...base, ...over });
		expect(track()).toBe(width);
	}
	// While the new share is read, the last one stays (dimmed), not a spinner.
	await screen.rerender({ ...base, value: 800, readout: '41.2 %' });
	await screen.rerender({ ...base, value: 850, readout: null });
	expect(control().textContent).toContain('41.2 %');
	expect(control().querySelector('[aria-busy="true"]')).not.toBeNull();
});
