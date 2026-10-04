// SvelteKit polls `_app/version.json` and flags a newer deployment, but it only
// reloads by itself when a navigation fails to load an old chunk. nginx keeps
// every release's chunks, so that never happens here: a tab left open would run
// the old app until it is closed. The root layout moves it onto the new one at
// the next page change instead.

type Place = { url: { pathname: string } } | null;

export function reloadsOntoNewDeployment(
	navigation: { willUnload: boolean; from: Place; to: Place },
	{ updated, draftSynced }: { updated: boolean; draftSynced: boolean }
): boolean {
	const { willUnload, from, to } = navigation;
	return (
		updated &&
		// A full load drops the draft edits still waiting to be saved.
		draftSynced &&
		// The browser is leaving already.
		!willUnload &&
		!!to &&
		// A query change (a panel opening, a table re-sorting) stays where it is.
		to.url.pathname !== from?.url.pathname
	);
}
