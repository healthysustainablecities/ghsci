import { readFileSync } from 'node:fs';
import type { Page } from '@playwright/test';
import {
	ARTIFACT_SCENARIOS,
	FIXTURE_PROJECT_ID,
	installArtifactFixture
} from './artifact-fixtures';
import { expect, expectNoViolations, test } from './fixtures';

// Every Settings page in Spanish, the slice's acceptance: each opens in Spanish,
// and none clips or overflows its text. Spanish runs a quarter longer than
// English, which the sidebar, buttons and badges feel first.
const es = JSON.parse(
	readFileSync(new URL('../../../messages/es.json', import.meta.url), 'utf8')
) as Record<string, string>;
const SECTIONS = [
	['general', 'general'],
	['region', 'region'],
	['aggregation', 'aggregation'],
	['population', 'population'],
	['osm', 'osm'],
	['network', 'network'],
	['open-space', 'open_space'],
	['green-space', 'green_space'],
	['urban-heat', 'urban_heat'],
	['gtfs', 'gtfs'],
	['indicators', 'indicators'],
	['report', 'report'],
	['config', 'config'],
	['maintenance', 'maintenance']
] as const;

/** Text the page cuts off: an element hiding what overflows it (a truncated
 *  label, a clipped badge) whose content is wider than its box. A 1 px box is
 *  text for screen readers only, hidden on purpose. */
function clippedText(page: Page): Promise<string[]> {
	return page.evaluate(() =>
		[...document.querySelectorAll('main *')]
			.filter((el) => {
				const own = [...el.childNodes].some(
					(node) => node.nodeType === Node.TEXT_NODE && node.textContent?.trim()
				);
				const style = getComputedStyle(el);
				const hides = style.overflowX !== 'visible' || style.textOverflow === 'ellipsis';
				return own && hides && el.clientWidth > 1 && el.scrollWidth > el.clientWidth + 1;
			})
			.map(
				(el) =>
					`${el.tagName.toLowerCase()} “${el.textContent?.trim()}” (${el.scrollWidth} px in ${el.clientWidth})`
			)
	);
}

for (const [width, height] of [
	[1280, 720],
	[375, 812]
] as const) {
	test(`every Settings page reads Spanish and clips nothing, ${width} px wide`, async ({
		page
	}) => {
		test.setTimeout(120_000);
		await installArtifactFixture(page, ARTIFACT_SCENARIOS.ready_to_run);
		await page.addInitScript(() => localStorage.setItem('ghsci_ui_language', 'es'));
		await page.setViewportSize({ width, height });
		const sidebar = page.getByRole('navigation', { name: es.settings_sections_label });

		for (const [slug, key] of SECTIONS) {
			const label = es[`settings_section_${key}`];
			await page.goto(`/projects/${FIXTURE_PROJECT_ID}/settings/${slug}`);
			await expect(page.locator('html')).toHaveAttribute('lang', 'es');
			await expect(page.getByRole('heading', { level: 1, name: label })).toBeVisible();
			// Below `lg` the list opens from a button named after the section.
			const picker = page.getByRole('button', {
				name: `${es.settings_sections_label}: ${label}`
			});
			if (width < 1024) await picker.click();
			await expect(sidebar.getByRole('link', { name: label })).toHaveAttribute(
				'aria-current',
				'page'
			);
			if (width < 1024) {
				await page.keyboard.press('Escape');
				await expect(sidebar).toHaveCount(0);
			}
			expect(await clippedText(page), `clipped text on ${slug}`).toEqual([]);
			expect(
				await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth),
				`page wider than the screen on ${slug}`
			).toBe(0);
			// On a phone the pinned step bar covers whatever reaches the bottom of the
			// screen, which axe counts as an obscured target: audit the desktop pass.
			if (width > 375) await expectNoViolations(page, `${slug} in Spanish`);
		}
	});
}
