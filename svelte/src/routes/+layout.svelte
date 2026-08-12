<script lang="ts">
	import '../app.css';
	import type { Snippet } from 'svelte';
	import { onMount } from 'svelte';
	import { QueryClient, QueryClientProvider } from '@tanstack/svelte-query';
	import { Toaster } from '$lib/components/ui/sonner';
	import { Spinner } from '$lib/components/ui/spinner';
	import { InlineMessage } from '$lib/components/ui/inline-message';
	import AppTopBar from '$lib/components/nav/AppTopBar.svelte';
	import WelcomeDialog from '$lib/components/onboarding/WelcomeDialog.svelte';
	import { onboardingStore } from '$lib/stores/onboarding.svelte';
	import { projectStore } from '$lib/stores/project.svelte';
	import { queryKeys } from '$lib/api/queryKeys';
	// Importing the client here guarantees the global 401 → /login middleware is
	// registered before any query runs (21_MULTI_USER.md §9.3).
	import '$lib/api/client';
	import { authStore } from '$lib/stores/auth.svelte';
	import { themeStore } from '$lib/stores/theme.svelte';
	import { IdentityBoundaryTracker, resetAllClientState } from '$lib/stores/resetAll';
	import { isAuthPath, isOnboardingSuppressed, loginUrl } from '$lib/nav/authPaths';
	import { page } from '$app/state';
	import { goto } from '$app/navigation';

	let { children }: { children: Snippet } = $props();

	// Created in component scope (NOT a module singleton) so SSR doesn't share a
	// cache across requests. Client-side it's created once for the app shell.
	// Queries are gated to the browser in lib/api/queries.ts, so nothing fetches
	// during SSR. Cross-reload persistence is handled server-side by the file
	// cache, so the client cache stays in-memory by design.
	const queryClient = new QueryClient({
		defaultOptions: {
			queries: {
				staleTime: 30_000,
				gcTime: 5 * 60_000,
				refetchOnWindowFocus: false,
				retry: 1
			}
		}
	});

	// When the draft is saved (settings changed), the computed RESULTS don't change
	// — they just become stale. So refresh ONLY the shared staleness verdict
	// (analysis-state), the single oracle every result page derives its "stale"
	// presentation from. We deliberately do NOT invalidate result/layer caches
	// here: pages keep showing prior values under a "needs updating" banner until a
	// run actually recomputes them (that's what the run-finish effect above is for).
	// `lastSavedJson` advances only on a successful PUT …/draft, so this is already
	// debounced; the sentinel skips the initial/hydrate value.
	let lastSeenSaved: string | null = null;
	$effect(() => {
		const saved = projectStore.lastSavedJson;
		const pid = projectStore.id;
		if (lastSeenSaved === null) {
			lastSeenSaved = saved;
			return;
		}
		if (saved === lastSeenSaved) return;
		lastSeenSaved = saved;
		if (pid) void queryClient.invalidateQueries({ queryKey: queryKeys.analysisState(pid) });
	});

	// First-run welcome: open while the flag is unset (the dialog sets it on
	// close). Help → "Getting started" clears the flag, which reopens it here.
	//
	// Never on the administration surface. Every route it offers — create a
	// project, open the example, continue setup — is about doing analysis, and
	// an administrator managing accounts is not doing analysis. Offering it
	// there interrupts a different job with the wrong one, and it landed on the
	// /admin reload of anyone who had not yet dismissed it elsewhere.
	let welcomeOpen = $state(false);
	$effect(() => {
		if (!onboardingStore.welcomeSeen && !isOnboardingSuppressed(page.url.pathname)) {
			welcomeOpen = true;
		}
	});

	// Session gate (21_MULTI_USER.md §9.3). Resolve /me once at mount, then
	// revalidate when the tab regains focus. `authStore.phase === 'unknown'`
	// holds the app shell behind a spinner so no query fires (and no 401 flashes
	// the login redirect) before we know who the user is.
	const identityBoundary = new IdentityBoundaryTracker();
	onMount(() => {
		void authStore.hydrate();
		const onVisible = () => {
			if (document.visibilityState === 'visible') void authStore.hydrate();
		};
		document.addEventListener('visibilitychange', onVisible);
		// Appearance: reconcile with whatever `static/theme.js` decided pre-paint,
		// then follow the OS preference (in `system` mode) and other tabs. Mounted
		// here so it also covers the (auth) routes, which nest in this layout.
		const stopTheme = themeStore.init();
		return () => {
			document.removeEventListener('visibilitychange', onVisible);
			stopTheme();
		};
	});

	// On any identity change, wipe the previous user's client state and the
	// query cache so nothing leaks across users on a shared browser.
	$effect(() => {
		// `undefined` while `/me` is outstanding — NOT `null`, which is the
		// anonymous identity. This effect runs at mount, before hydration
		// resolves; reporting anonymous there would make every reload look like
		// an anonymous → user change and wipe the signed-in user's own state.
		const id = authStore.phase === 'unknown' ? undefined : (authStore.user?.id ?? null);
		if (identityBoundary.changed(id)) resetAllClientState(queryClient);
	});

	// The (auth) group nests inside THIS layout (SvelteKit's root layout wraps
	// every route, groups included), so the shell and the gate must both stand
	// down on those routes — otherwise /login renders the app's top bar and is
	// redirected to itself forever.
	const onAuthRoute = $derived(isAuthPath(page.url.pathname));

	// `disabled` means the deployment has no auth subsystem: render the legacy
	// app untouched. `authenticated` is the normal signed-in shell. Anything
	// else with auth ON is not signed in — send them to the sign-in page rather
	// than drawing the chrome and waiting for some later request to 401.
	const showShell = $derived(authStore.phase === 'disabled' || authStore.phase === 'authenticated');

	// Resume the last-open project only once we know who is asking. The store
	// is a module singleton, so doing this in its constructor ran at import
	// time — an anonymous browser then fetched, and autosaved, the PREVIOUS
	// user's project in a 401 loop. Idempotent, so the revalidation this effect
	// re-runs on costs nothing.
	$effect(() => {
		if (showShell) projectStore.resumeIfAuthenticated();
	});

	$effect(() => {
		if (onAuthRoute) return;
		if (authStore.phase === 'anonymous' || authStore.phase === 'pending_mfa') {
			const next = page.url.pathname + page.url.search;
			void goto(loginUrl(next), { replaceState: true });
		}
	});
</script>

<QueryClientProvider client={queryClient}>
	{#if onAuthRoute}
		<!-- Sign-in / invite: no top bar, no gate. The (auth) group supplies its
			 own centred frame. -->
		{@render children()}
	{:else if !showShell}
		<!-- Boot gate: hold the shell until /me resolves, so no query fires (and no
			 401 flashes the login redirect) before we know the user.
			 A spinner is right for `unknown` — we are genuinely waiting on /me. It is
			 NOT right once we know the answer is `anonymous`: the redirect below is
			 already in flight, and a spinner that outlives it is the indefinite one a
			 logged-out visitor used to sit in front of. Render nothing then. -->
		{#if authStore.phase === 'unknown'}
			<div class="bg-background fixed inset-0 flex items-center justify-center">
				<Spinner />
			</div>
		{:else if authStore.phase === 'unavailable'}
			<div class="bg-background fixed inset-0 flex items-center justify-center p-6">
				<InlineMessage
					class="w-full max-w-lg"
					variant="error"
					title="Authentication is temporarily unavailable"
					description="The application could not verify your session. Your project data remains hidden until the connection is restored."
					actionLabel={authStore.hydrating ? 'Trying again…' : 'Try again'}
					actionDisabled={authStore.hydrating}
					onAction={() => void authStore.hydrate()}
				/>
			</div>
		{/if}
	{:else}
		<!-- App shell: a fixed top bar over a single scroll/fill region. The content
			 wrapper is `flex-1 min-h-0 overflow-auto` so full-viewport map pages (root
			 `h-full`) fill exactly with no page scroll, while tall pages scroll inside
			 it — the bar stays pinned either way (the `min-h-0` is load-bearing). -->
		<div class="bg-background fixed inset-0 flex flex-col overflow-hidden">
			<AppTopBar />
			<div class="min-h-0 flex-1 overflow-auto overscroll-contain">
				{@render children()}
			</div>
		</div>
		<WelcomeDialog bind:open={welcomeOpen} />
	{/if}
	<Toaster position="bottom-right" closeButton />
</QueryClientProvider>
