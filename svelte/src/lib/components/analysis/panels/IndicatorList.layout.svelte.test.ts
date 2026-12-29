// Needs the real styles (app.css): the open topic's line stays at the top of the list,
// and never covers the row the keyboard is on.
import '../../../../app.css';
import { render } from 'vitest-browser-svelte';
import { page, userEvent } from 'vitest/browser';
import { expect, test } from 'vitest';
import { placed } from '#lib/test/topics.js';
import type { AnalysisWorkspace } from '#lib/analysis/workspace.js';
import IndicatorList from './IndicatorList.svelte';

test('the open topic stays at the top edge, above the row in focus', async () => {
	localStorage.clear();
	const metrics = Array.from({ length: 30 }, (_, n) =>
		placed(`m${n}`, `Place ${n}`, 'access', 'eating_out')
	);
	const screen = await render(IndicatorList, {
		workspace: {
			metrics,
			selectedFamilyKey: 'm0',
			selectFamily: () => {}
		} as unknown as AnalysisWorkspace
	});
	const box = screen.container as HTMLElement;
	box.style.cssText = 'display:flex;flex-direction:column;width:288px;height:300px';
	const last = page.getByRole('button', { name: 'Place 29', exact: true });
	(last.element() as HTMLElement).focus();
	const heading = page.getByRole('heading', { name: /^Access/ }).element();
	const scroller = page.getByRole('group', { name: 'Indicators' }).element();
	const edge = (el: Element) => el.getBoundingClientRect();
	await expect.poll(() => scroller.scrollTop).toBeGreaterThan(100);
	expect(Math.abs(edge(heading).top - edge(scroller).top)).toBeLessThan(1);
	await userEvent.keyboard('{ArrowUp}'.repeat(12));
	const row = document.activeElement!;
	expect(row.textContent).toContain('Place 17');
	expect(edge(row).top).toBeGreaterThanOrEqual(edge(heading).bottom - 1);
	// The search is above the list, not in it.
	expect(edge(page.getByRole('searchbox').element()).bottom).toBeLessThanOrEqual(
		edge(scroller).top
	);
});
