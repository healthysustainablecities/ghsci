<script lang="ts">
	// The settings shell's way OUT — in both directions. Settings used to be a dead
	// end: ten sections, an autosave pill, and no link back to the project or on to
	// the analysis. The only exit was the brand wordmark, which points at `/` and
	// reaches the Overview by way of the resume pointer, i.e. by accident.
	//
	// It states the next action and nothing else. No counter and no bar: the sidebar
	// already carries `n/N` and the meter, and a second denominator down here is
	// exactly the disagreement those surfaces were consolidated to end.
	//
	// PURE — props in, links out. The layout owns the store reads, so this renders
	// standalone in a test with a hand-built readiness object.
	import { ArrowLeft, ArrowRight } from '@lucide/svelte';
	import { projectPath } from '$lib/nav/paths';
	import type { ProjectReadiness } from '$lib/settings/readiness';

	let {
		projectId,
		readiness,
		currentSlug = ''
	}: {
		projectId: string;
		readiness: ProjectReadiness;
		/** The section being edited right now, excluded from "what's next" — the
		 *  footer must never point at the page it is rendered on. */
		currentSlug?: string;
	} = $props();

	const remaining = $derived(readiness.missingRequired.filter((s) => s.slug !== currentSlug));
	const next = $derived(remaining[0] ?? null);
</script>

{#if projectId}
	<section
		class="text-muted-foreground flex flex-wrap items-center justify-between gap-x-4 gap-y-2 border-t pt-4 text-sm"
		data-testid="settings-next-step"
		aria-label="Setup navigation"
	>
		<a
			href={projectPath(projectId)}
			class="hover:text-foreground inline-flex items-center gap-1.5 transition-colors"
		>
			<ArrowLeft class="size-4" aria-hidden="true" />
			Project overview
		</a>

		{#if next}
			<a
				href={projectPath(projectId, next.href)}
				data-testid="settings-next-action"
				class="text-foreground hover:text-primary inline-flex items-center gap-1.5 font-medium transition-colors"
			>
				Next: {next.label}
				<ArrowRight class="size-4" aria-hidden="true" />
			</a>
		{:else if !readiness.complete}
			<!-- The only gap left IS this page, so there is nowhere forward to point.
				 Saying so beats a link back to where the user already stands — and
				 `readiness` is derived from the draft, so finishing the section flips
				 this to the Analysis link in place, with no navigation. -->
			<span>Finish this section to complete setup.</span>
		{:else}
			<span class="inline-flex items-center gap-3">
				<span>Setup complete</span>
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
					Go to Analysis
					<ArrowRight class="size-4" aria-hidden="true" />
				</a>
			</span>
		{/if}
	</section>
{/if}
