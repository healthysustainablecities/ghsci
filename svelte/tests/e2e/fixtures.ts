import { test as base, expect, type Page } from '@playwright/test';

/** A project that has already been analysed, resolved from the live API.
 *
 *  Deliberately NOT a seeded fixture: the point of this tier is to check the app
 *  against data a real run produced. A fixture would drift from that, and the
 *  defects this tier exists to catch (a map that never paints, a layer silently
 *  dropped) only appear with real geometry and real values.
 */
export type AnalysedProject = { id: string; name: string };

const API = process.env.GHSCI_E2E_API_URL ?? 'http://localhost:8000';

async function findAnalysedProject(): Promise<AnalysedProject | null> {
	let projects: Array<{ project_id: string; name: string }>;
	try {
		const res = await fetch(`${API}/api/v1/projects`);
		if (!res.ok) return null;
		projects = await res.json();
	} catch {
		return null;
	}
	for (const p of projects) {
		try {
			const res = await fetch(`${API}/api/v1/projects/${p.project_id}/analysis/state`);
			if (!res.ok) continue;
			const state = await res.json();
			// `results.status` is the verdict for "is there anything to look at" — the
			// component this work split out of `indicators`. Anything but `missing`
			// means a run produced results, current or not.
			if (state?.results?.status && state.results.status !== 'missing') {
				return { id: p.project_id, name: p.name };
			}
		} catch {
			/* try the next project */
		}
	}
	return null;
}

export const test = base.extend<{ project: AnalysedProject }>({
	// eslint-disable-next-line no-empty-pattern -- Playwright's fixture signature
	project: async ({}, use, testInfo) => {
		const project = await findAnalysedProject();
		testInfo.skip(
			project === null,
			`No analysed project available at ${API}. Start the API (\`make dev\`) and run an ` +
				`analysis once — this tier checks the app against real run output, not a fixture.`
		);
		await use(project as AnalysedProject);
	}
});

/** Console errors seen since the page opened. Registered BEFORE navigation by
 *  every test that asserts on it — a CSP violation fires during the first load,
 *  so a listener attached afterwards would miss the very thing being guarded. */
export function collectConsoleErrors(page: Page): string[] {
	const errors: string[] = [];
	page.on('console', (m) => {
		if (m.type() === 'error') errors.push(m.text());
	});
	page.on('pageerror', (e) => errors.push(String(e)));
	return errors;
}

/** Dismiss the first-run welcome dialog. Playwright starts from a clean profile,
 *  so the onboarding flag is always unset and the dialog covers the workspace on
 *  every single run. */
export async function dismissWelcome(page: Page): Promise<void> {
	const skip = page.getByRole('button', { name: 'Skip' });
	if (await skip.isVisible().catch(() => false)) await skip.click();
}

/** Wait for the map to actually be on screen: MapLibre's canvas present, and the
 *  anti-flicker curtain lifted. The curtain lifts on the map's first `idle`, so
 *  this only resolves once the basemap style AND its tiles have loaded — which is
 *  what makes it a real check rather than a DOM-presence check.
 *
 *  It fades via `opacity-0` and stays in the layout, so `toBeHidden()` would never
 *  pass; `data-revealed` is the state itself. */
export async function waitForMapReady(page: Page): Promise<void> {
	await dismissWelcome(page);
	await expect(page.locator('.maplibregl-canvas')).toBeAttached();
	await expect(page.getByTestId('map-curtain')).toHaveAttribute('data-revealed', 'true');
}

export { expect };
