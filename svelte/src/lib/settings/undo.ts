import { toast } from 'svelte-sonner';
import * as m from '#lib/paraglide/messages.js';
import { projectStore } from '#lib/stores/project.svelte.js';

// One at a time: only the last removal still knows its place.
const TOAST = 'undo-removal';

/** Says what was removed from the settings and offers it back. Undo belongs to the
 *  settings it was removed from: with others open, it does nothing. */
export function offerUndo(message: string, restore: () => void): void {
	const { config } = projectStore;
	toast.success(message, {
		id: TOAST,
		duration: 10_000,
		action: {
			label: m.undo(),
			onClick: () => {
				if (projectStore.config === config) restore();
			}
		}
	});
}

/** What was removed no longer fits: something else took its place. */
export function withdrawUndo(): void {
	toast.dismiss(TOAST);
}
