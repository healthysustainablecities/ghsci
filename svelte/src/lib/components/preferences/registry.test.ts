import { afterEach, expect, test } from 'vitest';
import { authStore } from '#lib/stores/auth.svelte.js';
import { PREFERENCE_GROUPS } from './registry';

const shown = () => PREFERENCE_GROUPS.filter((group) => !group.hidden).map(({ id }) => id);

afterEach(() => authStore.clear());

test('without an account, the theme is set in Preferences', () => {
	authStore.clear();
	expect(shown()).toEqual(['language', 'appearance']);
});

test('signed in, the account menu has the theme, so Preferences does not', () => {
	authStore.setUser({
		id: 'u1',
		email: 'a@example.org',
		display_name: null,
		role: 'member',
		mfa_required: false,
		ui_language: null
	});
	expect(shown()).toEqual(['language', 'tokens', 'account']);
});
