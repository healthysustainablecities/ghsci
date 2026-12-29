<script lang="ts">
	import type { RegionInput } from '#lib/api/queries.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { TextField } from '#lib/components/ui/text-field/index.js';
	import * as m from '#lib/paraglide/messages.js';

	// A boundary as text: the corners of a rectangle, WKT or GeoJSON, told apart by how it
	// starts.
	let {
		region,
		busy,
		onregion
	}: { region: RegionInput; busy: boolean; onregion: (region: RegionInput) => void } = $props();

	// As it is read below, in every language: with decimal points.
	function written(): string {
		if (region.kind === 'wkt') return region.wkt ?? '';
		if (region.kind === 'geojson') return JSON.stringify(region.geojson);
		return region.kind === 'bounds' && region.bbox
			? region.bbox.map((n) => +n.toFixed(6)).join(' ')
			: '';
	}
	let text = $derived(written());
	let crs = $derived((region.kind === 'wkt' && region.crs) || 'EPSG:4326');
	let problem = $state<string | null>(null);

	const trimmed = $derived(text.trim());
	const isWkt = $derived(/^[a-z]/i.test(trimmed));

	/** The backend's own rule (`roi/_specs.py:require_valid_lonlat_bbox`). */
	function cornersProblem(corners: number[]): string | null {
		if (corners.length !== 4 || corners.some(Number.isNaN)) return m.region_coords_incomplete();
		const [minLon, minLat, maxLon, maxLat] = corners;
		if (minLon >= maxLon || minLat >= maxLat) return m.region_coords_unordered();
		return minLon < -180 || maxLon > 180 || minLat < -90 || maxLat > 90
			? m.region_coords_out_of_range()
			: null;
	}

	function use(event: SubmitEvent): void {
		event.preventDefault();
		problem = trimmed ? null : m.region_paste_empty();
		if (problem) return;
		// WKT is the server's to read: only it can say whether it is valid.
		if (isWkt) return onregion({ kind: 'wkt', wkt: trimmed, crs: crs.trim() || 'EPSG:4326' });
		if (trimmed.startsWith('{')) {
			try {
				return onregion({ kind: 'geojson', geojson: JSON.parse(trimmed) });
			} catch {
				problem = m.region_paste_invalid_geojson();
				return;
			}
		}
		const corners = trimmed.split(/[\s;,]+/).map(Number);
		problem = cornersProblem(corners);
		if (!problem) onregion({ kind: 'bounds', bbox: corners as [number, number, number, number] });
	}
</script>

<form class="space-y-4" onsubmit={use}>
	<TextField
		label={m.region_coords_label()}
		hint={m.region_coords_hint()}
		error={problem}
		rows={3}
		value={text}
		onvalue={(typed) => {
			text = typed;
			problem = null;
		}}
	/>
	{#if isWkt}
		<TextField
			label={m.region_crs_label()}
			hint={m.region_crs_hint()}
			value={crs}
			onvalue={(typed) => (crs = typed)}
		/>
	{/if}
	<Button type="submit" size="sm" disabled={busy}>{m.region_use_this_area()}</Button>
</form>
