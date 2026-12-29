import {
	ARTIFACT_SCENARIOS,
	FIXTURE_PROJECT_ID,
	installArtifactFixture
} from './artifact-fixtures';
import { expect, expectNoViolations, test } from './fixtures';

// Settings › Data sources: find a timetable in the ranked list, add it, see it
// downloaded and checked, then the days picked from it and the default hours.
test('a timetable is found, added and ready, with its days picked', async ({ page }) => {
	await page.clock.setFixedTime(new Date('2026-10-13T12:00:00'));
	await installArtifactFixture(page, ARTIFACT_SCENARIOS.ready_to_run);
	await page.goto(`/projects/${FIXTURE_PROJECT_ID}/settings/data-sources`);

	const list = page.getByRole('list', { name: 'Timetables' });
	await expect(list.getByText(/Metro, tram, bus · 3,235 stops in your area/)).toBeVisible();
	await expect(list.getByText(/Rail, bus · 24 stops in your area/)).toBeVisible();
	await expect(list.getByText('Ends in 6 days')).toBeVisible();
	// The map has a height of its own: a min-height alone left the map inside it
	// at 0 px, an empty box.
	const map = page.getByRole('figure').getByTestId('map-curtain');
	expect((await map.boundingBox())?.height ?? 0).toBeGreaterThan(200);
	await expect(page.getByText('Expired. Useful for a study of an earlier year.')).toBeVisible();
	await expectNoViolations(page, 'list checked');

	// National feeds are checked once opened, and only those with stops in the
	// area are listed: DELFI (12), not the Netherlands feed (none here).
	await page.getByText('National and international timetables', { exact: true }).click();
	const national = page.getByRole('list', { name: 'National and international timetables' });
	await expect(national.getByText('Germany (DELFI)')).toBeVisible();
	await expect(page.getByText('OVapi (Netherlands)')).toHaveCount(0);
	await expectNoViolations(page, 'national feeds open');

	await page.getByRole('button', { name: 'Add Azienda Trasporti Milanesi (ATM)' }).click();
	const card = page.getByRole('article', { name: 'Azienda Trasporti Milanesi (ATM)' });
	await expect(card).toBeFocused();
	await expect(card.getByText('Ready')).toBeVisible();
	await expect(card.getByText(/3,190 stops in your area · runs/)).toBeVisible();

	await expect(page.getByText(/full week inside all of them/)).toBeVisible();
	await expect(page.getByRole('combobox', { name: 'Hours' })).toHaveValue('default');
	await expectNoViolations(page, 'timetable added');
});

test('the page works at phone width with no sideways scroll', async ({ page }) => {
	await page.setViewportSize({ width: 390, height: 844 });
	await installArtifactFixture(page, ARTIFACT_SCENARIOS.ready_to_run);
	await page.goto(`/projects/${FIXTURE_PROJECT_ID}/settings/data-sources`);
	await expect(page.getByRole('button', { name: 'Add Trenord' })).toBeVisible();
	expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)).toBe(
		0
	);
});

// A timetable still being checked holds a row's room, and the map keeps its
// caption's line: the checks that land do not push the link box below them down.
// They did, by a layout shift over the budget on a slow CI runner (2026-10-16).
test('the list keeps its height while its timetables are checked', async ({ page }) => {
	let answer!: () => void;
	const answered = new Promise<void>((resolve) => (answer = resolve));
	await installArtifactFixture(page, ARTIFACT_SCENARIOS.ready_to_run);
	await page.route(
		(url) => /\/gtfs\/feeds\/mobilitydatabase\/[^/]+$/.test(url.pathname),
		async (route) => {
			await answered;
			await route.fallback();
		}
	);
	await page.goto(`/projects/${FIXTURE_PROJECT_ID}/settings/data-sources`);
	const map = page.getByRole('figure');
	const list = page.getByRole('list', { name: 'Timetables' });
	const span = async () => {
		const top = (await map.boundingBox())?.y ?? 0;
		const box = await list.boundingBox();
		return box ? box.y + box.height - top : 0;
	};
	await expect(list).toBeVisible();
	const checking = await span();
	await expectNoViolations(page, 'timetables being checked');

	answer();
	for (const name of ['Azienda Trasporti Milanesi (ATM)', 'Trenord', 'Trenitalia', 'STAV Vigevano'])
		await expect(page.getByRole('button', { name: `Add ${name}` })).toBeVisible();
	await expect(page.getByText(/Stops of the timetable/)).toBeVisible();
	expect(await span()).toBe(checking);
});

// The link box comes with the list, not before it: offered under "Listing
// timetables…", it was pushed down by the list arriving after a fill had focused
// its field, a layout shift over the budget on a slow CI runner (2026-10-18).
test('the link box waits for the list, so the list does not push it down', async ({ page }) => {
	let answer!: () => void;
	const answered = new Promise<void>((resolve) => (answer = resolve));
	await installArtifactFixture(page, ARTIFACT_SCENARIOS.ready_to_run);
	await page.route(
		(url) => url.pathname.endsWith('/gtfs/candidates'),
		async (route) => {
			await answered;
			await route.fallback();
		}
	);
	await page.goto(`/projects/${FIXTURE_PROJECT_ID}/settings/data-sources`);
	await expect(page.getByText('Listing timetables…')).toBeVisible();
	await expect(page.getByLabel('Link to a GTFS .zip')).toHaveCount(0);
	await expectNoViolations(page, 'timetables being listed');

	answer();
	await expect(page.getByRole('list', { name: 'Timetables' })).toBeVisible();
	await expect(page.getByLabel('Link to a GTFS .zip')).toBeVisible();
});

test('a network the catalogue lacks is added from a link', async ({ page }) => {
	await installArtifactFixture(page, ARTIFACT_SCENARIOS.ready_to_run);
	await page.goto(`/projects/${FIXTURE_PROJECT_ID}/settings/data-sources`);
	await page.getByLabel('Link to a GTFS .zip').fill('https://opendata.example/parma/gtfs.zip');
	await expectNoViolations(page, 'link typed');
	const started = page.waitForRequest(
		(request) =>
			request.method() === 'POST' &&
			request.url().endsWith('/gtfs/downloads') &&
			(request.postDataJSON() as { provider?: string }).provider === 'url'
	);
	await page.getByRole('button', { name: 'Check' }).click();
	await started;
	const card = page.getByRole('article', { name: 'gtfs' });
	await expect(card.getByText('Ready')).toBeVisible();
	await expect(card.getByText(/from opendata\.example/)).toBeVisible();
	await expectNoViolations(page, 'link added');
});
