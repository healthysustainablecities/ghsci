<script lang="ts">
	import { projectPath } from '$lib/nav/paths';
	import { projectStore } from '$lib/stores/project.svelte';
	// Generic renderer for the getting-started checklist. Iterates the manifest
	// against the (reactive) signals snapshot — knows NOTHING about the specific
	// flow, so adding/reordering steps is a manifest edit, never a change here.
	// It groups steps (Setup / Analysis) and spotlights the single NEXT actionable
	// step so the user always sees what to do now.
	import { ArrowRight, Check, CircleDashed, X } from '@lucide/svelte';
	import * as m from '$lib/paraglide/messages';
	import { Progress } from '$lib/components/ui/progress';
	import { ONBOARDING_STEPS, nextStep } from '$lib/onboarding/manifest';
	import type { OnboardingSignals } from '$lib/onboarding/signals';
	import { onboardingStore } from '$lib/stores/onboarding.svelte';

	let { signals }: { signals: OnboardingSignals } = $props();

	// Resolve a no-arg message function by key (label/desc keys are typed
	// `keyof typeof m`, so a renamed key is a build error).
	const t = (k: keyof typeof m) => (m[k] as () => string)();

	const steps = $derived(ONBOARDING_STEPS.map((s) => ({ ...s, status: s.state(signals) })));
	const total = $derived(steps.length);
	const done = $derived(steps.filter((s) => s.status === 'done').length);
	const allDone = $derived(done === total);
	// The single "do this now" step — shared with the welcome CTA (one definition).
	const nextId = $derived(nextStep(signals)?.id);

	const groups = $derived(
		[
			{ key: 'checklist_group_setup' as const, items: steps.filter((s) => s.group === 'setup') },
			{
				key: 'checklist_group_workflow' as const,
				items: steps.filter((s) => s.group === 'workflow')
			}
		].filter((g) => g.items.length > 0)
	);

	// Auto-hide once every step is done; stay hidden once dismissed. Re-openable
	// from the Help menu (which clears the flag).
	const visible = $derived(!onboardingStore.checklistDismissed && !allDone);
</script>

{#if visible}
	<section
		class="bg-card text-card-foreground relative overflow-hidden rounded-2xl border p-5 shadow-sm"
		aria-label={t('checklist_title')}
	>
		<!-- faint corner glow to echo the welcome dialog's atmosphere -->
		<div
			aria-hidden="true"
			class="pointer-events-none absolute -top-16 -right-10 h-40 w-40 rounded-full"
			style="background: radial-gradient(circle, color-mix(in oklch, var(--primary) 14%, transparent), transparent 70%);"
		></div>

		<div class="relative flex items-start justify-between gap-3">
			<div>
				<h2 class="text-base font-semibold tracking-tight">{t('checklist_title')}</h2>
				<p class="text-muted-foreground text-sm">{t('checklist_subtitle')}</p>
			</div>
			<button
				type="button"
				onclick={() => (onboardingStore.checklistDismissed = true)}
				aria-label={t('checklist_dismiss')}
				title={t('checklist_dismiss')}
				class="text-muted-foreground hover:text-foreground focus-visible:ring-ring/60 -mt-1 inline-flex size-7 items-center justify-center rounded-md outline-none focus-visible:ring-2"
			>
				<X class="size-4" />
			</button>
		</div>

		<div class="relative mt-3 flex items-center gap-3">
			<Progress value={(100 * done) / total} class="flex-1" />
			<span class="text-muted-foreground shrink-0 text-xs font-medium tabular-nums">
				{m.checklist_progress({ done: String(done), total: String(total) })}
			</span>
		</div>

		<div class="relative mt-4 space-y-4">
			{#each groups as group (group.key)}
				<div>
					<p
						class="text-muted-foreground/70 mb-1 px-2 text-[0.68rem] font-semibold tracking-[0.12em] uppercase"
					>
						{t(group.key)}
					</p>
					<ol class="space-y-0.5">
						{#each group.items as step (step.id)}
							{@const isDone = step.status === 'done'}
							{@const isNext = step.id === nextId}
							<li>
								<a
									href={projectPath(projectStore.id, step.href(signals))}
									aria-current={isNext ? 'step' : undefined}
									class={'group/row flex items-center gap-3 rounded-xl px-2 py-2 transition-colors ' +
										(isNext ? 'bg-foreground/[0.05] ring-border ring-1' : 'hover:bg-muted/50')}
								>
									<span class="shrink-0">
										{#if isDone}
											<span
												class="bg-foreground/10 text-foreground inline-flex size-5 items-center justify-center rounded-full"
											>
												<Check class="size-3.5" />
											</span>
										{:else if isNext}
											<span
												class="bg-foreground/10 ring-foreground/25 inline-flex size-5 items-center justify-center rounded-full ring-1"
											>
												<span class="bg-foreground size-1.5 rounded-full"></span>
											</span>
										{:else if step.status === 'unknown'}
											<CircleDashed class="text-muted-foreground/40 size-5" />
										{:else}
											<span
												class="border-muted-foreground/30 inline-flex size-5 rounded-full border"
											></span>
										{/if}
									</span>
									<span class="min-w-0 flex-1">
										<span
											class={'block text-sm font-medium ' +
												(isDone ? 'text-muted-foreground line-through' : 'text-foreground')}
										>
											{t(step.labelKey)}
										</span>
										<span class="text-muted-foreground block text-xs">{t(step.descKey)}</span>
									</span>
									{#if isNext}
										<span
											class="text-foreground inline-flex shrink-0 items-center gap-1 text-xs font-medium"
										>
											{t('checklist_next')}
											<ArrowRight
												class="size-3.5 transition-transform group-hover/row:translate-x-0.5"
											/>
										</span>
									{/if}
								</a>
							</li>
						{/each}
					</ol>
				</div>
			{/each}
		</div>
	</section>
{/if}
