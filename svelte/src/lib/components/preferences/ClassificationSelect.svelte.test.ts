import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test } from 'vitest';
import ClassificationSelect from './ClassificationSelect.svelte';
import { prefsStore } from '#lib/stores/preferences.svelte.js';
import { DEFAULT_CLASSIFICATION } from '#lib/choropleth/index.js';

// prefsStore is a module singleton — reset it (and localStorage) before each test.
beforeEach(() => {
	localStorage.clear();
	prefsStore.setClassification({ ...DEFAULT_CLASSIFICATION });
});

test('marks the active method + class count and selecting others writes them to the store', async () => {
	const screen = await render(ClassificationSelect);

	// Defaults: quantile, 7 classes.
	await expect
		.element(screen.getByTestId('classify-method-quantile'))
		.toHaveAttribute('aria-checked', 'true');
	await expect
		.element(screen.getByTestId('classify-classes-7'))
		.toHaveAttribute('aria-checked', 'true');

	// Switch method → natural breaks; persisted + reflected.
	await screen.getByTestId('classify-method-natural').click();
	expect(prefsStore.prefs.classification.method).toBe('natural');
	await expect
		.element(screen.getByTestId('classify-method-natural'))
		.toHaveAttribute('aria-checked', 'true');

	// Switch class count → 5; persisted + reflected, and method is unchanged.
	await screen.getByTestId('classify-classes-5').click();
	expect(prefsStore.prefs.classification.classes).toBe(5);
	expect(prefsStore.prefs.classification.method).toBe('natural');
	await expect
		.element(screen.getByTestId('classify-classes-7'))
		.toHaveAttribute('aria-checked', 'false');
});
