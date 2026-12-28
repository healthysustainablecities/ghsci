// See https://svelte.dev/docs/kit/types#app.d.ts
// for information about these interfaces
declare global {
	/** `src/ghsci/i18n/languages.json`, inlined by vite.config.ts: the app's
	 *  languages and their review status, the same list the server reads. */
	const __UI_LANGUAGES__: readonly {
		tag: string;
		status: 'stable' | 'beta' | 'preview';
	}[];

	/** `src/ghsci/colours.json`, inlined by vite.config.ts: read it through
	 *  `#lib/colours`. */
	const __COLOURS__: {
		classes: number;
		walking_distance_km: number[];
		scales: Record<import('#lib/colours').ScaleName, string[]>;
		topics: Record<string, import('#lib/colours').ScaleName>;
		metrics: Record<string, { scale: import('#lib/colours').ScaleName; range?: [number, number] }>;
		layers: Record<string, import('#lib/colours').ScaleName>;
		study_area: string;
	};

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
