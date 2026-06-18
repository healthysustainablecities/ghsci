<script lang="ts">
	import type { GtfsPreflightResponse } from '$lib/api/gtfs';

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
		<span class="h-3 w-3 animate-spin rounded-full border-2 border-current border-t-transparent"></span>
		Checking GTFS...
	</p>
{:else if result}
	<div class="space-y-2 text-xs">
		<p
			class="flex flex-wrap items-center gap-x-2 gap-y-1"
		>
			<span
				class={result.status === 'error'
					? 'text-destructive font-medium'
					: result.status === 'warning'
						? 'text-amber-600 font-medium dark:text-amber-400'
						: 'text-emerald-600 font-medium dark:text-emerald-400'}
			>
				{result.status === 'ok'
					? 'Ready'
					: result.status === 'warning'
						? 'Warnings'
						: 'Blocked'}
			</span>
			<span class="text-muted-foreground">
				{result.summary.in_window_trip_count} trips · {result.summary.served_stop_count_in_aoi}
				served stops in area
			</span>
		</p>
		{#if result.errors.length}
			<p class="text-destructive">{result.errors[0]}</p>
		{:else if result.warnings.length}
			<p class="text-muted-foreground">{result.warnings[0]}</p>
		{/if}
		<details class="group rounded-md border bg-muted/20 px-3 py-2">
			<summary class="cursor-pointer text-muted-foreground marker:text-muted-foreground">
				Diagnostics
			</summary>
			<div class="mt-3 space-y-3">
				{#if result.errors.length}
					<div class="space-y-1">
						<p class="font-medium text-destructive">Errors</p>
						<ul class="list-disc space-y-1 pl-4 text-destructive">
							{#each result.errors as error}
								<li>{error}</li>
							{/each}
						</ul>
					</div>
				{/if}
				{#if result.warnings.length}
					<div class="space-y-1">
						<p class="font-medium">Warnings</p>
						<ul class="text-muted-foreground list-disc space-y-1 pl-4">
							{#each result.warnings as warning}
								<li>{warning}</li>
							{/each}
						</ul>
					</div>
				{/if}
				<dl class="grid grid-cols-2 gap-x-4 gap-y-2 text-muted-foreground sm:grid-cols-4">
					<div>
						<dt>Services</dt>
						<dd class="text-foreground font-medium">{result.summary.active_service_count}</dd>
					</div>
					<div>
						<dt>Active trips</dt>
						<dd class="text-foreground font-medium">{result.summary.active_trip_count}</dd>
					</div>
					<div>
						<dt>Window trips</dt>
						<dd class="text-foreground font-medium">{result.summary.in_window_trip_count}</dd>
					</div>
					<div>
						<dt>Area trips</dt>
						<dd class="text-foreground font-medium">
							{result.summary.in_window_trip_count_in_aoi}
						</dd>
					</div>
					<div>
						<dt>Stops</dt>
						<dd class="text-foreground font-medium">{result.summary.stop_count}</dd>
					</div>
					<div>
						<dt>Usable stops</dt>
						<dd class="text-foreground font-medium">{result.summary.usable_stop_count}</dd>
					</div>
					<div>
						<dt>Area stops</dt>
						<dd class="text-foreground font-medium">
							{result.summary.usable_stop_count_in_aoi}
						</dd>
					</div>
					<div>
						<dt>Served area stops</dt>
						<dd class="text-foreground font-medium">
							{result.summary.served_stop_count_in_aoi}
						</dd>
					</div>
					<div class="col-span-2 sm:col-span-4">
						<dt>Direction split</dt>
						<dd class="text-foreground font-medium">
							{result.summary.direction_split_usable ? 'Available' : 'Not available'}
						</dd>
					</div>
				</dl>
			</div>
		</details>
	</div>
{/if}
