// The per-page action slot for the app top bar. A page injects a Snippet of its
// primary action(s) (e.g. "Compute indicators", "Refresh sources") which the bar
// renders on its right side — so there is ONE app bar, with the page action in a
// consistent place.
//
// A module-singleton runes store (not context) so the bar — an ancestor of the
// page in the layout tree — can read what a descendant set without a provider
// above both. Safe under `ssr=false` (no server render to share state across), and
// matches the house style (`projectStore`, `prefsStore`).
//
// The Snippet is a closure over its DEFINING component (the page), so even though
// the bar renders it, it still reactively tracks the page's runes — e.g. a
// `disabled={running}` button stays live. Each page registers in a mount `$effect`
// (`topbar.set(actions); return () => topbar.clear()`); pages with no action
// `topbar.clear()` on mount so a stale snippet can't linger across navigation.
import type { Snippet } from 'svelte';

class TopbarActions {
	current = $state<Snippet | null>(null);

	set(snippet: Snippet): void {
		this.current = snippet;
	}

	clear(): void {
		this.current = null;
	}
}

export const topbar = new TopbarActions();
