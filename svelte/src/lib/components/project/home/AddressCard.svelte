<script lang="ts">
	// What an address lookup answered: the walks from that address to what the profile
	// counts, or in one plain line why there are none.
	import {
		Bus,
		Clock,
		MapPin,
		ShoppingBasket,
		Store,
		TreeDeciduous,
		Trees,
		X
	} from '@lucide/svelte';
	import type { Component } from 'svelte';
	import type { AddressLookupResponse } from '#lib/api/addressLookup.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { cn, formatNumber } from '#lib/utils.js';
	import { METRES_PER_MINUTE, MINUTE_BREAKS, MINUTE_RAMP, minutes, noResult } from './profile.js';

	let {
		result = null,
		problem = '',
		city,
		onclose,
		heading = $bindable(null),
		class: className,
		...rest
	}: {
		result?: AddressLookupResponse | null;
		/** Why there is no result at all. */
		problem?: string;
		city: string;
		onclose: () => void;
		/** Where focus goes when the card opens. */
		heading?: HTMLElement | null;
		class?: string;
		'data-side'?: 'left' | 'right';
	} = $props();

	type Key = AddressLookupResponse['rows'][number]['key'];
	const GROUPS: { label: () => string; rows: [Key, Component, () => string][] }[] = [
		{
			label: m.address_daily,
			rows: [
				['fresh_food_market', ShoppingBasket, m.address_fresh_food],
				['convenience', Store, m.address_convenience],
				['pt_any', Bus, m.address_any_stop]
			]
		},
		{
			label: m.address_nearby,
			rows: [
				['pt_gtfs_freq_20', Clock, m.address_frequent_stop],
				['public_open_space_any', TreeDeciduous, m.address_open_space],
				['large_public_green_space', Trees, m.address_green_space]
			]
		}
	];
	/** The bars' length, and the distance they mark: metres. */
	const SCALE_M = 1200;
	const MARK_M = 500;
	const along = (metres: number) => `${(Math.min(metres, SCALE_M) / SCALE_M) * 100}%`;
	/** The map's colour for a walk of `metres`. */
	const colour = (metres: number) =>
		MINUTE_RAMP[MINUTE_BREAKS.filter((minute) => metres >= minute * METRES_PER_MINUTE).length];
	const inMetres = (metres: number) =>
		m.address_metres({ metres: formatNumber(Math.round(metres)) });

	/** Where a bar goes in a narrow card: under its row's text. */
	const UNDER = '@max-[17.5rem]:order-last @max-[17.5rem]:col-span-3 @max-[17.5rem]:col-start-2';

	const uid = $props.id();
	const message = $derived.by(() => {
		if (problem) return problem;
		switch (result?.status) {
			case 'outside':
				return m.address_outside({ city });
			case 'no_street_point':
				return m.address_no_street_point();
			case 'not_found':
				return m.address_not_found();
			default:
				return '';
		}
	});
	/** The card says more than its title in one line. */
	const summarised = $derived(
		message ? !!result?.label : result?.status === 'ok' && result.longest_daily_m != null
	);
	// A destination the project did not compute has no row.
	const groups = $derived.by(() => {
		const walks = new Map((result?.rows ?? []).map((row) => [row.key, row]));
		return GROUPS.map(({ label, rows }) => ({
			label,
			rows: rows
				.filter(([key]) => walks.has(key))
				.map(([key, icon, name]) => ({ key, icon, name, walk: walks.get(key)! }))
		})).filter(({ rows }) => rows.length);
	});
</script>

<section
	aria-labelledby="{uid}-title"
	class={cn('bg-card text-card-foreground @container p-4', className)}
	{...rest}
>
	<div class="flex items-start gap-2.5">
		<MapPin class="mt-0.5 size-4.5 shrink-0" aria-hidden="true" />
		<div class="min-w-0 flex-1">
			<h2
				bind:this={heading}
				id="{uid}-title"
				aria-describedby={summarised ? `${uid}-summary` : undefined}
				tabindex="-1"
				class="line-clamp-2 text-sm font-semibold outline-hidden"
				title={result?.label}
			>
				{result?.label ?? message}
			</h2>
			{#if message && result?.label}
				<p id="{uid}-summary" class="text-muted-foreground mt-1 text-sm">{message}</p>
			{:else if result?.status === 'ok' && result.snap_m != null}
				<p class="text-muted-foreground text-xs">
					{m.address_snap({ metres: formatNumber(Math.round(result.snap_m)) })}
				</p>
			{/if}
		</div>
		<Button
			variant="ghost"
			size="icon-sm"
			class="-mt-1 -mr-1.5"
			aria-label={m.address_close()}
			onclick={onclose}
		>
			<X aria-hidden="true" />
		</Button>
	</div>
	{#if result?.status === 'ok'}
		{#if result.longest_daily_m != null}
			<p
				id="{uid}-summary"
				data-testid="longest-walk"
				class="bg-muted mt-3 rounded-lg px-3 py-1.5 text-sm"
			>
				<span class="text-2xl font-semibold tracking-[-0.02em] tabular-nums">
					{minutes(result.longest_daily_m)}
				</span>
				· {m.address_longest()}
			</p>
		{/if}
		<!-- One grid, so every bar has the same length and scale. Too narrow for a bar
			 beside the text, it goes under it. -->
		<div
			class="mt-2.5 grid grid-cols-[auto_minmax(0,max-content)_minmax(2.5rem,1fr)_auto] gap-x-2 text-xs @max-[17.5rem]:grid-cols-[auto_1fr_0px_auto]"
		>
			{#each groups as group (group.label)}
				<h3
					class="text-muted-foreground col-span-full font-semibold tracking-wider uppercase not-first:mt-2"
				>
					{group.label()}
				</h3>
				<ul class="col-span-full grid grid-cols-subgrid">
					{#each group.rows as { key, icon: Icon, name, walk } (key)}
						{@const metres = walk.distance_m}
						<li class="col-span-full grid grid-cols-subgrid items-center py-1">
							<Icon class="text-muted-foreground size-4" aria-hidden="true" />
							{#if metres == null}
								<span>{name()}</span>
								<span class="text-muted-foreground col-span-2 text-right">
									{noResult(walk.horizon_m)}
								</span>
							{:else}
								<span class="@max-[17.5rem]:col-span-2">{name()}</span>
								<span
									data-testid="walk-bar"
									aria-hidden="true"
									class="bg-muted relative h-1.5 rounded-full {UNDER} @max-[17.5rem]:mt-1.5"
								>
									<span
										data-fill
										class="absolute inset-y-0 left-0 rounded-full"
										style:width={along(metres)}
										style:background-color={colour(metres)}
									></span>
									<span
										data-mark
										class="border-muted-foreground absolute -inset-y-1 border-l border-dashed"
										style:left={along(MARK_M)}
									></span>
								</span>
								<span class="text-right whitespace-nowrap tabular-nums">
									<span class="font-semibold">{inMetres(metres)}</span>
									<span class="text-muted-foreground">· {minutes(metres)}</span>
								</span>
							{/if}
						</li>
					{/each}
				</ul>
			{/each}
			<div class="text-muted-foreground relative col-start-3 h-4 {UNDER}" aria-hidden="true">
				<span class="absolute -translate-x-1/2 whitespace-nowrap" style:left={along(MARK_M)}>
					{inMetres(MARK_M)}
				</span>
			</div>
		</div>
		<p class="text-muted-foreground mt-1 border-t pt-2 text-xs">{m.address_footnote()}</p>
	{/if}
</section>
