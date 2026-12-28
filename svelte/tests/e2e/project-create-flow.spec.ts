import { API, apiAvailable, apiFetch, test, expect, suppressOnboarding } from './fixtures';

// The path a first-time user actually walks: create → orient → configure → run.
// Nothing covered it, which is how it came to dead-end. Creating a project used to
// land on `settings/region?onboarding=1` — a section page with a validating Update
// button and no way back or on, while the checklist, the readiness count and the
// single next action all lived on the Overview the flow skipped.
//
// Deliberately NOT using the `project` fixture: that one resolves a project whose
// results are already `current`, which this spec neither needs nor produces. It
// only needs the API to answer, so it guards on that alone.

/** Rows this spec created, torn down after. A create-flow test has to write. */
const created: string[] = [];

/** A new project with no study area yet: the New project dialog's "draw or upload
 *  a boundary instead" path. It lands on the Study area page, the step the user just
 *  chose and the one the project cannot run without (the settings shell has a way
 *  back and a way on, which the second test holds). Returns the project's id. */
async function createWithoutBoundary(
	page: import('@playwright/test').Page,
	name: string
): Promise<string> {
	await page.goto('/?new-project');
	const dialog = page.getByRole('dialog', { name: 'New project' });
	await dialog.getByRole('button', { name: 'Draw or upload a boundary instead' }).click();
	await dialog.getByLabel('Project name').fill(name);
	await dialog.getByLabel('Country').click();
	await page.getByPlaceholder('Search country or code...').fill('IT');
	await page.getByRole('option', { name: /italy/i }).first().click();
	await dialog.getByRole('button', { name: 'Create and draw the boundary' }).click();
	await expect(page).toHaveURL(/\/projects\/[0-9a-f-]{36}\/settings\/study-area$/);
	const id = page.url().split('/')[4];
	created.push(id);
	return id;
}

test.describe('Creating a project', () => {
	test.beforeEach(async ({ page }) => {
		if (!(await apiAvailable())) {
			throw new Error(
				`No API at ${API}. Start it with \`make dev\` — this spec creates a real project.`
			);
		}
		await suppressOnboarding(page);
	});

	test.afterAll(async () => {
		for (const id of created) {
			await apiFetch(`/api/v1/projects/${id}`, { method: 'DELETE' }).catch(() => {});
		}
	});

	test('a project without a boundary names that one remaining gap', async ({ page }) => {
		const id = await createWithoutBoundary(page, `E2E create flow ${Date.now()}`);
		await page.goto(`/projects/${id}`);

		// A project without a boundary is 3/4: the form supplies name/country/year and
		// the draft defaults supply both sources, so the boundary is the single gap — and the page
		// says exactly that, rather than leaving the user to infer it from a sidebar.
		await expect(page.getByText(/3 of 4 required sections complete/i)).toBeVisible();
		await expect(page.locator('[data-role="next-action"]')).toHaveText(/define the study area/i);
		// One way forward per screen — the rule the Overview is built around.
		await expect(page.locator('[data-role="next-action"]')).toHaveCount(1);
	});

	test('the settings shell offers a way back and a way on', async ({ page }) => {
		const id = await createWithoutBoundary(page, `E2E settings exit ${Date.now()}`);
		await page.goto(`/projects/${id}`);

		// Safe to click without guarding the run endpoint, and it must stay that way:
		// this project is setup-incomplete, so the CTA is "Define the study area" and
		// points at Settings. Only the run branches carry `?autorun=1`.
		await page.locator('[data-role="next-action"]').click();
		await expect(page).toHaveURL(new RegExp(`/projects/${id}/settings/study-area#boundary$`));

		// The exit that did not exist. The boundary is the only gap AND the current page, so
		// there is nowhere forward to point yet — saying so beats a link to here.
		await expect(page.getByRole('link', { name: /project overview/i })).toHaveAttribute(
			'href',
			`/projects/${id}`
		);
		await expect(page.getByRole('link', { name: 'Boundary is needed' })).toBeVisible();
	});

	test('an unconfigured project cannot start a run, and the block says why', async ({ page }) => {
		const id = await createWithoutBoundary(page, `E2E run gate ${Date.now()}`);
		await page.goto(`/projects/${id}`);

		// Straight to Analysis by address — the deep-link/bookmark/run-chip path. The
		// run button used to be enabled here and the request went out for the backend
		// to reject, with nothing on screen naming the gap.
		await page.goto(`/projects/${id}/analysis`);
		// The top bar's run chip says so and links to the missing section; there is
		// no run button to press.
		await expect(page.getByText('Setup incomplete')).toBeVisible();
		await expect(page.getByRole('link', { name: 'Finish setup' })).toHaveAttribute(
			'href',
			`/projects/${id}/settings/study-area#boundary`
		);
		await expect(page.getByRole('button', { name: /run analysis/i })).toHaveCount(0);
	});
});
