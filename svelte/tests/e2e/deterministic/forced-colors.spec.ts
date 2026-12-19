import type { Locator, Page } from '@playwright/test';
import {
	ARTIFACT_SCENARIOS,
	type ArtifactScenario,
	FIXTURE_PROJECT_ID,
	installArtifactFixture,
	unhandledEndpointsOf
} from './artifact-fixtures';
import { expect, test } from './fixtures';

// Forced colours (Windows High Contrast) strips backgrounds and box-shadows,
// keeping only borders, outlines and text — a focus ring drawn as
// `focus-visible:ring-*` (a box-shadow) is invisible there, and only an
// `outline` survives. `app.css`'s unlayered `:focus-visible` rule is the
// safety net; `ghsci/no-outline-none` keeps our own markup from suppressing it.

type FocusStop = { element: string; outlineStyle: string; outlineWidth: string };

/** Tab `presses` times, recording each distinct keyboard focus stop once: a
 *  short description of the element and its computed `outline-style` /
 *  `outline-width` — what the forced-colours safety net and
 *  `ghsci/no-outline-none` are checked against. */
export async function focusStops(page: Page, presses: number): Promise<FocusStop[]> {
	const stops: FocusStop[] = [];
	for (let i = 0; i < presses; i += 1) {
		await page.keyboard.press('Tab');
		const stop = await page.evaluate(() => {
			const element = document.activeElement;
			if (!element || element === document.body) return null;
			if (element.hasAttribute('data-ghsci-focus-seen')) return null;
			element.setAttribute('data-ghsci-focus-seen', '');
			const tag = element.tagName.toLowerCase();
			const id = element.id ? `#${element.id}` : '';
			const firstClass = element.classList.length ? `.${element.classList[0]}` : '';
			const name =
				element.getAttribute('aria-label') ??
				(element as HTMLElement).innerText?.trim().slice(0, 40) ??
				'';
			const style = getComputedStyle(element);
			return {
				element: `${tag}${id}${firstClass}${name ? ` "${name}"` : ''}`,
				outlineStyle: style.outlineStyle,
				outlineWidth: style.outlineWidth
			};
		});
		if (stop) stops.push(stop);
	}
	return stops;
}

/** A second page in the same context, with forced colours on — not the
 *  fixture's own `page`: axe-core (4.14) has no concept of forced colours, so
 *  the shared fixture's end-of-test WCAG audit would read `getComputedStyle`
 *  values forced-colours mode painted over and report false contrast
 *  violations. The fixture's own `page` stays on `about:blank`, so its audit
 *  short-circuits (`fixtures.ts` skips a page whose URL isn't http(s)).
 *
 *  `unhandledEndpointsOf` (below) carries over, because `installArtifactFixture`
 *  populates it per-page. The fixture's console-error, `pageerror` and CSP
 *  listeners do not: they are wired up inline in `fixtures.ts`'s `releaseEvidence`
 *  auto-fixture, against the fixture's own `page` only, with no exported function
 *  to attach them to a second page — so a console error, uncaught exception or CSP
 *  violation during this walk goes unseen. */
async function openForcedColorsPage(page: Page, scenario: ArtifactScenario): Promise<Page> {
	const forcedColorsPage = await page.context().newPage();
	await installArtifactFixture(forcedColorsPage, scenario);
	await forcedColorsPage.emulateMedia({ forcedColors: 'active' });
	return forcedColorsPage;
}

// Each journey's own readiness signal: `focusStops` must Tab across the page's
// real content, not chrome rendered before its data arrives.
const JOURNEYS: { path: string; ready: (page: Page) => Promise<unknown> }[] = [
	{
		path: `/projects/${FIXTURE_PROJECT_ID}`,
		ready: (page) => expect(page.getByRole('heading', { name: 'Deterministic City' })).toBeVisible()
	},
	{
		path: `/projects/${FIXTURE_PROJECT_ID}/analysis`,
		ready: (page) => expect(page.getByRole('complementary', { name: 'Indicators' })).toBeVisible()
	},
	{
		// schema-driven form widgets: the threshold toggle is the signal the schema
		// has actually loaded (an empty `[data-slot="skeleton"]` count is ALSO true
		// before it mounts).
		path: `/projects/${FIXTURE_PROJECT_ID}/settings/open-space`,
		ready: (page) => expect(page.getByText('Minimum public area')).toBeVisible()
	}
];

test('every keyboard focus stop shows an outline in forced colours', async ({ page }) => {
	const forcedColorsPage = await openForcedColorsPage(page, ARTIFACT_SCENARIOS.current);
	for (const { path, ready } of JOURNEYS) {
		await forcedColorsPage.goto(path);
		await ready(forcedColorsPage);
		const stops = await focusStops(forcedColorsPage, 40);
		expect(stops.length, path).toBeGreaterThan(5);
		expect(
			stops.filter((s) => s.outlineStyle === 'none' || parseFloat(s.outlineWidth) === 0),
			path
		).toEqual([]);
	}
	expect(unhandledEndpointsOf(forcedColorsPage), 'API calls the fixture does not answer').toEqual(
		[]
	);
	await forcedColorsPage.close();
});

test('status dots and the selected option stay visible in forced colours', async ({ page }) => {
	// `prepared_only`, not `current`: "up to date" renders link chips in place of
	// the per-stage state block (`+page.svelte`'s `links` branch), which is where
	// `data-slot="status-dot"` actually lives. `prepared_only` also exercises both
	// dot colours at once — "Prepared data" is current (`DOT.ok`) and "Indicators"
	// is missing (`DOT.none`) — where `ready_to_run` left both dots on `DOT.none`
	// and so couldn't catch a typo in the `ok`/`busy`/`attention`/`error` branch.
	const forcedColorsPage = await openForcedColorsPage(page, ARTIFACT_SCENARIOS.prepared_only);
	await forcedColorsPage.goto(`/projects/${FIXTURE_PROJECT_ID}`);
	await expect(forcedColorsPage.getByRole('heading', { name: 'Deterministic City' })).toBeVisible();
	const canvas = await forcedColorsPage.evaluate(
		() => getComputedStyle(document.body).backgroundColor
	);
	const dots = forcedColorsPage.locator('[data-slot="status-dot"]');
	// Waits: the dots arrive with the project state, after the heading.
	await expect(dots.nth(1)).toBeAttached();
	const backgrounds = await dots.evaluateAll((elements) =>
		elements.map((e) => getComputedStyle(e).backgroundColor)
	);
	for (const background of backgrounds) expect(background).not.toBe(canvas);

	await forcedColorsPage.goto('/preferences/appearance');
	const bg = (l: Locator) => l.evaluate((e) => getComputedStyle(e).backgroundColor);
	expect(unhandledEndpointsOf(forcedColorsPage), 'API calls the fixture does not answer').toEqual(
		[]
	);
	expect(await bg(forcedColorsPage.getByRole('radio', { checked: true }).first())).not.toBe(
		await bg(forcedColorsPage.getByRole('radio', { checked: false }).first())
	);
	await forcedColorsPage.close();
});
