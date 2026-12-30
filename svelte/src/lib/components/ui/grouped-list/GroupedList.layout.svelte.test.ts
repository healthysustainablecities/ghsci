// Layout guard for the group chips: needs REAL styles (app.css), since every
// other component test runs unstyled, where `flex-wrap` and `overflow-x-auto`
// are inert.
//
// What it catches: the chips wrapped, so the indicator list's seven groups took
// three or four rows above the list on every screen.
import '../../../../app.css';
import { render } from 'vitest-browser-svelte';
import { cdp, page } from 'vitest/browser';
import { expect, onTestFinished, test } from 'vitest';

import Harness from './GroupedListHarness.svelte';

test('the chips stay one row and scroll sideways when they do not fit', async () => {
	const screen = await render(Harness, {});
	(screen.container as HTMLElement).style.width = '120px';
	const all = page.getByRole('button', { name: 'All' });
	const last = page.getByRole('button', { name: 'Walkability' });
	await expect.element(last).toBeInTheDocument();

	const row = (all.element() as HTMLElement).parentElement!;
	const top = (el: Element) => el.getBoundingClientRect().top;
	// One row: the last chip sits beside the first, not under it.
	expect(top(last.element())).toBe(top(all.element()));
	// The row scrolls instead of growing.
	expect(row.scrollWidth).toBeGreaterThan(row.clientWidth);
	expect(getComputedStyle(row).overflowX).toBe('auto');
	// It fades where it goes on, and not once the last chip is reached.
	await expect.poll(() => getComputedStyle(row).maskImage).toContain('linear-gradient');
	row.scrollLeft = row.scrollWidth;
	await expect.poll(() => getComputedStyle(row).maskImage).toBe('none');
});

async function touchScreen() {
	await cdp().send('Emulation.setTouchEmulationEnabled', { enabled: true, maxTouchPoints: 5 });
	onTestFinished(async () => {
		await cdp().send('Emulation.setTouchEmulationEnabled', { enabled: false });
	});
	await expect.poll(() => matchMedia('(pointer: coarse)').matches).toBe(true);
}

test('on a touch screen a chip is hit across 44 px', async () => {
	await touchScreen();
	const screen = await render(Harness, {});
	// Room above, so the probe over the chip is still on the page.
	(screen.container as HTMLElement).style.padding = '40px';
	const chip = page.getByRole('button', { name: 'All' });
	await expect.element(chip).toBeVisible();
	const { x, y, width, height } = chip.element().getBoundingClientRect();
	const [cx, cy] = [x + width / 2, y + height / 2];
	// 21, not 21.5: a half pixel is hit as the next one, which is already the list’s.
	for (const [dx, dy] of [
		[0, -21],
		[0, 21],
		[-21, 0],
		[21, 0]
	])
		expect(document.elementFromPoint(cx + dx, cy + dy)).toBe(chip.element());
});
