<script lang="ts">
	import { Loader2, X } from '@lucide/svelte';
	import type { components } from '#lib/api/schema.js';
	import { Badge } from '#lib/components/ui/badge/index.js';
	import { Button, buttonVariants } from '#lib/components/ui/button/index.js';
	import { projectPath } from '#lib/nav/paths.js';
	import * as m from '#lib/paraglide/messages.js';
	import { cn } from '#lib/utils.js';

	export type ExampleTemplate = components['schemas']['TemplateSummary'];

	// The built-in example, in the three places it is offered: a compact row above
	// the projects (dismissible), a card beside the create form when there are no
	// projects, and a summary inside the New project dialog. Using it makes the caller's own copy at once: copying writes one
	// project row and starts nothing, so there is no confirmation step to put in
	// front of it. A template the caller already copied opens that copy instead.
	let {
		template,
		countryName,
		owned,
		creating = false,
		deleting = false,
		variant,
		oncreate,
		onhide
	}: {
		template: ExampleTemplate;
		countryName: string | null;
		owned: { project_id: string } | null;
		creating?: boolean;
		/** The caller's previous copy is still being deleted: the server refuses a
		 *  new one until that lands, so the action waits rather than failing. */
		deleting?: boolean;
		variant: 'row' | 'card' | 'summary';
		oncreate: () => void;
		onhide?: () => void;
	} = $props();

	const meta = $derived(
		[countryName ?? template.country_code, template.target_year].filter(Boolean).join(' · ')
	);
	const preview = $derived(`/api/v1/templates/${encodeURIComponent(template.id)}/preview.svg`);
	const thumb =
		'bg-muted bg-[radial-gradient(var(--color-border)_1px,transparent_1px)] bg-[size:12px_12px] shrink-0 overflow-hidden';
</script>

{#snippet action(primary: boolean)}
	{#if owned}
		<a
			href={projectPath(owned.project_id)}
			class={buttonVariants({ variant: primary ? 'default' : 'outline' })}
		>
			{m.example_open_copy()}
		</a>
	{:else}
		<Button
			variant={primary ? 'default' : 'outline'}
			disabled={creating || deleting}
			aria-busy={creating || deleting}
			onclick={oncreate}
		>
			{#if creating || deleting}
				<Loader2 class="size-4 animate-spin" aria-hidden="true" />
			{/if}
			{deleting ? m.example_deleting() : creating ? m.example_creating() : m.example_use()}
		</Button>
	{/if}
{/snippet}

{#if variant === 'row'}
	<section
		aria-labelledby="example-row-name"
		class="bg-card text-card-foreground flex flex-wrap items-center gap-3.5 rounded-2xl border p-2 shadow-sm"
	>
		<div class={cn(thumb, 'h-12 w-18 rounded-lg border')}>
			<img src={preview} alt="" class="size-full object-contain p-1" />
		</div>
		<div class="min-w-0 flex-[1_1_16rem]">
			<p class="flex items-center gap-2">
				<span id="example-row-name" class="truncate text-sm font-medium">{template.name}</span>
				<Badge variant="secondary">{m.example_badge()}</Badge>
			</p>
			<p class="text-muted-foreground text-xs">{m.example_lede()}</p>
		</div>
		{@render action(false)}
		{#if onhide}
			<Button
				variant="ghost"
				size="icon-sm"
				class="text-muted-foreground"
				aria-label={m.example_hide()}
				title={m.example_hide_hint()}
				onclick={onhide}
			>
				<X aria-hidden="true" />
			</Button>
		{/if}
	</section>
{:else if variant === 'card'}
	<article
		aria-labelledby="example-card-name"
		class="bg-card text-card-foreground flex flex-col overflow-hidden rounded-2xl border shadow-sm"
	>
		<div class={cn(thumb, 'aspect-video border-b p-3.5')}>
			<img src={preview} alt="" class="size-full object-contain" />
		</div>
		<div class="flex flex-1 flex-col gap-1.5 p-5 pt-4">
			<Badge variant="secondary" class="self-start">{m.example_badge()}</Badge>
			<h3 id="example-card-name" class="text-[0.9375rem] font-semibold">{template.name}</h3>
			<p class="text-muted-foreground text-xs tabular-nums">{meta}</p>
			<p class="text-muted-foreground text-sm">{template.description}</p>
			<div class="mt-auto pt-2.5">{@render action(false)}</div>
		</div>
	</article>
{:else}
	<div class="space-y-5">
		<div class="flex items-center gap-3.5 overflow-hidden rounded-xl border">
			<div class={cn(thumb, 'h-22 w-33 border-r p-2')}>
				<img src={preview} alt="" class="size-full object-contain" />
			</div>
			<div class="min-w-0 py-2.5 pr-3">
				<p class="text-sm font-semibold">{template.name}</p>
				<p class="text-muted-foreground text-xs tabular-nums">{meta}</p>
				<p class="text-muted-foreground mt-1.5 line-clamp-2 text-xs">{template.description}</p>
			</div>
		</div>
		<div class="flex justify-end">{@render action(true)}</div>
	</div>
{/if}
