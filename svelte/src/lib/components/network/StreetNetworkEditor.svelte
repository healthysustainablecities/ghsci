<script lang="ts">
	import { projectStore, defaultStreetNetwork } from '$lib/stores/project.svelte';
	import { Input } from '$lib/components/ui/input';
	import { Label } from '$lib/components/ui/label';
	import { Select } from '$lib/components/ui/select';
	import type { StreetNetwork } from '$lib/stores/project.svelte';

	// Seed the section for legacy drafts created before it existed, so the editor
	// always has a concrete object to bind to (single source of truth for the
	// defaults — no inline duplicate of defaultStreetNetwork()).
	if (!projectStore.config.street_network) {
		projectStore.config.street_network = defaultStreetNetwork();
	}
	const sn = $derived(projectStore.config.street_network as StreetNetwork);

	const inputClass = 'transition-all duration-200 focus-visible:ring-2 focus-visible:ring-primary';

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
			<Select id="sn-profile" bind:value={sn.profile}>
				<option value="walking">Walking</option>
				<option value="cycling">Cycling</option>
				<option value="driving">Driving</option>
			</Select>
			<p class="text-xs text-muted-foreground">
				The travel mode the routable network is built for — it selects which OpenStreetMap ways are
				traversable. One mode per apply; results are tagged with the mode, so applying the same
				project as walking and cycling produces side-by-side, comparable results.
			</p>
		</div>

		<div class="space-y-2">
			<Label for="sn-origin" class="text-sm font-semibold tracking-wide">Origin model</Label>
			<Select id="sn-origin" bind:value={sn.origin_model}>
				<option value="street_sample_points">Street sample points (GHSCI)</option>
				<option value="grid">Grid centroids (industry standard)</option>
			</Select>
			<p class="text-xs text-muted-foreground">
				Where accessibility is measured from. <strong>Street sample points</strong> places origins
				along the network every 30&nbsp;m (Liu et al. 2022). <strong>Grid centroids</strong> places one
				origin at each population grid-cell centre (r5py / Conveyal style). Both feed the same indicators
				— only the origin placement differs.
			</p>
		</div>

		<div class="space-y-2">
			<Label for="sn-reader" class="text-sm font-semibold tracking-wide">Reader</Label>
			<Select id="sn-reader" bind:value={sn.reader}>
				<option value="overpass">Overpass / OSMnx (default; needs internet)</option>
				<option value="pyrosm">pyrosm (offline PBF; not OSMnx-exact)</option>
			</Select>
			<p class="text-xs text-muted-foreground">
				<code>overpass</code> queries OSM through OSMnx directly. <code>pyrosm</code> reads the downloaded
				OSM extract offline, but it can produce a different graph for the same area.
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
					Collapse degree-2 chain nodes into edge geometry (osmnx <code>simplify_graph</code>) — the
					standard routable graph. On by default; turn off only for raw shape-vertex topology.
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
		The metric CRS used to project the graph is auto-picked from the study area unless an explicit <strong
			>metric_crs</strong
		> override is set in YAML.
	</p>
</div>
