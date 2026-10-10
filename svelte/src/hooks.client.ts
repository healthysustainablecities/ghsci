import type { HandleClientError } from '@sveltejs/kit/hooks';
import { registerLocaleStrategies } from '#lib/i18n/locale.js';

// Before anything renders a message: how the app picks its language.
registerLocaleStrategies();

// SvelteKit 3 hands every <svelte:boundary> the App.Error this returns, not the
// thrown value, and without a hook that is a bare "Internal Error". Keep the
// thrown message so RenderFailure can say what broke. The console line is what
// the default hook logged, and what the e2e console guard reads.
export const handleError: HandleClientError = ({ kind, error }) => {
	if (kind !== 'unknown') return;
	console.error(error);
	return { message: error instanceof Error ? error.message : String(error) };
};
