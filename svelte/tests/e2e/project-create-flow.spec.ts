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

/** The picker is one screen — projects, template catalog, then the blank-project
 *  form, all rendered at once. Every deep link lands on that screen, so the form
 *  needs no tab switch and no disclosure click to reach. */
async function openBlankProjectForm(page: import('@playwright/test').Page) {
	await page.goto('/?new-project');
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

	test('create lands on the Overview, which names the one remaining gap', async ({ page }) => {
		await openBlankProjectForm(page);
		await page.getByLabel('Project name').fill(`E2E create flow ${Date.now()}`);
		await page.getByLabel('Country code').click();
		await page.getByPlaceholder('Search country or code...').fill('IT');
		await page.getByRole('option', { name: /italy/i }).first().click();
		await page.getByRole('button', { name: 'Create project' }).click();

		// The Overview, not a settings section. `/projects/{id}` with no trailing path.
		await expect(page).toHaveURL(/\/projects\/[0-9a-f-]{36}$/);
		created.push(page.url().split('/').pop() as string);

		// A new project is 3/4: the form supplies name/country/year and the draft
		// defaults supply both sources, so Region is the single gap — and the page
		// says exactly that, rather than leaving the user to infer it from a sidebar.
		await expect(page.getByText(/3 of 4 required sections complete/i)).toBeVisible();
		await expect(page.locator('[data-role="next-action"]')).toHaveText(/define the study area/i);
		// One way forward per screen — the rule the Overview is built around.
		await expect(page.locator('[data-role="next-action"]')).toHaveCount(1);
	});

	test('the settings shell offers a way back and a way on', async ({ page }) => {
		await openBlankProjectForm(page);
		await page.getByLabel('Project name').fill(`E2E settings exit ${Date.now()}`);
		await page.getByLabel('Country code').click();
		await page.getByPlaceholder('Search country or code...').fill('IT');
		await page.getByRole('option', { name: /italy/i }).first().click();
		await page.getByRole('button', { name: 'Create project' }).click();
		await expect(page).toHaveURL(/\/projects\/[0-9a-f-]{36}$/);
		const id = page.url().split('/').pop() as string;
		created.push(id);

		// Safe to click without guarding the run endpoint, and it must stay that way:
		// this project is setup-incomplete, so the CTA is "Define the study area" and
		// points at Settings. Only the run branches carry `?autorun=1`.
		await page.locator('[data-role="next-action"]').click();
		await expect(page).toHaveURL(new RegExp(`/projects/${id}/settings/region$`));

		// The exit that did not exist. Region is the only gap AND the current page, so
		// there is nowhere forward to point yet — saying so beats a link to here.
		await expect(page.getByRole('link', { name: /project overview/i })).toHaveAttribute(
			'href',
			`/projects/${id}`
		);
		await expect(page.getByText('Finish this section to complete setup.')).toBeVisible();
	});

	test('an unconfigured project cannot start a run, and the block says why', async ({ page }) => {
		await openBlankProjectForm(page);
		await page.getByLabel('Project name').fill(`E2E run gate ${Date.now()}`);
		await page.getByLabel('Country code').click();
		await page.getByPlaceholder('Search country or code...').fill('IT');
		await page.getByRole('option', { name: /italy/i }).first().click();
		await page.getByRole('button', { name: 'Create project' }).click();
		await expect(page).toHaveURL(/\/projects\/[0-9a-f-]{36}$/);
		const id = page.url().split('/').pop() as string;
		created.push(id);

		// Straight to Analysis by address — the deep-link/bookmark/run-badge path. The
		// run button used to be enabled here and the request went out for the backend
		// to reject, with nothing on screen naming the gap.
		await page.goto(`/projects/${id}/analysis`);
		await expect(page.getByText('Setup incomplete')).toBeVisible();
		await expect(page.getByRole('link', { name: /go to region/i })).toHaveAttribute(
			'href',
			`/projects/${id}/settings/region`
		);
		await expect(
			page.getByTestId('workflow-status-bar').getByRole('button', { name: /run analysis/i })
		).toBeDisabled();
	});
});
