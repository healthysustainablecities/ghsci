import { userEvent } from 'vitest/browser';
import { render } from 'vitest-browser-svelte';
import { PALETTES } from '#lib/components/layers/palettes.js';
import { beforeEach, expect, test } from 'vitest';
import PaletteSelect from './PaletteSelect.svelte';
import { prefsStore } from '#lib/stores/preferences.svelte.js';
import { DEFAULT_PREFS } from '#lib/components/layers/paint.js';

// prefsStore is a module singleton — reset it (and localStorage) before each test.
beforeEach(() => {
	localStorage.clear();
	prefsStore.setPalette(DEFAULT_PREFS.palette);
});

test('marks the active palette and selecting another writes it to the store', async () => {
	const screen = await render(PaletteSelect);

	// The default (viridis) starts checked; magma does not.
	await expect
		.element(screen.getByTestId(`palette-${DEFAULT_PREFS.palette}`))
		.toHaveAttribute('aria-checked', 'true');
	await expect
		.element(screen.getByTestId('palette-magma'))
		.toHaveAttribute('aria-checked', 'false');

	// Clicking a palette persists it to the store and flips the checked state.
	await screen.getByTestId('palette-magma').click();
	expect(prefsStore.prefs.palette).toBe('magma');
	await expect.element(screen.getByTestId('palette-magma')).toHaveAttribute('aria-checked', 'true');
	await expect
		.element(screen.getByTestId(`palette-${DEFAULT_PREFS.palette}`))
		.toHaveAttribute('aria-checked', 'false');
});

test('renders palette previews as discrete class swatches', async () => {
	const screen = await render(PaletteSelect);
	const swatches = screen.getByTestId(`palette-${DEFAULT_PREFS.palette}-swatches`);
	const el = swatches.element();

	expect(el.getAttribute('style')).toContain('repeat(7,');
	expect(el.querySelectorAll('span')).toHaveLength(7);
});

test('arrow keys move the chosen palette with the focus', async () => {
	const screen = await render(PaletteSelect);
	const next = PALETTES[PALETTES.findIndex((p) => p.id === DEFAULT_PREFS.palette) + 1];

	await screen.getByTestId(`palette-${DEFAULT_PREFS.palette}`).click();
	await userEvent.keyboard('{ArrowDown}');

	await expect
		.element(screen.getByTestId(`palette-${next.id}`))
		.toHaveAttribute('aria-checked', 'true');
	await expect.element(screen.getByTestId(`palette-${next.id}`)).toHaveFocus();
	expect(prefsStore.prefs.palette).toBe(next.id);
});
