import { test, expect, waitForMapReady } from './fixtures';

// The Overview is the first page. Its contract is narrow enough to state as
// assertions: it names ONE condition, offers ONE way forward, starts no work, and
// never re-reports what another surface already owns.
test.describe('Project overview', () => {
	test('the study area is the page, and it paints', async ({ page, project }) => {
		await page.goto(`/projects/${project.id}`);
		await waitForMapReady(page);

		// The map used to be a 208px strip below a header — sized like a form field
		// on the one page that exists to show a place.
		const mapBox = await page.locator('.maplibregl-map').boundingBox();
		const viewport = page.viewportSize();
		expect(mapBox, 'the hero map should be laid out').not.toBeNull();
		expect(mapBox!.height).toBeGreaterThan((viewport!.height * 0.3) | 0);

		// MapLibre's compact credit renders the icon AND opens it, then only
		// minimizes on a resize — which a preview never gets. Left open it is a white
		// bar straight across the primary action.
		await expect(page.locator('.maplibregl-ctrl-attrib')).not.toHaveClass(
			/maplibregl-compact-show/
		);
		// Collapsed, not removed: OpenFreeMap ships OSM attribution in the style.
		await expect(page.locator('.maplibregl-ctrl-attrib')).toBeAttached();
	});

	test('run progress is reported once per screen', async ({ page, project }) => {
		await page.goto(`/projects/${project.id}`);
		await waitForMapReady(page);

		// Three simultaneous tellings used to be possible here: the top-bar pill, a
		// per-stage progress bar, and an "In progress" block. The Overview states the
		// run as its own condition, so the badge stands down on this route and no
		// progress bar with a second denominator exists to disagree with the
		// workflow bar's.
		await expect(page.getByTestId('run-badge')).toHaveCount(0);
		await expect(page.getByRole('progressbar')).toHaveCount(0);
	});

	test('one condition, one way forward', async ({ page, project }) => {
		await page.goto(`/projects/${project.id}`);
		await waitForMapReady(page);

		await expect(page.getByTestId('project-state')).toBeVisible();
		await expect(page.locator('[data-role="next-action"]')).toHaveCount(1);
	});

	test('every route it offers actually resolves', async ({ page, project }) => {
		// The only tier that catches this class of bug. `readiness.firstMissingHref`
		// is relative by contract ('settings/region'), and three call sites used it
		// unscoped — which renders happily in a component test and resolves to
		// /projects/settings/region once a real router sees it.
		await page.goto(`/projects/${project.id}`);
		await waitForMapReady(page);

		const hrefs = await page
			.locator(`a[href^="/projects/"]`)
			.evaluateAll((links) => links.map((link) => link.getAttribute('href') ?? ''));
		expect(hrefs.length, 'the overview should link somewhere').toBeGreaterThan(0);
		for (const href of hrefs) {
			expect(href, 'every project link must be scoped to the open project').toMatch(
				new RegExp(`^/projects/${project.id}(/|$)`)
			);
		}

		// The CTA is a COMMAND on the not-run and out-of-date branches — it carries
		// `?autorun=1` and Analysis fires it on arrival. This test only wants to know
		// the route resolves, so the launch is blocked at the wire rather than left to
		// run: the fixture selects on `results.status === 'current'`, but the CTA
		// branches on `overall_status`, which is stale the moment any freshness reason
		// fired over still-current results. Without this, the assertion below would go
		// on passing while a real multi-minute pipeline started.
		const launches: string[] = [];
		await page.route('**/workflow-runs', async (route, request) => {
			if (request.method() === 'POST') {
				launches.push(request.url());
				await route.abort();
				return;
			}
			await route.continue();
		});

		await page.locator('[data-role="next-action"]').click();
		await expect(page).toHaveURL(new RegExp(`/projects/${project.id}/`));
		expect(launches, 'checking that a route resolves must not launch a workflow').toEqual([]);
	});

	test('opening the overview starts no work', async ({ page, project }) => {
		const mutations: string[] = [];
		await page.route('**/api/v1/**', async (route, request) => {
			// POST /regions/preview is a read dressed as a POST (the region can be a
			// whole geometry, too big for a query string) — it computes nothing and
			// stores nothing.
			const isPreview = /\/regions\/preview$/.test(new URL(request.url()).pathname);
			if (request.method() !== 'GET' && !isPreview) {
				mutations.push(`${request.method()} ${request.url()}`);
			}
			await route.continue();
		});

		await page.goto(`/projects/${project.id}`);
		await waitForMapReady(page);
		await page.waitForTimeout(2000);

		const runs = mutations.filter((m) => /workflow-runs|\/(apply|run)$/.test(m));
		expect(runs, 'opening the first page must never launch a run').toEqual([]);
	});
});
