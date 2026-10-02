import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test } from 'vitest';

import LayerStyleMenu from './LayerStyleMenu.svelte';
import { prefsStore } from '#lib/stores/preferences.svelte.js';

beforeEach(() => {
	prefsStore.resetLayer('network');
	prefsStore.resetLayer('poi');
});

const lineStyle = { color: '#737373', size: 1, opacity: 1 };

test('a typed size is clamped to the render kind and written as an override', async () => {
	const screen = await render(LayerStyleMenu, {
		slug: 'network',
		label: 'Street network',
		renderAs: 'line' as const,
		style: lineStyle
	});

	await screen.getByTestId('layer-style-network').click();
	// 40 is far outside a line's 0.25–8px range; the editor must not persist it.
	await screen.getByTestId('layer-size-network').fill('40');
	// `bubbles` matters: Svelte 5 delegates `change` from the root, so a
	// non-bubbling event never reaches the handler.
	await screen
		.getByTestId('layer-size-network')
		.element()
		.dispatchEvent(new Event('change', { bubbles: true }));

	expect(prefsStore.prefs.layers.network?.size).toBe(8);
});

test('reset appears only for an overridden layer and clears it', async () => {
	const screen = await render(LayerStyleMenu, {
		slug: 'poi',
		label: 'Points of interest',
		renderAs: 'circle' as const,
		style: { color: '#ef4444', size: 4, opacity: 0.9 },
		overridden: true
	});

	await screen.getByTestId('layer-style-poi').click();
	prefsStore.setLayerStyle('poi', { size: 9 });
	await screen.getByTestId('layer-style-reset-poi').click();

	expect(prefsStore.prefs.layers.poi).toBeUndefined();
});
