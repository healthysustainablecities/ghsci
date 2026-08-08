<script lang="ts">
	import '../app.css';
	import type { Snippet } from 'svelte';
	import { onMount } from 'svelte';
	import { QueryClient, QueryClientProvider } from '@tanstack/svelte-query';
	import { Toaster } from '$lib/components/ui/sonner';
	import { Spinner } from '$lib/components/ui/spinner';
	import AppTopBar from '$lib/components/nav/AppTopBar.svelte';
	import WelcomeDialog from '$lib/components/onboarding/WelcomeDialog.svelte';
	import { onboardingStore } from '$lib/stores/onboarding.svelte';
	import { projectStore } from '$lib/stores/project.svelte';
	import { queryKeys } from '$lib/api/queryKeys';
	// Importing the client here guarantees the global 401 → /login middleware is
	// registered before any query runs (21_MULTI_USER.md §9.3).
	import '$lib/api/client';
	import { authStore } from '$lib/stores/auth.svelte';
	import { resetAllClientState } from '$lib/stores/resetAll';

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
	let welcomeOpen = $state(false);
	$effect(() => {
		if (!onboardingStore.welcomeSeen) welcomeOpen = true;
	});

	// Session gate (21_MULTI_USER.md §9.3). Resolve /me once at mount, then
	// revalidate when the tab regains focus. `authStore.phase === 'unknown'`
	// holds the app shell behind a spinner so no query fires (and no 401 flashes
	// the login redirect) before we know who the user is.
	let lastIdentity: string | null = null;
	onMount(() => {
		void authStore.hydrate();
		const onVisible = () => {
			if (document.visibilityState === 'visible') void authStore.hydrate();
		};
		document.addEventListener('visibilitychange', onVisible);
		return () => document.removeEventListener('visibilitychange', onVisible);
	});

	// On any identity change, wipe the previous user's client state and the
	// query cache so nothing leaks across users on a shared browser.
	$effect(() => {
		const id = authStore.user?.id ?? null;
		if (lastIdentity !== null && id !== lastIdentity) {
			resetAllClientState(queryClient);
			projectStore.close();
		}
		lastIdentity = id;
	});
</script>

<QueryClientProvider client={queryClient}>
	{#if authStore.phase === 'unknown'}
		<!-- Boot gate: hold the shell until /me resolves, so no query fires (and no
			 401 flashes the login redirect) before we know the user. -->
		<div class="bg-background fixed inset-0 flex items-center justify-center">
			<Spinner />
		</div>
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
