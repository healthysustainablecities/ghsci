import { render } from 'vitest-browser-svelte';
import { userEvent } from 'vitest/browser';
import { beforeEach, expect, test, vi } from 'vitest';

vi.mock('#lib/api/client.js', () => ({
	api: {
		GET: vi.fn().mockResolvedValue({ data: {}, error: undefined, response: { status: 200 } }),
		PUT: vi.fn().mockResolvedValue({ error: undefined }),
		POST: vi.fn().mockResolvedValue({ data: {}, error: undefined, response: { status: 200 } })
	}
}));

import MapProjectionField from './MapProjectionField.svelte';
import { projectStore } from '#lib/stores/project.svelte.js';

beforeEach(() => {
	localStorage.clear();
	projectStore.id = 'p-test';
	projectStore.config.metric_crs = null;
});

test('the map projection: empty is automatic, a code is stored, anything else is refused', async () => {
	const screen = await render(MapProjectionField);
	const field = screen.getByRole('textbox', { name: 'Map projection' });
	await expect.element(field).toHaveAttribute('placeholder', 'Automatic');

	// Stored as a code, without rewriting what is being typed.
	await field.fill('5635');
	await vi.waitFor(() => expect(projectStore.config.metric_crs).toEqual({ id: 'EPSG:5635' }));
	await expect.element(field).toHaveValue('5635');
	await field.fill('epsg:32628');
	await vi.waitFor(() => expect(projectStore.config.metric_crs).toEqual({ id: 'EPSG:32628' }));
	await expect.element(field).toHaveValue('epsg:32628');

	await field.fill('UTM 28N');
	await expect.element(screen.getByText(/Enter an EPSG code such as EPSG:5635/)).toBeVisible();
	await expect.element(field).toHaveAttribute('aria-invalid', 'true');
	await expect
		.element(field)
		.toHaveAccessibleDescription(/Enter an EPSG code.*Empty uses your study area's UTM zone/);
	expect(projectStore.config.metric_crs).toEqual({ id: 'EPSG:32628' });
	// Plain words, error included ('EPSG' is the code's own name, not jargon to explain).
	for (const jargon of ['CRS', 'metric', 'lattice', 'projected']) {
		expect(screen.container.textContent ?? '').not.toContain(jargon);
	}

	// Leaving the field puts the stored code back and drops the complaint.
	await userEvent.tab();
	await expect.element(field).toHaveValue('EPSG:32628');
	expect(screen.getByText(/Enter an EPSG code/).query()).toBeNull();

	await field.fill('');
	await vi.waitFor(() => expect(projectStore.config.metric_crs).toBeNull());
	expect(screen.getByText(/Enter an EPSG code/).query()).toBeNull();
});

test("the hint names the study area's UTM zone once the area is known", async () => {
	const screen = await render(MapProjectionField, { utmCrs: 'EPSG:32630' });
	await expect
		.element(screen.getByRole('textbox', { name: 'Map projection' }))
		.toHaveAccessibleDescription(/Empty uses your study area's UTM zone, EPSG:32630\./);
});

test('the field follows a stored code it did not type', async () => {
	const screen = await render(MapProjectionField);
	projectStore.config.metric_crs = { id: 'EPSG:5635' };
	await expect
		.element(screen.getByRole('textbox', { name: 'Map projection' }))
		.toHaveValue('EPSG:5635');
});
