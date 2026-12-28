<script lang="ts">
	import { goto } from '$app/navigation';
	import { ArrowRight, Copy, Ellipsis, ExternalLink, Pencil, Trash2 } from '@lucide/svelte';
	import type { components } from '#lib/api/schema.js';
	import * as DropdownMenu from '#lib/components/ui/dropdown-menu/index.js';
	import { conditionDotClass, conditionTextClass } from '#lib/components/ui/status-pill/index.js';
	import { projectPath } from '#lib/nav/paths.js';
	import * as m from '#lib/paraglide/messages.js';
	import { cn, formatDate, formatNumber } from '#lib/utils.js';
	import { projectStatus } from '#lib/workflow/vocabulary.js';
	import ProjectOutline from './ProjectOutline.svelte';

	export type ProjectCardData = components['schemas']['ProjectCard'];

	// One project on the projects page. The whole card is the link to it (the
	// name's link is stretched over the card), so it opens, middle-clicks and
	// copies as a link does; the ⋯ menu sits above that link. The card only
	// reports what was chosen: the page owns the dialogs those choices open.
	let {
		card,
		countryName,
		onrename,
		onduplicate,
		ondelete
	}: {
		card: ProjectCardData;
		countryName: string | null;
		onrename: (card: ProjectCardData) => void;
		onduplicate: (card: ProjectCardData) => void;
		ondelete: (card: ProjectCardData) => void;
	} = $props();

	const href = $derived(projectPath(card.project_id));
	const status = $derived(projectStatus(card.status, card.missing_data));
	const meta = $derived(
		[
			countryName ?? card.country_code,
			card.target_year,
			card.area_km2 != null
				? m.project_card_area({ area: formatNumber(Math.round(card.area_km2)) })
				: null
		]
			.filter((part) => part != null && part !== '')
			.join(' · ')
	);
	const when = $derived(
		card.last_run_at
			? m.project_card_run({ date: formatDate(card.last_run_at) })
			: m.project_card_created({ date: formatDate(card.created_at) })
	);
</script>

<li
	class="bg-card text-card-foreground hover:border-input relative rounded-2xl border shadow-sm transition-shadow hover:shadow-md"
>
	<div
		class="bg-muted aspect-[16/10] rounded-t-2xl border-b bg-[radial-gradient(var(--color-border)_1px,transparent_1px)] bg-[size:12px_12px] p-3.5"
	>
		<ProjectOutline path={card.outline_path} name={card.name} />
	</div>
	<div class="space-y-1.5 p-3.5 pt-3">
		<div class="flex items-center gap-2">
			<a
				{href}
				class="focus-visible:ring-ring min-w-0 flex-1 truncate rounded text-sm font-semibold outline-hidden after:absolute after:inset-0 after:rounded-2xl focus-visible:ring-2"
			>
				{card.name}
			</a>
			<DropdownMenu.Root>
				<DropdownMenu.Trigger
					class="text-muted-foreground relative z-10 -my-1"
					aria-label={m.project_card_actions({ name: card.name })}
				>
					<Ellipsis aria-hidden="true" />
				</DropdownMenu.Trigger>
				<DropdownMenu.Content>
					<DropdownMenu.Item onSelect={() => goto(href)}>
						<ArrowRight aria-hidden="true" />
						{m.project_card_open()}
					</DropdownMenu.Item>
					<DropdownMenu.Item onSelect={() => window.open(href, '_blank', 'noopener')}>
						<ExternalLink aria-hidden="true" />
						{m.project_card_open_new_tab()}
					</DropdownMenu.Item>
					<DropdownMenu.Item onSelect={() => onrename(card)}>
						<Pencil aria-hidden="true" />
						{m.project_card_rename()}
					</DropdownMenu.Item>
					<DropdownMenu.Item onSelect={() => onduplicate(card)}>
						<Copy aria-hidden="true" />
						{m.project_card_duplicate()}
					</DropdownMenu.Item>
					<DropdownMenu.Separator />
					<DropdownMenu.Item variant="destructive" onSelect={() => ondelete(card)}>
						<Trash2 aria-hidden="true" />
						{m.project_card_delete()}
					</DropdownMenu.Item>
				</DropdownMenu.Content>
			</DropdownMenu.Root>
		</div>
		<p class="text-muted-foreground truncate text-xs tabular-nums">{meta}</p>
		<div class="flex items-center justify-between gap-2 pt-1 text-xs">
			<span
				class={cn(
					'inline-flex items-center gap-1.5 font-medium',
					conditionTextClass(status.condition)
				)}
			>
				<span
					aria-hidden="true"
					class={cn(
						'size-2 rounded-full',
						conditionDotClass(status.condition),
						status.condition === 'busy' && 'animate-pulse'
					)}
				></span>
				{status.label}
			</span>
			<span class="text-muted-foreground tabular-nums">{when}</span>
		</div>
	</div>
</li>
