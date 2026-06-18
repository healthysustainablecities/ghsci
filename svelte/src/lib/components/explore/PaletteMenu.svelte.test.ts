import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test } from 'vitest';
import { prefsStore } from '$lib/stores/preferences.svelte';
import { DEFAULT_PALETTE_ID } from './palettes';
import PaletteMenu from './PaletteMenu.svelte';

beforeEach(() => {
	localStorage.clear();
	prefsStore.setPalette(DEFAULT_PALETTE_ID);
});

test('opens a compact palette menu and updates the choropleth palette', async () => {
	const screen = render(PaletteMenu, { label: 'Change Population palette' });

	await screen.getByRole('button', { name: 'Change Population palette' }).click();
	await expect.element(screen.getByTestId('compact-palette-magma')).toBeInTheDocument();

	await screen.getByTestId('compact-palette-magma').click();
	expect(prefsStore.prefs.palette).toBe('magma');
});
