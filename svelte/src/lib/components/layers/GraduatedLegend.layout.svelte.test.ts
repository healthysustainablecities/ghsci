// Layout guard for the legend's title: needs REAL styles (app.css), since every
// other component test runs unstyled, where `truncate` is inert.
//
// What it catches: the title was one line with an ellipsis, so an access map's
// "People within 500 m of a fresh food market" read "People within 500 m of a fr…"
// and the legend hid what it keys.
import '../../../app.css';
import { render } from 'vitest-browser-svelte';
import { expect, test } from 'vitest';
import GraduatedLegend from './GraduatedLegend.svelte';
import { choroplethScale } from '#lib/choropleth/index.js';

const RAMP = ['#440154', '#3b518b', '#21918c', '#5ec962', '#fde725'];

test('a long title wraps inside the legend instead of being cut off', async () => {
	const label = 'People within 500 m of a fresh food market';
	const screen = await render(GraduatedLegend, {
		scale: choroplethScale([1, 2, 3, 4, 5], { method: 'quantile', classes: 5 }, RAMP),
		label,
		opacity: 0.8,
		onOpacity: () => {},
		onToggleVisible: () => {},
		collapsed: true
	});
	// The analysis page's legend card: w-60 with p-2.5.
	(screen.container as HTMLElement).className = 'w-60 p-2.5';
	const title = screen.getByText(label, { exact: true });
	await expect.element(title).toBeVisible();
	const el = title.element() as HTMLElement;
	expect(el.scrollWidth).toBeLessThanOrEqual(el.clientWidth);
	// More than one line: it wrapped rather than overflowed.
	expect(el.getBoundingClientRect().height).toBeGreaterThan(20);
});
