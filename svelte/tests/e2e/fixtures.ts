import { existsSync, readFileSync } from 'node:fs';
import { test as base, expect, type Page } from '@playwright/test';

/** Browser state saved by auth.setup.ts (empty when auth is disabled). */
export const STORAGE_STATE = 'test-results/.auth/state.json';

/** A project that has already been analysed, resolved from the live API.
 *
 *  Deliberately NOT a seeded fixture: the point of this tier is to check the app
 *  against data a real run produced. A fixture would drift from that, and the
 *  defects this tier exists to catch (a map that never paints, a layer silently
 *  dropped) only appear with real geometry and real values.
 */
export type AnalysedProject = { id: string; name: string };
type ListedProject = { project_id: string; name: string };

// Same-origin deployments need ONE variable: the base URL serves the API too.
// GHSCI_E2E_API_URL stays as the override for split (vite + separate API) setups.
export const API =
	process.env.GHSCI_E2E_API_URL ?? process.env.GHSCI_E2E_BASE_URL ?? 'http://localhost:8000';
const API_DISCOVERY_TIMEOUT_MS = 5_000;

/** Cookie header from the saved sign-in state, so Node-side discovery talks
 *  to an enforced-auth deployment as the same session the browser holds.
 *  Empty when auth is disabled (local dev) — behaviour unchanged there. */
function sessionCookieHeader(): Record<string, string> {
	try {
		if (!existsSync(STORAGE_STATE)) return {};
		const state = JSON.parse(readFileSync(STORAGE_STATE, 'utf-8')) as {
			cookies?: { name: string; value: string }[];
		};
		const cookies = (state.cookies ?? []).filter((c) => /ghsci_session/.test(c.name));
		if (cookies.length === 0) return {};
		return { cookie: cookies.map((c) => `${c.name}=${c.value}`).join('; ') };
	} catch {
		return {};
	}
}

export function apiFetch(path: string, init: RequestInit = {}): Promise<Response> {
	return fetch(`${API}${path}`, {
		...init,
		headers: { ...sessionCookieHeader(), ...(init.headers ?? {}) },
		signal: init.signal ?? AbortSignal.timeout(API_DISCOVERY_TIMEOUT_MS)
	});
}

let projectListDiscovery: Promise<ListedProject[] | null> | undefined;

async function fetchProjectList(): Promise<ListedProject[] | null> {
	try {
		const res = await apiFetch('/api/v1/projects');
		if (!res.ok) return null;
		return await res.json();
	} catch {
		return null;
	}
}

function discoverProjectList(): Promise<ListedProject[] | null> {
	// Cache both success and unavailability: the live API is a worker-scoped
	// external fixture, so every test observes the same bounded discovery.
	projectListDiscovery ??= fetchProjectList();
	return projectListDiscovery;
}

export async function apiAvailable(): Promise<boolean> {
	return (await discoverProjectList()) !== null;
}

async function findAnalysedProject(): Promise<AnalysedProject | null> {
	const projects = await discoverProjectList();
	if (projects === null) return null;
	// One deadline covers every state lookup after list discovery.
	const signal = AbortSignal.timeout(API_DISCOVERY_TIMEOUT_MS);
	for (const p of projects) {
		try {
			const res = await apiFetch(`/api/v1/projects/${p.project_id}/analysis/state`, {
				signal
			});
			if (!res.ok) continue;
			const state = await res.json();
			// The real-data tier requires a currently consumable published generation;
			// stale outputs are intentionally unavailable in the application.
			if (state?.results?.status === 'current') {
				return { id: p.project_id, name: p.name };
			}
		} catch {
			/* try the next project */
		}
	}
	return null;
}

let analysedProjectDiscovery: Promise<AnalysedProject | null> | undefined;

function discoverAnalysedProject(): Promise<AnalysedProject | null> {
	analysedProjectDiscovery ??= findAnalysedProject();
	return analysedProjectDiscovery;
}

export const test = base.extend<{ project: AnalysedProject; cspGuard: void }>({
	/** Fail ANY test whose page trips the app's own Content-Security-Policy.
	 *
	 *  Auto-applied, and that is the point. The YAML editor shipped broken because
	 *  ajv's `new Function` codegen is blocked by `script-src 'self'`: it threw on
	 *  every real page load, took the editor's `onMount` down with it, and still
	 *  passed CI — vitest browser mode applies no CSP at all. A per-test opt-in would
	 *  have missed it for the same reason the old suite did (no test opened that
	 *  page). Only a policy that every page inherits closes the class.
	 *
	 *  Listens via `addInitScript` so the handler is installed before any app code
	 *  runs — a violation fires during the first evaluation, well before `goto`
	 *  resolves. */
	cspGuard: [
		async ({ page }, use) => {
			await page.addInitScript(() => {
				const seen: string[] = ((
					window as unknown as { __cspViolations: string[] }
				).__cspViolations = []);
				document.addEventListener('securitypolicyviolation', (e) => {
					seen.push(`${e.violatedDirective} blocked ${e.blockedURI || e.sourceFile || '(inline)'}`);
				});
			});
			await use();
			let violations: string[] = [];
			try {
				violations = await page.evaluate(
					() => (window as unknown as { __cspViolations?: string[] }).__cspViolations ?? []
				);
			} catch {
				/* page already closed — nothing to report */
			}
			expect(violations, 'Content-Security-Policy violations during this test').toEqual([]);
		},
		{ auto: true }
	],

	project: async ({ page }, use, testInfo) => {
		await suppressOnboarding(page);
		const project = await discoverAnalysedProject();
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

/** Suppress the first-run welcome dialog BEFORE the app boots.
 *
 *  Playwright starts from a clean profile, so the onboarding flag is unset and the
 *  dialog opens on every run. Clicking "Skip" after navigating looks like it works
 *  and does not: the dialog mounts asynchronously, so a visibility check straight
 *  after `goto` finds nothing, skips the click, and the dialog then opens over the
 *  workspace. Its overlay is `fixed inset-0`, so every later click is rejected with
 *  "intercepts pointer events" — while the target itself reports visible, enabled
 *  and stable, which sends you looking in the wrong place entirely.
 *
 *  Seeding the flag removes the race rather than timing it. */
export async function suppressOnboarding(page: Page): Promise<void> {
	await page.addInitScript(() => {
		window.localStorage.setItem('ghsci_onboarding', JSON.stringify({ welcomeSeen: true }));
	});
}

/** Wait for the map to actually be on screen: MapLibre's canvas present, and the
 *  anti-flicker curtain lifted. The curtain lifts on the map's first `idle`, so
 *  this only resolves once the basemap style AND its tiles have loaded — which is
 *  what makes it a real check rather than a DOM-presence check.
 *
 *  It fades via `opacity-0` and stays in the layout, so `toBeHidden()` would never
 *  pass; `data-revealed` is the state itself. */
export async function waitForMapReady(page: Page): Promise<void> {
	await expect(page.locator('.maplibregl-canvas')).toBeAttached();
	await expect(page.getByTestId('map-curtain')).toHaveAttribute('data-revealed', 'true');
}

export { expect };
