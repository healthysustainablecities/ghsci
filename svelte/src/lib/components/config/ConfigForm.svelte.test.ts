import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';
import { QueryClient } from '@tanstack/svelte-query';
import type { Component } from 'svelte';

// The part of the served ProjectConfig schema one generated page reads.
const SCHEMA = {
	type: 'object',
	properties: { green_space: { $ref: '#/$defs/GreenSpaceConfig' } },
	$defs: {
		GreenSpaceConfig: {
			type: 'object',
			title: 'GreenSpaceConfig',
			additionalProperties: false,
			properties: {
				ndvi_threshold: {
					default: 0.2,
					maximum: 1,
					minimum: -1,
					title: 'Greenness threshold',
					type: 'number'
				}
			}
		}
	}
};
vi.mock('#lib/api/client.js', () => ({
	api: {
		PUT: vi.fn().mockResolvedValue({ error: undefined }),
		GET: vi.fn().mockImplementation(() => Promise.resolve({ data: SCHEMA, error: undefined }))
	}
}));

import Harness from '#lib/test/EditorQueryHarness.svelte';
import ConfigForm from './ConfigForm.svelte';
import { projectStore } from '#lib/stores/project.svelte.js';
import { defaultProjectDraft } from '#lib/stores/project/defaults.js';

beforeEach(() => {
	projectStore.id = 'p1';
	projectStore.config = { ...defaultProjectDraft(), name: 'Turin', codename: 'it_turin_2026' };
});

const mount = () =>
	render(Harness, {
		props: {
			editor: ConfigForm as Component,
			client: new QueryClient(),
			props: { section: 'green_space' }
		}
	});

test('an edit is written to the draft', async () => {
	const screen = await mount();
	await screen.getByLabelText('Greenness threshold').fill('0.35');
	await vi.waitFor(() => expect(projectStore.config.green_space?.ndvi_threshold).toBe(0.35));
});

test('an edit made after the saved draft has arrived is written to it', async () => {
	// A reload paints the page from the browser's copy of the draft, then replaces the
	// whole document with the server's (`ProjectStore.applyDraft`: `this.config = merged`).
	const screen = await mount();
	await expect.element(screen.getByLabelText('Greenness threshold')).toHaveValue(0.2);
	projectStore.config = { ...defaultProjectDraft(), name: 'Turin', codename: 'it_turin_2026' };

	await screen.getByLabelText('Greenness threshold').fill('0.35');
	await vi.waitFor(() => expect(projectStore.config.green_space?.ndvi_threshold).toBe(0.35));
});

test('the form shows the saved draft when it arrives after the page', async () => {
	const screen = await mount();
	await expect.element(screen.getByLabelText('Greenness threshold')).toHaveValue(0.2);
	projectStore.config = {
		...defaultProjectDraft(),
		name: 'Turin',
		codename: 'it_turin_2026',
		green_space: { ndvi_threshold: 0.4 }
	};
	await expect.element(screen.getByLabelText('Greenness threshold')).toHaveValue(0.4);
});
