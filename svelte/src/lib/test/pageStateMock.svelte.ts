// A REACTIVE stand-in for `$app/state`'s `page.state` and the shallow-routing
// `pushState` / `replaceState`, for components that open a dialog through
// `page.state` (the projects page's New project). A module, not `vi.hoisted`, for
// the reason `#lib/admin/routeMock.svelte.ts` gives: a rune cannot live there.
export const pageStateMock = $state<{ state: App.PageState }>({ state: {} });

export function pushStateMock(_url: string, state: App.PageState): void {
	pageStateMock.state = state;
}

export function replaceStateMock(_url: string, state: App.PageState): void {
	pageStateMock.state = state;
}
