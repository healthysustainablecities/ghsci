import { render } from 'vitest-browser-svelte';
import { expect, test } from 'vitest';
import CityCardShare from './CityCardShare.svelte';

test('Share opens a preview of the card with its PNG and PDF downloads', async () => {
	const screen = await render(CityCardShare, { projectId: 'p1', name: 'Turin' });
	expect(screen.getByRole('alertdialog').query()).toBeNull();

	await screen.getByRole('button', { name: 'Share city card' }).click();

	const dialog = screen.getByRole('alertdialog', { name: 'Share Turin’s city card' });
	await expect.element(dialog).toBeVisible();
	await expect
		.element(dialog.getByRole('img', { name: 'Turin city card' }))
		.toHaveAttribute('src', '/api/v1/projects/p1/city-card?format=png');
	await expect
		.element(dialog.getByRole('link', { name: 'Download PNG' }))
		.toHaveAttribute('href', '/api/v1/projects/p1/city-card?format=png');
	await expect
		.element(dialog.getByRole('link', { name: 'Download PDF' }))
		.toHaveAttribute('href', '/api/v1/projects/p1/city-card?format=pdf');

	await dialog.getByRole('button', { name: 'Close' }).click();
	await expect.element(dialog).not.toBeInTheDocument();
});
