<script lang="ts" module>
	export interface ShellSection {
		href: string;
		label: string;
		/** A word on what the section still needs; `quiet` when nothing does. */
		status?: { label: string; quiet?: boolean };
	}
</script>

<script lang="ts">
	// The frame of a project's Settings and of Preferences: a page per section, the
	// list of them beside it, and a strip at the top with the way out.
	//
	// The list needs a column of its own, so from `lg` it is a sidebar. Below that it
	// would fill the first screen and push the section under it: there the strip
	// holds one button, named after the section, that opens the same list.
	import { page } from '$app/state';
	import { ArrowLeft, ChevronRight, ChevronsUpDown } from '@lucide/svelte';
	import { buttonVariants } from '#lib/components/ui/button/index.js';
	import * as Popover from '#lib/components/ui/popover/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { cn } from '#lib/utils.js';
	import type { Snippet } from 'svelte';

	let {
		title,
		back,
		sections,
		listLabel,
		listHead,
		status,
		footer,
		children
	}: {
		title: string;
		/** The way out. */
		back: { href: string; label: string };
		sections: readonly ShellSection[];
		/** What the list is called. */
		listLabel: string;
		/** Above the list. */
		listHead?: Snippet;
		/** At the end of the strip. */
		status?: Snippet;
		/** Pinned to the bottom of the pane. */
		footer?: Snippet;
		children: Snippet;
	} = $props();

	let open = $state(false);
	const path = $derived(page.url.pathname);
	const current = $derived(
		sections.find(({ href }) => path === href || path.startsWith(`${href}/`))
	);
</script>

{#snippet list()}
	{@render listHead?.()}
	<ul class="space-y-1">
		{#each sections as section (section.label)}
			{@const active = section === current}
			<li>
				<a
					href={section.href}
					aria-current={active ? 'page' : undefined}
					aria-label={section.status
						? m.settings_section_aria({ section: section.label, status: section.status.label })
						: section.label}
					onclick={() => (open = false)}
					class={cn(
						'flex items-center justify-between gap-2 rounded-md px-3 py-2 text-sm transition-colors max-lg:min-h-11',
						active
							? 'bg-primary text-primary-foreground font-medium'
							: 'text-muted-foreground hover:bg-accent hover:text-accent-foreground'
					)}
				>
					<!-- Wraps rather than truncates: a section's name is longer in some
						 languages ("Transporte público" beside its badge). -->
					<span class="min-w-0">{section.label}</span>
					{#if section.status}
						<!-- aria-hidden: the link's own name already carries it. -->
						<span
							aria-hidden="true"
							class={cn(
								'shrink-0 rounded-full px-1.5 text-2xs font-medium',
								active
									? 'text-primary-foreground/80'
									: section.status.quiet
										? 'text-muted-foreground'
										: 'bg-attention/15 text-attention-foreground'
							)}
						>
							{section.status.label}
						</span>
					{/if}
				</a>
			</li>
		{/each}
	</ul>
{/snippet}

<!-- `min-h-full` + `flex-col`: `<main>` is the app's only scroll pane, so the strip and
	 the footer stick to it. The middle takes `flex-1` so a short section still pushes the
	 footer to the bottom of the pane. -->
<div class="flex min-h-full flex-col">
	<div
		class="bg-background/95 supports-[backdrop-filter]:bg-background/80 sticky top-0 z-20 border-b backdrop-blur"
	>
		<div
			class="mx-auto flex h-11 w-full max-w-6xl pointer-coarse:h-13 items-center gap-2 px-4 text-sm sm:gap-3 sm:px-6"
		>
			<nav aria-label={m.settings_breadcrumb_label()} class="flex shrink-0 items-center gap-1.5">
				<a
					href={back.href}
					data-testid="settings-breadcrumb-back"
					class="text-muted-foreground hover:text-foreground flex items-center transition-colors max-lg:-ml-2 max-lg:size-9 max-lg:justify-center pointer-coarse:max-lg:size-11"
				>
					<ArrowLeft class="size-4 lg:hidden" aria-hidden="true" />
					<span class="max-lg:sr-only">{back.label}</span>
				</a>
				<ChevronRight
					class="text-muted-foreground/60 size-3.5 shrink-0 max-lg:hidden"
					aria-hidden="true"
				/>
				<span class="text-muted-foreground max-lg:hidden">{title}</span>
				{#if current}
					<ChevronRight
						class="text-muted-foreground/60 size-3.5 shrink-0 max-lg:hidden"
						aria-hidden="true"
					/>
					<!-- Not a link: a link to where you already stand is a dead control. -->
					<span class="text-foreground font-medium max-lg:hidden" aria-current="page">
						{current.label}
					</span>
				{/if}
			</nav>

			<Popover.Root bind:open>
				<Popover.Trigger
					aria-label={current ? `${listLabel}: ${current.label}` : listLabel}
					class={cn(
						buttonVariants({ variant: 'outline', size: 'sm' }),
						'h-9 min-w-0 flex-1 justify-between px-2 sm:max-w-72 sm:px-3 lg:hidden'
					)}
				>
					<span class="truncate">{current?.label ?? title}</span>
					<ChevronsUpDown class="text-muted-foreground" aria-hidden="true" />
				</Popover.Trigger>
				<Popover.Content
					align="start"
					class="max-h-(--bits-popover-content-available-height) w-(--bits-popover-anchor-width) min-w-64 overflow-y-auto p-2"
				>
					<nav aria-label={listLabel} class="space-y-3">{@render list()}</nav>
				</Popover.Content>
			</Popover.Root>

			{#if status}
				<div class="ml-auto shrink-0">{@render status()}</div>
			{/if}
		</div>
	</div>

	<div class="mx-auto flex w-full max-w-6xl flex-1 gap-8 px-4 pt-5 pb-10 sm:px-6 lg:pt-8">
		<!-- Its own scrollbar: the sections and the meter can outgrow a short window. -->
		<nav
			class="sticky top-11 pointer-coarse:top-13 max-h-[calc(100dvh-8rem)] w-52 shrink-0 space-y-5 self-start overflow-y-auto max-lg:hidden"
			aria-label={listLabel}
		>
			{@render list()}
		</nav>

		<div class="min-w-0 flex-1 space-y-4">
			{@render children()}
		</div>
	</div>

	{@render footer?.()}
</div>
