// See https://svelte.dev/docs/kit/types#app.d.ts
// for information about these interfaces
declare global {
	/** `src/ghsci/i18n/languages.json`, inlined by vite.config.ts: the app's
	 *  languages and their review status, the same list the server reads. */
	const __UI_LANGUAGES__: readonly {
		tag: string;
		status: 'stable' | 'beta' | 'preview';
	}[];

	namespace App {
		// interface Error {}
		// interface Locals {}
		// interface PageData {}
		interface PageState {
			/** The New project dialog is open (shallow routing on `/`): Back closes it. */
			newProject?: boolean;
		}
		// interface Platform {}
	}
}

export {};
