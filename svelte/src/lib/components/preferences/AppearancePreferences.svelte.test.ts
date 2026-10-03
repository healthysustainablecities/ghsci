import { render } from 'vitest-browser-svelte';
import { afterEach, beforeEach, expect, test } from 'vitest';
import AppearancePreferences from './AppearancePreferences.svelte';
import { themeStore } from '#lib/stores/theme.svelte.js';

// The store itself is covered by theme.svelte.test.ts; this covers the wiring —
// that the control drives `setMode` (not a `bind:`, which would move the UI
// without persisting or repainting) and reflects the store back. The e2e tier
// skips wherever the API is absent, so this is the local proof the switch works.

beforeEach(() => {
	localStorage.clear();
	themeStore.setMode('system');
});

afterEach(() => {
	localStorage.clear();
	themeStore.setMode('system');
	document.documentElement.classList.remove('dark');
});

test('picking a theme persists it, repaints, and shows as the checked radio', async () => {
	const screen = await render(AppearancePreferences);

	await expect.element(screen.getByRole('radio', { name: 'System' })).toBeChecked();

	await screen.getByRole('radio', { name: 'Dark' }).click();
	expect(themeStore.mode).toBe('dark');
	expect(localStorage.getItem('ghsci_theme')).toBe('"dark"');
	expect(document.documentElement.classList.contains('dark')).toBe(true);
	await expect.element(screen.getByRole('radio', { name: 'Dark' })).toBeChecked();

	await screen.getByRole('radio', { name: 'Light' }).click();
	expect(themeStore.mode).toBe('light');
	expect(document.documentElement.classList.contains('dark')).toBe(false);
	await expect.element(screen.getByRole('radio', { name: 'Dark' })).not.toBeChecked();
});
