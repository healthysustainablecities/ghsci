import { render } from 'vitest-browser-svelte';
import { expect, test, vi } from 'vitest';
import RegionEditor from './RegionEditor.svelte';

test('Update emits the assembled bounds region from entered values', async () => {
	const onupdate = vi.fn();
	const screen = render(RegionEditor, { onupdate });

	// The editor opens on the draft's default kind ('place'); switch to bounds.
	await screen.getByRole('combobox').selectOptions('bounds');
	// Fields start empty (no Las Palmas pre-fill) — enter a bbox.
	await screen.getByRole('spinbutton', { name: 'Min lon' }).fill('-15.5');
	await screen.getByRole('spinbutton', { name: 'Min lat' }).fill('28');
	await screen.getByRole('spinbutton', { name: 'Max lon' }).fill('-15.3');
	await screen.getByRole('spinbutton', { name: 'Max lat' }).fill('28.2');
	await screen.getByRole('button', { name: /update/i }).click();

	expect(onupdate).toHaveBeenCalledTimes(1);
	expect(onupdate.mock.calls[0][0]).toMatchObject({
		kind: 'bounds',
		bbox: [-15.5, 28, -15.3, 28.2]
	});
});

test('invalid GeoJSON shows an error and does not emit', async () => {
	const onupdate = vi.fn();
	const screen = render(RegionEditor, { onupdate });

	await screen.getByRole('combobox').selectOptions('geojson');
	await screen.getByRole('textbox').fill('{ not json');
	await screen.getByRole('button', { name: /update/i }).click();

	await expect.element(screen.getByText(/invalid geojson/i)).toBeInTheDocument();
	expect(onupdate).not.toHaveBeenCalled();
});
