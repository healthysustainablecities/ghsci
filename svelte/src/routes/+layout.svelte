<script module lang="ts">
	const loadRunHost = () => import('#lib/workflow/RunHost.svelte');
	const loadRunPanel = () => import('#lib/components/workflow/RunPanel.svelte');
</script>

<script lang="ts">
	import '../app.css';
	import type { Snippet } from 'svelte';
	import { onMount } from 'svelte';
	import { QueryClientProvider } from '@tanstack/svelte-query';
	import { Toaster } from '#lib/components/ui/sonner/index.js';
	import { LoadingState } from '#lib/components/ui/loading-state/index.js';
	import { InlineMessage } from '#lib/components/ui/inline-message/index.js';
	import DeferredComponent from '#lib/components/DeferredComponent.svelte';
	import AppTopBar from '#lib/components/nav/AppTopBar.svelte';
	import { currentRun } from '#lib/workflow/currentRun.svelte.js';
	import { mapStage } from '#lib/components/map/mapStage.svelte.js';
	import { projectStore } from '#lib/stores/project.svelte.js';
	import { createAppQueryClient } from '#lib/api/queryClient.js';
	import { queryKeys } from '#lib/api/queryKeys.js';
	// Importing the client here guarantees the global 401 → /login middleware is
	// registered before any query runs (21_MULTI_USER.md §9.3).
	import '#lib/api/client.js';
	import { authStore } from '#lib/stores/auth.svelte.js';
	import { themeStore } from '#lib/stores/theme.svelte.js';
	import { IdentityBoundaryTracker, resetAllClientState } from '#lib/stores/resetAll.js';
	import { isAuthPath, loginUrl } from '#lib/nav/authPaths.js';
	import { reloadsOntoNewDeployment } from '#lib/nav/deployment.js';
	import { navigating, page, updated } from '$app/state';
	import { beforeNavigate, goto, onNavigate } from '$app/navigation';
	import { projectRouteOf } from '#lib/nav/paths.js';
	import { atMost, warmPage } from '#lib/nav/warm.js';
	import { WIDE_SCREEN } from '#lib/utils.js';
	import { MediaQuery } from 'svelte/reactivity';
	import { getLocale, getTextDirection } from '#lib/paraglide/runtime.js';
	import * as m from '#lib/paraglide/messages.js';

	let { children }: { children: Snippet } = $props();

	const queryClient = createAppQueryClient();

	// When the draft is saved (settings changed), the computed RESULTS don't change
	// — they just become stale. So refresh ONLY the shared staleness verdict
	// (analysis-state), the single oracle every result page derives its "stale"
	// presentation from. We deliberately do NOT invalidate result/layer caches
	// here: pages keep showing prior values under a "needs updating" banner until a
	// run actually recomputes them.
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
		if (pid) {
			void queryClient.invalidateQueries({ queryKey: queryKeys.analysisState(pid) });
			// The top bar reads each phase's freshness from the workflow state, which
			// is polled only while a run is active: without this it keeps "Results
			// ready" (and no run command) after an edit that made the results stale.
			void queryClient.invalidateQueries({ queryKey: queryKeys.projectWorkflowState(pid) });
		}
	});

	// Session gate (21_MULTI_USER.md §9.3). Resolve /me once at mount, then
	// revalidate when the tab regains focus. `authStore.phase === 'unknown'`
	// holds the app shell behind a spinner so no query fires (and no 401 flashes
	// the login redirect) before we know who the user is.
	const identityBoundary = new IdentityBoundaryTracker();
	onMount(() => {
		document.documentElement.lang = getLocale();
		document.documentElement.dir = getTextDirection();
		void authStore.hydrate();
		// Appearance: reconcile with whatever `static/theme.js` decided pre-paint,
		// then follow the OS preference (in `system` mode) and other tabs. Mounted
		// here so it also covers the (auth) routes, which nest in this layout.
		return themeStore.init();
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

	beforeNavigate((navigation) => {
		const state = { updated: updated.current, draftSynced: projectStore.syncStatus === 'synced' };
		if (navigation.to && reloadsOntoNewDeployment(navigation, state)) {
			location.href = navigation.to.url.href;
		}
	});

	/** The project whose run the top bar and the panel show: the open one, on every page
	 *  but those of another project, where its run would act on that address
	 *  (`?autorun`, `?panel`). */
	const runProject = $derived.by(() => {
		const { id } = projectStore;
		const named = projectRouteOf(page.url.pathname).projectId;
		return !projectStore.resuming && (!named || named === id) ? id : '';
	});

	const wide = new MediaQuery(WIDE_SCREEN, true);

	// The page on screen stays until the next one can be drawn whole, for a while at
	// most; the line under the top bar says that something is on its way.
	let moves = 0;
	/** On the way from one project to another: the settings on screen take no more edits,
	 *  which would reach neither. */
	const leaving = $derived.by(() => {
		const next = navigating.to && projectRouteOf(navigating.to.url.pathname).projectId;
		const current = projectRouteOf(page.url.pathname).projectId;
		return !!next && !!current && next !== current;
	});
	onNavigate(async ({ from, to, shallow }) => {
		if (shallow) return;
		const move = ++moves;
		if (from?.url.pathname === to?.url.pathname) return;
		const { projectId, section } = projectRouteOf(to?.url.pathname ?? '');
		if (!projectId || !showShell) return;
		const opens = projectId !== projectStore.id;
		const draft = opens
			? projectStore.readDraft(projectId).catch(() => null)
			: Promise.resolve({ config: projectStore.config });
		const config = draft.then((read) => read?.config ?? null);
		await atMost(Promise.all([draft, warmPage(queryClient, projectId, section, config)]));
		// An edit on the page being left. Where it takes too long or is refused, the
		// project layout sees to it (`open`).
		const sent = !opens || (await atMost(projectStore.saved()));
		// Overtaken by another click: SvelteKit would still put this page up, late and
		// under the other's address, so this one never goes on.
		if (move !== moves) return new Promise<void>(() => {});
		const read = opens && sent && (await Promise.race([draft, null]));
		if (read && 'version' in read) projectStore.standBy(projectId, read);
	});

	$effect(() => {
		if (onAuthRoute) return;
		if (authStore.phase === 'anonymous' || authStore.phase === 'pending_mfa') {
			const next = page.url.pathname + page.url.search;
			void goto(loginUrl(next), { replace: true });
		}
	});
</script>

<svelte:document
	onvisibilitychange={() => {
		if (document.visibilityState === 'visible') void authStore.hydrate();
	}}
/>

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
			<main class="bg-background fixed inset-0 flex items-center justify-center">
				<LoadingState message={m.loading()} />
			</main>
		{:else if authStore.phase === 'unavailable'}
			<main class="bg-background fixed inset-0 flex items-center justify-center p-6">
				<InlineMessage
					class="w-full max-w-lg"
					variant="error"
					title={m.auth_unavailable_title()}
					description={m.auth_unavailable_description()}
					actionLabel={authStore.hydrating ? m.trying_again() : m.try_again()}
					actionDisabled={authStore.hydrating}
					onAction={() => void authStore.hydrate()}
				/>
			</main>
		{/if}
	{:else}
		<!-- App shell: a fixed top bar over a single scroll/fill region. The content
			 wrapper is `flex-1 min-h-0 overflow-auto` so full-viewport map pages (root
			 `h-full`) fill exactly with no page scroll, while tall pages scroll inside
			 it — the bar stays pinned either way (the `min-h-0` is load-bearing). -->
		<div class="bg-background fixed inset-0 flex flex-col overflow-hidden">
			<a
				href="#main-content"
				class="bg-background text-foreground focus:ring-ring fixed top-2 left-2 z-[100] -translate-y-16 rounded-md px-3 py-2 text-sm font-medium shadow-lg focus:translate-y-0 focus:ring-2 focus:outline-hidden"
			>
				{m.skip_to_main()}
			</a>
			<AppTopBar />
			<div class="relative flex min-h-0 flex-1">
				<main
					id="main-content"
					tabindex="-1"
					inert={leaving}
					class="min-w-0 flex-1 overflow-auto overscroll-contain focus:outline-hidden"
				>
					{#if runProject}
						<!-- One for each open project: it draws nothing. -->
						{#key runProject}
							<DeferredComponent
								load={loadRunHost}
								props={{ projectId: runProject }}
								failureTitle={m.run_status_failed()}
							>
								{#snippet pending()}{/snippet}
							</DeferredComponent>
						{/key}
					{/if}
					{@render children()}
				</main>
				<!-- Here and not in a page, so that it stays open from page to page. -->
				{#if currentRun.current && currentRun.panelOpen}
					{#key currentRun.current}
						{#if currentRun.current}
							<DeferredComponent
								load={loadRunPanel}
								props={{ run: currentRun.current, inert: leaving }}
								failureTitle={m.run_details_failed()}
								failureClass="wrap-anywhere bg-card absolute inset-y-0 right-0 z-40 w-100 max-w-full border-l"
							>
								{#snippet pending()}{/snippet}
							</DeferredComponent>
						{/if}
					{/key}
				{/if}
			</div>
			<!-- The map the project pages share: there from the first page that has it on. -->
			<mapStage.component />
		</div>
	{/if}
	<!-- Away from the run panel, whose commands are at its foot. -->
	<Toaster
		position={!currentRun.panelOpen ? 'bottom-right' : wide.current ? 'bottom-left' : 'top-center'}
		closeButton
	/>
</QueryClientProvider>
