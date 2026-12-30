<script lang="ts">
	// Where an indicator is chosen: topics that fold, the named groups inside them, and
	// short names; a dot only on a result that needs a look (out of date or failed), a
	// check on the mapped one. What a metric means is behind the legend's ⓘ, not here.
	import { Check, ChevronRight } from '@lucide/svelte';
	import { tick, untrack } from 'svelte';
	import { SvelteSet } from 'svelte/reactivity';
	import { SearchField } from '#lib/components/ui/search-field/index.js';
	import { StatusDot } from '#lib/components/ui/status-pill/index.js';
	import type { PickableMetric } from '#lib/components/analysis/indicatorModel.js';
	import { metricGroups } from '#lib/components/indicators/families.js';
	import { BAND, CHOSEN } from '#lib/components/indicators/listStyles.js';
	import type { AnalysisWorkspace } from '#lib/analysis/workspace.js';
	import { matchesWords, plain } from '#lib/search.js';
	import { settingLink } from '#lib/settings/registry.js';
	import { loadOpenTopics, saveOpenTopics } from '#lib/stores/openTopics.js';
	import { projectStore } from '#lib/stores/project.svelte.js';
	import * as m from '#lib/paraglide/messages.js';

	type Mark = 'stale' | 'failed';
	let {
		workspace,
		marks = new Map(),
		muted = false
	}: {
		workspace: AnalysisWorkspace;
		/** Current results get nothing, so a dot always means "look". */
		marks?: ReadonlyMap<string, Mark>;
		/** Nothing computed yet: the list says what a run will compute. */
		muted?: boolean;
	} = $props();

	const uid = $props.id();
	const shown = $derived(workspace.metrics.filter((metric) => metric.display === 'shown'));
	const chosen = $derived(
		muted ? undefined : shown.find((metric) => metric.key === workspace.selectedFamilyKey)
	);

	let search = $state('');
	const searching = $derived(search.trim() !== '');
	const matched = $derived(
		shown.filter((one) =>
			matchesWords(search, [one.shortLabel, one.label, one.summary, one.groupLabel, one.topicLabel])
		)
	);
	const topics = $derived(metricGroups(matched));

	const open = new SvelteSet(loadOpenTopics());
	function fold(topic: string) {
		if (!open.delete(topic)) open.add(topic);
		saveOpenTopics([...open]);
	}

	// A newly mapped indicator opens its topic, once: results read again do not reopen
	// what the reader has closed.
	let openedFor: string | null | undefined; // undefined: nothing mapped yet
	$effect.pre(() => {
		const key = workspace.selectedFamilyKey;
		const topic = shown.find((metric) => metric.key === key)?.topic;
		if (!shown.length || key === openedFor || (!key && openedFor === undefined)) return;
		const arrival = openedFor === undefined;
		openedFor = key;
		if (!topic) return;
		untrack(() => open.add(topic));
		// Not on arrival: the scroll would make the browser start Tab from the row, past
		// the skip link and the top bar.
		if (!arrival)
			void tick().then(() =>
				scroller?.querySelector('[aria-pressed="true"]')?.scrollIntoView({ block: 'nearest' })
			);
	});

	let field = $state<HTMLInputElement | null>(null);
	let scroller = $state<HTMLElement>();

	/** The arrows move between the search and the visible lines. */
	function onArrow(event: KeyboardEvent) {
		const step = { ArrowDown: 1, ArrowUp: -1 }[event.key];
		if (!step || !scroller) return;
		const lines = [field, ...scroller.querySelectorAll<HTMLElement>('button')];
		const next = lines[lines.indexOf(document.activeElement as HTMLInputElement) + step];
		if (!next) return;
		event.preventDefault();
		next.focus();
	}

	function onEnter(event: KeyboardEvent) {
		if (event.key !== 'Enter' || !searching) return;
		const asked = plain(search.trim());
		const first = matched.find((one) => plain(one.shortLabel).startsWith(asked)) ?? matched[0];
		if (first) workspace.selectFamily(first.key);
	}

	const worst = (items: readonly PickableMetric[]): Mark | undefined => {
		const found = items.map(({ key }) => marks.get(key));
		return found.includes('failed') ? 'failed' : found.find(Boolean);
	};
</script>

{#snippet dot(mark: Mark | undefined)}
	{#if mark}
		<StatusDot
			condition={mark === 'failed' ? 'error' : 'attention'}
			label={mark === 'failed' ? m.indicator_mark_failed() : m.indicator_mark_stale()}
			class="size-1.5"
		/>
	{/if}
{/snippet}

{#if workspace.metrics.length && !shown.length}
	<p class="text-muted-foreground p-3 text-sm">
		{m.indicators_none_shown()}
		<a href={settingLink(projectStore.id, 'shown')} class="text-foreground underline">
			{m.indicators_choose()}
		</a>
	</p>
{:else}
	<!-- svelte-ignore a11y_no_static_element_interactions -->
	<div class="flex min-h-0 flex-1 flex-col" onkeydown={onArrow}>
		<SearchField
			bind:value={search}
			bind:ref={field}
			label={m.indicator_list_search()}
			placeholder={m.indicator_list_search()}
			slash
			onkeydown={onEnter}
			class="m-3 mb-2"
		/>
		{#if searching && !matched.length}
			<p class="text-muted-foreground px-3 py-4 text-center text-xs">
				{m.grouped_list_empty({ query: search.trim() })}
			</p>
		{/if}
		<div
			bind:this={scroller}
			role="group"
			aria-label={m.indicator_list_label()}
			class="min-h-0 flex-1 scroll-pt-11 overflow-y-auto pb-3"
		>
			{#each topics as { topic, label, groups } (topic)}
				{const id = $derived(`${uid}-${topic}`)}
				{const items = $derived(groups.flatMap((group) => group.items))}
				{const unfolded = $derived(searching || open.has(topic))}
				<section class="border-b" aria-labelledby={id}>
					<h2 class="bg-card sticky top-0 z-[1] text-sm font-semibold">
						{#if searching}
							<span {id} class="flex min-h-9 items-center px-3">{label}</span>
						{:else}
							<button
								type="button"
								aria-expanded={unfolded}
								onclick={() => fold(topic)}
								class="hover:bg-accent focus-visible:ring-ring flex min-h-10 w-full items-center gap-2 px-3 py-1.5 text-left outline-hidden focus-visible:ring-2 focus-visible:ring-inset pointer-coarse:min-h-11"
							>
								<ChevronRight
									class={[
										'text-muted-foreground size-4 shrink-0 transition-transform motion-reduce:transition-none',
										unfolded && 'rotate-90'
									]}
									aria-hidden="true"
								/>
								<span {id}>{label}</span>
								<span
									class="text-muted-foreground ml-auto text-right text-xs font-normal tabular-nums"
								>
									{!unfolded && chosen?.topic === topic ? chosen.shortLabel : items.length}
								</span>
								{#if !unfolded}{@render dot(worst(items))}{/if}
							</button>
						{/if}
					</h2>
					{#if unfolded}
						{#each groups as group (group.group)}
							{#if group.label}
								<h3 id={`${id}-${group.group}`} class={[BAND, 'pr-3 pl-9']}>{group.label}</h3>
							{/if}
							<ul aria-labelledby={group.label ? `${id}-${group.group}` : id}>
								{#each group.items as metric (metric.key)}
									{const selected = $derived(metric === chosen)}
									<li>
										<button
											type="button"
											aria-pressed={selected}
											title={metric.summary}
											onclick={() => workspace.selectFamily(metric.key)}
											class={[
												'hover:bg-accent focus-visible:ring-ring flex min-h-8.5 w-full items-center gap-2 py-1.5 pr-3 pl-9 text-left text-sm leading-tight outline-hidden focus-visible:ring-2 focus-visible:ring-inset pointer-coarse:min-h-11',
												selected && CHOSEN,
												muted && 'text-muted-foreground'
											]}
										>
											<span class="min-w-0 flex-1">{metric.shortLabel}</span>
											{@render dot(marks.get(metric.key))}
											{#if selected}
												<Check class="size-4 shrink-0" aria-hidden="true" />
											{/if}
										</button>
									</li>
								{/each}
							</ul>
						{/each}
					{/if}
				</section>
			{/each}
		</div>
	</div>
{/if}
