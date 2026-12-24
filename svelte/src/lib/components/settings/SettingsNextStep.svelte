<script lang="ts">
	// The settings shell's way FORWARD. Pinned to the bottom of the scroll pane,
	// because it is the primary path through setup and an action that costs 1314px
	// of scrolling to find (Indicators) is not a primary action. Back-navigation
	// left this bar for the breadcrumb at the top: one strip carrying both
	// directions put each of them where only one belongs.
	//
	// It states the next action and nothing else. No counter and no bar: the
	// sidebar carries `n/N` and the meter, and is sticky, so the two are on screen
	// together — which is what makes a second denominator down here redundant
	// rather than merely duplicated.
	//
	// PURE — props in, links out. The layout owns the store reads, so this renders
	// standalone in a test with a hand-built readiness object.
	import { ArrowRight } from '@lucide/svelte';
	import { projectPath } from '#lib/nav/paths.js';
	import type { ProjectReadiness } from '#lib/settings/readiness.js';
	import * as m from '#lib/paraglide/messages.js';

	let {
		projectId,
		readiness,
		currentSlug = ''
	}: {
		projectId: string;
		readiness: ProjectReadiness;
		/** The section being edited right now, excluded from "what's next" — the
		 *  bar must never point at the page it is rendered on. */
		currentSlug?: string;
	} = $props();

	const remaining = $derived(readiness.missingRequired.filter((s) => s.slug !== currentSlug));
	const next = $derived(remaining[0] ?? null);
</script>

{#if projectId}
	<div
		class="bg-background/95 supports-[backdrop-filter]:bg-background/80 sticky bottom-0 z-20 border-t backdrop-blur"
		data-testid="settings-next-step"
	>
		<nav
			aria-label={m.settings_next_step_label()}
			class="text-muted-foreground mx-auto flex min-h-11 max-w-6xl flex-wrap items-center justify-end gap-x-4 gap-y-1 px-4 text-sm sm:px-6"
		>
			{#if next}
				<a
					href={projectPath(projectId, next.href)}
					data-testid="settings-next-action"
					class="text-foreground hover:text-primary inline-flex items-center gap-1.5 font-medium transition-colors"
				>
					{m.settings_next_step_next({ section: next.label })}
					<ArrowRight class="size-4" aria-hidden="true" />
				</a>
			{:else if !readiness.complete}
				<!-- The only gap left IS this page, so there is nowhere forward to point.
					 Saying so beats a link back to where the user already stands — and
					 `readiness` is derived from the draft, so finishing the section flips
					 this to the Analysis link in place, with no navigation. -->
				<span>{m.settings_next_step_finish_here()}</span>
			{:else}
				<span class="inline-flex items-center gap-3">
					<span>{m.settings_next_step_complete()}</span>
					<a
						href={projectPath(projectId, 'analysis')}
						data-testid="settings-next-action"
						class="text-foreground hover:text-primary inline-flex items-center gap-1.5 font-medium transition-colors"
					>
						<!-- "Go to Analysis", never "Run analysis". A link that reads like a
							 command must START the job — the Overview's run CTA does, by carrying
							 `?autorun=1` — and this one does not: it only opens the page, where the
							 command is labelled from `analysis.overall_status` and chosen there.
							 Naming it here would promise a run this link has no state to plan. -->
						{m.settings_next_step_analysis()}
						<ArrowRight class="size-4" aria-hidden="true" />
					</a>
				</span>
			{/if}
		</nav>
	</div>
{/if}
