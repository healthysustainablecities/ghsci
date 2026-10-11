import { render } from 'vitest-browser-svelte';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import { QueryClient } from '@tanstack/svelte-query';

// What `/catalog/languages` offers on a deployment that previews Spanish, plus a
// beta language to show its label.
const LANGUAGES = vi.hoisted(() => ({
	items: [
		{ tag: 'en', name: 'English', dir: 'ltr', status: 'stable' },
		{ tag: 'es', name: 'español', dir: 'ltr', status: 'preview' },
		{ tag: 'pt', name: 'português', dir: 'ltr', status: 'beta' }
	]
}));
const patch = vi.hoisted(() => vi.fn());
vi.mock('#lib/api/client.js', () => ({
	api: {
		GET: vi.fn().mockResolvedValue({
			data: LANGUAGES,
			error: undefined,
			response: { status: 200 }
		}),
		PATCH: patch
	}
}));
// Reloading would end the test; the reload itself is `chooseLanguage`'s.
const chooseLanguage = vi.hoisted(() => vi.fn());
vi.mock('#lib/i18n/locale.js', async (importOriginal) => ({
	...(await importOriginal<typeof import('#lib/i18n/locale.js')>()),
	chooseLanguage
}));

import Harness from '#lib/test/EditorQueryHarness.svelte';
import LanguagePreferences from './LanguagePreferences.svelte';
import { authStore } from '#lib/stores/auth.svelte.js';

const USER = {
	id: 'u1',
	email: 'a@example.org',
	display_name: null,
	role: 'user',
	mfa_required: false,
	ui_language: null
};

beforeEach(() => {
	localStorage.clear();
	patch.mockReset();
	chooseLanguage.mockReset();
});

afterEach(() => authStore.clear());

const mount = () => render(Harness, { editor: LanguagePreferences, client: new QueryClient() });

test('each language in its own words, the browser first, unreviewed ones marked', async () => {
	const screen = await mount();
	const select = screen.getByRole('combobox', { name: 'Language of the app' });
	await expect
		.element(screen.getByRole('option', { name: 'Español · Preview' }))
		.toBeInTheDocument();
	const options = [...select.element().querySelectorAll('option')].map((o) => o.textContent);
	expect(options).toEqual([
		'Use browser language · English',
		'English',
		'Español · Preview',
		'Português · Beta'
	]);
	await expect.element(select).toHaveValue('');
	await expect.element(screen.getByText('Saved in this browser.')).toBeVisible();
	await expect.element(screen.getByText(/^Beta: reviewed/)).toBeVisible();
	await expect.element(screen.getByText(/^Preview: drafts/)).toBeVisible();
});

test('signed out, a choice is kept in this browser only', async () => {
	const screen = await mount();
	await screen.getByRole('combobox').selectOptions('es');
	await vi.waitFor(() => expect(chooseLanguage).toHaveBeenCalledWith('es'));
	expect(patch).not.toHaveBeenCalled();
});

test('signed in, the choice is saved to the account first', async () => {
	authStore.setUser(USER);
	patch.mockResolvedValue({ data: { ...USER, ui_language: 'es' }, error: undefined });
	const screen = await mount();
	await expect
		.element(screen.getByText('Saved to your account, so it follows you to other devices.'))
		.toBeVisible();
	await screen.getByRole('combobox').selectOptions('es');
	await vi.waitFor(() => expect(chooseLanguage).toHaveBeenCalledWith('es'));
	expect(patch).toHaveBeenCalledWith('/api/v1/auth/me/preferences', {
		body: { ui_language: 'es' }
	});
});

test('a choice the account refused changes nothing and says so', async () => {
	authStore.setUser(USER);
	patch.mockResolvedValue({ data: undefined, error: { code: 'unavailable' } });
	const screen = await mount();
	const select = screen.getByRole('combobox');
	await expect
		.element(screen.getByRole('option', { name: 'English', exact: true }))
		.toBeInTheDocument();
	await select.selectOptions('en');
	await expect
		.element(screen.getByText('Your language could not be saved. Try again.'))
		.toBeVisible();
	await expect.element(select).toHaveValue('');
	expect(chooseLanguage).not.toHaveBeenCalled();
});
