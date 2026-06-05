<script lang="ts">
	import { projectStore } from '$lib/stores/project.svelte';
	import { Input } from '$lib/components/ui/input';
	import { Label } from '$lib/components/ui/label';
	import type { StreetNetwork } from '$lib/stores/project.svelte';

	// Seed the section for legacy drafts created before it existed, so the editor
	// always has a concrete object to bind to (mirrors the OSM editor's seed).
	if (!projectStore.config.street_network) {
		projectStore.config.street_network = {
			profile: 'walking',
			origin_model: 'street_sample_points',
			simplify: false,
			intersection_tolerance_m: 10.0,
			retain_all: false,
			connection_threshold: null,
			reader: 'pyrosm'
		};
	}
	const sn = $derived(projectStore.config.street_network as StreetNetwork);

	const inputClass = 'transition-all duration-200 focus-visible:ring-2 focus-visible:ring-primary';
	const selectClass =
		'flex h-9 w-full rounded-md border border-input bg-transparent px-3 py-1 text-sm shadow-sm ' +
		'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary';

	// Nullable number fields: blank input ⇄ null.
	function numberOrNull(value: string): number | null {
		const trimmed = value.trim();
		return trimmed === '' ? null : Number(trimmed);
	}
</script>

<div class="space-y-6 max-w-xl">
	<!-- Travel-mode profile -->
	<div class="bg-card text-card-foreground rounded-xl border shadow-sm p-6 space-y-6">
		<div class="space-y-2">
			<Label for="sn-profile" class="text-sm font-semibold tracking-wide">Travel mode</Label>
			<select id="sn-profile" class={selectClass} bind:value={sn.profile}>
				<option value="walking">Walking</option>
				<option value="cycling">Cycling</option>
				<option value="driving">Driving</option>
			</select>
			<p class="text-xs text-muted-foreground">
				The travel mode the routable network is built for — it selects which OpenStreetMap ways are
				traversable. One mode per apply; results are tagged with the mode, so applying the same
				project as walking and cycling produces side-by-side, comparable results.
			</p>
		</div>

		<div class="space-y-2">
			<Label for="sn-origin" class="text-sm font-semibold tracking-wide">Origin model</Label>
			<select id="sn-origin" class={selectClass} bind:value={sn.origin_model}>
				<option value="street_sample_points">Street sample points (GHSCI)</option>
				<option value="grid">Grid centroids (industry standard)</option>
			</select>
			<p class="text-xs text-muted-foreground">
				Where accessibility is measured from. <strong>Street sample points</strong> places origins
				along the network every 30&nbsp;m (Liu et al. 2022). <strong>Grid centroids</strong> places one
				origin at each population grid-cell centre (r5py / Conveyal style). Both feed the same
				indicators — only the origin placement differs.
			</p>
		</div>

		<div class="space-y-2">
			<Label for="sn-reader" class="text-sm font-semibold tracking-wide">Reader</Label>
			<select id="sn-reader" class={selectClass} bind:value={sn.reader}>
				<option value="pyrosm">pyrosm (offline, reproducible)</option>
				<option value="overpass">overpass (legacy v0; needs internet)</option>
			</select>
			<p class="text-xs text-muted-foreground">
				<code>pyrosm</code> reads the downloaded OSM extract offline. <code>overpass</code> queries the
				Overpass API for bit-exact legacy reproduction.
			</p>
		</div>
	</div>

	<!-- Topology tuning -->
	<div class="bg-card text-card-foreground rounded-xl border shadow-sm p-6 space-y-6">
		<h3 class="text-md font-bold tracking-tight border-b pb-2">Topology</h3>

		<label class="flex items-center gap-3 text-sm">
			<input type="checkbox" class="h-4 w-4 rounded border-input" bind:checked={sn.simplify} />
			<span>
				<span class="font-semibold">Simplify graph</span>
				<span class="block text-xs text-muted-foreground">
					Collapse degree-2 chain nodes into edge geometry (osmnx <code>simplify_graph</code>).
				</span>
			</span>
		</label>

		<label class="flex items-center gap-3 text-sm">
			<input type="checkbox" class="h-4 w-4 rounded border-input" bind:checked={sn.retain_all} />
			<span>
				<span class="font-semibold">Retain all components</span>
				<span class="block text-xs text-muted-foreground">
					Keep every island. Off (default) keeps only the largest connected component.
				</span>
			</span>
		</label>

		<div class="space-y-2">
			<Label for="sn-tolerance" class="text-sm font-semibold tracking-wide"
				>Intersection tolerance (m)</Label
			>
			<Input
				id="sn-tolerance"
				type="number"
				min="0"
				step="0.5"
				class={inputClass}
				value={sn.intersection_tolerance_m ?? ''}
				oninput={(e) =>
					(sn.intersection_tolerance_m = numberOrNull((e.target as HTMLInputElement).value))}
			/>
			<p class="text-xs text-muted-foreground">
				Merge nodes within this many metres (osmnx <code>consolidate_intersections</code>). Leave
				blank to skip consolidation.
			</p>
		</div>

		<div class="space-y-2">
			<Label for="sn-threshold" class="text-sm font-semibold tracking-wide"
				>Connection threshold (nodes)</Label
			>
			<Input
				id="sn-threshold"
				type="number"
				min="1"
				step="1"
				class={inputClass}
				value={sn.connection_threshold ?? ''}
				oninput={(e) =>
					(sn.connection_threshold = numberOrNull((e.target as HTMLInputElement).value))}
			/>
			<p class="text-xs text-muted-foreground">
				Drop connected components smaller than this. Leave blank to keep all.
			</p>
		</div>
	</div>

	<p class="text-xs text-muted-foreground">
		The metric CRS used to project the graph is taken from the project's <strong>metric_crs</strong>
		(General settings) — not configured here.
	</p>
</div>
