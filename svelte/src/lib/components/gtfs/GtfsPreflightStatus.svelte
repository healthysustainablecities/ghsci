<script lang="ts">
	import type { GtfsPreflightResponse } from '#lib/api/gtfs.js';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import * as m from '#lib/paraglide/messages.js';

	let {
		result = null,
		pending = false
	}: {
		result?: GtfsPreflightResponse | null;
		pending?: boolean;
	} = $props();
</script>

{#if pending}
	<p class="text-muted-foreground flex items-center gap-2 text-xs">
		<Spinner class="size-3" aria-hidden="true" />
		{m.gtfs_checking()}
	</p>
{:else if result}
	<div class="space-y-2 text-xs">
		<p class="flex flex-wrap items-center gap-x-2 gap-y-1">
			<span
				class={result.status === 'error'
					? 'text-destructive font-medium'
					: result.status === 'warning'
						? 'text-amber-600 font-medium dark:text-amber-400'
						: 'text-emerald-600 font-medium dark:text-emerald-400'}
			>
				{result.status === 'ok'
					? m.gtfs_status_ready()
					: result.status === 'warning'
						? m.gtfs_warnings()
						: m.gtfs_status_blocked()}
			</span>
			<span class="text-muted-foreground">
				{m.gtfs_preflight_summary({
					trips: String(result.summary.in_window_trip_count),
					stops: String(result.summary.served_stop_count_in_aoi)
				})}
			</span>
		</p>
		{#if result.errors.length}
			<p class="text-destructive">{result.errors[0]}</p>
		{:else if result.warnings.length}
			<p class="text-muted-foreground">{result.warnings[0]}</p>
		{/if}
		<details class="group rounded-md border bg-muted/20 px-3 py-2">
			<summary class="cursor-pointer text-muted-foreground marker:text-muted-foreground">
				{m.gtfs_diagnostics()}
			</summary>
			<div class="mt-3 space-y-3">
				{#if result.errors.length}
					<div class="space-y-1">
						<p class="font-medium text-destructive">{m.gtfs_errors()}</p>
						<ul class="list-disc space-y-1 pl-4 text-destructive">
							{#each result.errors as error, i (i)}
								<li>{error}</li>
							{/each}
						</ul>
					</div>
				{/if}
				{#if result.warnings.length}
					<div class="space-y-1">
						<p class="font-medium">{m.gtfs_warnings()}</p>
						<ul class="text-muted-foreground list-disc space-y-1 pl-4">
							{#each result.warnings as warning, i (i)}
								<li>{warning}</li>
							{/each}
						</ul>
					</div>
				{/if}
				<dl class="grid grid-cols-2 gap-x-4 gap-y-2 text-muted-foreground sm:grid-cols-4">
					<div>
						<dt>{m.gtfs_stat_services()}</dt>
						<dd class="text-foreground font-medium">{result.summary.active_service_count}</dd>
					</div>
					<div>
						<dt>{m.gtfs_stat_active_trips()}</dt>
						<dd class="text-foreground font-medium">{result.summary.active_trip_count}</dd>
					</div>
					<div>
						<dt>{m.gtfs_stat_window_trips()}</dt>
						<dd class="text-foreground font-medium">{result.summary.in_window_trip_count}</dd>
					</div>
					<div>
						<dt>{m.gtfs_stat_area_trips()}</dt>
						<dd class="text-foreground font-medium">
							{result.summary.in_window_trip_count_in_aoi}
						</dd>
					</div>
					<div>
						<dt>{m.gtfs_stat_stops()}</dt>
						<dd class="text-foreground font-medium">{result.summary.stop_count}</dd>
					</div>
					<div>
						<dt>{m.gtfs_stat_usable_stops()}</dt>
						<dd class="text-foreground font-medium">{result.summary.usable_stop_count}</dd>
					</div>
					<div>
						<dt>{m.gtfs_stat_area_stops()}</dt>
						<dd class="text-foreground font-medium">
							{result.summary.usable_stop_count_in_aoi}
						</dd>
					</div>
					<div>
						<dt>{m.gtfs_stat_served_area_stops()}</dt>
						<dd class="text-foreground font-medium">
							{result.summary.served_stop_count_in_aoi}
						</dd>
					</div>
					<div class="col-span-2 sm:col-span-4">
						<dt>{m.gtfs_stat_direction_split()}</dt>
						<dd class="text-foreground font-medium">
							{result.summary.direction_split_usable ? m.gtfs_available() : m.gtfs_not_available()}
						</dd>
					</div>
				</dl>
			</div>
		</details>
	</div>
{/if}
