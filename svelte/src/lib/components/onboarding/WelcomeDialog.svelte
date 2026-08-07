<script lang="ts">
	import { projectPath } from '$lib/nav/paths';
	// First-run welcome. Opens once (gated on the onboarding flag); replayable from
	// the Help menu. The four stages render as a monochrome "route" through the
	// product (icon nodes joined by a spine), using the real nav icons. The primary
	// CTA is the single next action (label + target from nextStep). Copy is inlang
	// messages; a11y: bits-ui Dialog gives focus-trap + Esc + labelled title.
	import { Dialog } from 'bits-ui';
	import { goto } from '$app/navigation';
	import { ArrowRight, Compass } from '@lucide/svelte';
	import * as m from '$lib/paraglide/messages';
	import { buttonVariants } from '$lib/components/ui/button';
	import { cn } from '$lib/utils';
	import { ONBOARDING_STAGES, nextStep } from '$lib/onboarding/manifest';
	import { computeSignals } from '$lib/onboarding/signals';
	import { analysisStateQuery } from '$lib/api/analysis';
	import { projectIndicatorsQuery } from '$lib/api/indicators';
	import { onboardingStore } from '$lib/stores/onboarding.svelte';
	import { projectStore } from '$lib/stores/project.svelte';

	let { open = $bindable(false) }: { open?: boolean } = $props();

	const hasProject = $derived(!!projectStore.id);

	// Same shared TanStack queries the dashboard/top-bar use (same query keys →
	// no extra fetch); disabled when no project is open.
	const analysis = analysisStateQuery(() => projectStore.id);
	const indicators = projectIndicatorsQuery(() => projectStore.id);
	const signals = $derived(
		computeSignals({
			config: projectStore.config,
			analysis: analysis.data,
			indicators: indicators.data?.items,
			loading: analysis.isLoading
		})
	);
	// SOTA: the primary CTA IS the single next action — label + target both come
	// from the next incomplete step. No project → create it first; all done → the
	// dashboard. The deep-link into a Settings section is intentional: that step
	// is the genuine first task.
	const next = $derived(hasProject ? nextStep(signals) : null);
	// Only used once a project exists — the single next action. A brand-new user gets
	// the explicit example/create CTAs below instead.
	const primaryLabel = $derived(next ? (m[next.ctaKey] as () => string)() : m.welcome_cta_done());

	// Any close (Escape / overlay / Skip / CTA) marks the welcome as seen.
	function onOpenChange(nextOpen: boolean) {
		open = nextOpen;
		if (!nextOpen) onboardingStore.welcomeSeen = true;
	}

	// First run leads with the preconfigured example — one click to a project that is
	// ready to run, so the first analysis needs no setup; the root route consumes
	// `?example` and opens it. "Create your own" is secondary.
	function openExample() {
		onOpenChange(false);
		goto('/?example');
	}
	function createProject() {
		onOpenChange(false);
		goto('/?new-project');
	}
	function continueNext() {
		onOpenChange(false);
		goto(next ? projectPath(projectStore.id, next.href(signals)) : '/');
	}
</script>

<Dialog.Root bind:open {onOpenChange}>
	<Dialog.Portal>
		<Dialog.Overlay
			class="fixed inset-0 z-50 bg-black/70 backdrop-blur-sm data-[state=closed]:animate-out data-[state=open]:animate-in data-[state=closed]:fade-out-0 data-[state=open]:fade-in-0"
		/>
		<Dialog.Content
			class="bg-card text-card-foreground data-[state=open]:animate-in data-[state=open]:fade-in-0 data-[state=open]:zoom-in-95 fixed top-1/2 left-1/2 z-50 w-[calc(100%-2rem)] max-w-xl -translate-x-1/2 -translate-y-1/2 overflow-hidden rounded-2xl border shadow-2xl shadow-black/40 duration-200"
		>
			<!-- Atmosphere: a faint topographic contour + a soft corner glow. Pure CSS,
				 no assets; sits behind the header, never intercepts clicks. -->
			<div
				aria-hidden="true"
				class="pointer-events-none absolute inset-x-0 top-0 h-44"
				style="
					background:
						radial-gradient(130% 120% at 88% -25%, color-mix(in oklch, var(--primary) 12%, transparent), transparent 55%),
						repeating-radial-gradient(120% 90% at 18% -30%, transparent 0 18px, color-mix(in oklch, var(--foreground) 5%, transparent) 18px 19px);
					mask-image: linear-gradient(to bottom, black, transparent);
				"
			></div>

			<div class="relative p-7">
				<header class="space-y-3">
					<div
						class="text-muted-foreground flex items-center gap-2 text-[0.7rem] font-semibold tracking-[0.18em] uppercase"
					>
						<span
							class="bg-foreground/5 ring-border inline-flex size-6 items-center justify-center rounded-md ring-1"
						>
							<Compass class="size-3.5" />
						</span>
						{m.welcome_eyebrow()}
					</div>
					<Dialog.Title class="text-2xl font-semibold tracking-tight">
						{m.welcome_title()}
					</Dialog.Title>
					<Dialog.Description class="text-muted-foreground max-w-prose text-sm leading-relaxed">
						{m.welcome_body()}
					</Dialog.Description>
				</header>

				<!-- The route through the product: monochrome icon nodes joined by a spine. -->
				<ol class="relative mt-6 space-y-0">
					{#each ONBOARDING_STAGES as stage, i (stage.nameKey)}
						{@const Icon = stage.icon}
						{@const last = i === ONBOARDING_STAGES.length - 1}
						<li
							class="animate-in fade-in slide-in-from-left-3 fill-mode-backwards relative flex gap-4"
							style="animation-delay: {120 + i * 80}ms; animation-duration: 420ms;"
						>
							<!-- node + connector -->
							<div class="relative flex flex-col items-center">
								<span
									class="bg-foreground/[0.06] text-foreground ring-border relative z-10 inline-flex size-11 items-center justify-center rounded-xl ring-1"
								>
									<Icon class="size-5" />
								</span>
								{#if !last}
									<span class="from-border w-px flex-1 bg-gradient-to-b to-transparent"></span>
								{/if}
							</div>
							<div class="min-w-0 pt-1.5 pb-6">
								<h3 class="text-sm font-semibold tracking-tight">
									{(m[stage.nameKey] as () => string)()}
								</h3>
								<p class="text-muted-foreground mt-0.5 text-sm leading-relaxed">
									{(m[stage.descKey] as () => string)()}
								</p>
							</div>
						</li>
					{/each}
				</ol>

				<footer class="mt-2 flex justify-end">
					<!-- Buttons only, right-aligned. A "reopen from the help menu" hint used to
						 sit opposite them; as a shrinkable flex item next to three buttons it
						 collapsed into a 7-line column at this dialog width, and the Help menu
						 already carries the same "Getting started" label. -->
					<div class="flex flex-wrap items-center justify-end gap-2.5">
						<button
							type="button"
							onclick={() => onOpenChange(false)}
							class={cn(buttonVariants({ variant: 'ghost', size: 'sm' }))}
						>
							{m.welcome_skip()}
						</button>
						{#if !hasProject}
							<button
								type="button"
								onclick={createProject}
								class={cn(buttonVariants({ variant: 'outline', size: 'sm' }))}
							>
								{m.welcome_cta_create()}
							</button>
							<button
								type="button"
								onclick={openExample}
								class={cn(buttonVariants({ variant: 'default', size: 'sm' }), 'gap-1.5')}
							>
								{m.welcome_cta_example()}
								<ArrowRight
									class="size-4 transition-transform group-hover/button:translate-x-0.5"
								/>
							</button>
						{:else}
							<button
								type="button"
								onclick={continueNext}
								class={cn(buttonVariants({ variant: 'default', size: 'sm' }), 'gap-1.5')}
							>
								{primaryLabel}
								<ArrowRight
									class="size-4 transition-transform group-hover/button:translate-x-0.5"
								/>
							</button>
						{/if}
					</div>
				</footer>
			</div>
		</Dialog.Content>
	</Dialog.Portal>
</Dialog.Root>
