import { userEvent } from 'vitest/browser';
import { render } from 'vitest-browser-svelte';
import { SCALES } from '#lib/colours/index.js';
import { PALETTES } from '#lib/components/layers/palettes.js';
import { beforeEach, expect, test } from 'vitest';
import PaletteSelect from './PaletteSelect.svelte';
import { prefsStore } from '#lib/stores/preferences.svelte.js';
import { DEFAULT_PREFS } from '#lib/components/layers/paint.js';

// prefsStore is a module singleton — reset it (and localStorage) before each test.
beforeEach(() => {
	localStorage.clear();
	prefsStore.setMapColours(DEFAULT_PREFS.mapColours);
});

test('marks the active palette and selecting another writes it to the store', async () => {
	const screen = await render(PaletteSelect);

	// The default (by topic) starts checked; magma does not.
	await expect
		.element(screen.getByTestId(`palette-${DEFAULT_PREFS.mapColours}`))
		.toHaveAttribute('aria-checked', 'true');
	await expect
		.element(screen.getByTestId('palette-magma'))
		.toHaveAttribute('aria-checked', 'false');

	// Clicking a palette persists it to the store and flips the checked state.
	await screen.getByTestId('palette-magma').click();
	expect(prefsStore.prefs.mapColours).toBe('magma');
	await expect.element(screen.getByTestId('palette-magma')).toHaveAttribute('aria-checked', 'true');
	await expect
		.element(screen.getByTestId(`palette-${DEFAULT_PREFS.mapColours}`))
		.toHaveAttribute('aria-checked', 'false');
});

test('renders palette previews as discrete class swatches', async () => {
	const screen = await render(PaletteSelect);
	const strips = (id: string) => [
		...screen.getByTestId(`palette-${id}-swatches`).element().children
	];

	// By topic has no single strip: one per scale.
	expect(strips('topic')).toHaveLength(SCALES.length);
	expect(strips('magma')).toHaveLength(1);
	for (const strip of [...strips('topic'), ...strips('magma')]) {
		expect(strip.getAttribute('style')).toContain('repeat(5,');
		expect(strip.querySelectorAll('span')).toHaveLength(5);
	}
});

test('arrow keys move the chosen palette with the focus', async () => {
	const screen = await render(PaletteSelect);
	// By topic comes first.
	const next = PALETTES[0];

	await screen.getByTestId(`palette-${DEFAULT_PREFS.mapColours}`).click();
	await userEvent.keyboard('{ArrowDown}');

	await expect
		.element(screen.getByTestId(`palette-${next.id}`))
		.toHaveAttribute('aria-checked', 'true');
	await expect.element(screen.getByTestId(`palette-${next.id}`)).toHaveFocus();
	expect(prefsStore.prefs.mapColours).toBe(next.id);
});
