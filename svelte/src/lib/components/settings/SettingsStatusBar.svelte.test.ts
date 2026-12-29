import { render } from 'vitest-browser-svelte';
import { afterEach, expect, test, vi } from 'vitest';

const { needs } = vi.hoisted(() => ({ needs: vi.fn(() => [] as string[]) }));
vi.mock('#lib/settings/readiness.js', () => ({ needs }));

import SettingsStatusBar from './SettingsStatusBar.svelte';
import { currentRun } from '#lib/workflow/currentRun.svelte.js';

afterEach(() => {
	currentRun.current = null;
	needs.mockReturnValue([]);
});

const running = {
	status: { headline: 'Preparing data', ask: { kind: 'cancel', label: 'Cancel' } }
} as unknown as NonNullable<typeof currentRun.current>;

test('a run with nothing to correct or give leaves the bar empty', async () => {
	currentRun.current = running;
	const screen = await render(SettingsStatusBar);
	expect(screen.container.textContent?.trim()).toBe('');
	expect(screen.getByRole('button').elements()).toHaveLength(0);
});

test('what is still needed is named, also while a run goes', async () => {
	currentRun.current = running;
	needs.mockReturnValue(['name']);
	const screen = await render(SettingsStatusBar);
	await expect.element(screen.getByRole('link', { name: /is needed$/ })).toBeVisible();
	expect(screen.getByText('Preparing data').query()).toBeNull();
});
