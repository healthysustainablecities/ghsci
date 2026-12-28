<script lang="ts">
	import { Code, Frame, Upload } from '@lucide/svelte';
	import { Button } from '#lib/components/ui/button/index.js';
	import { FieldError } from '#lib/components/ui/field-error/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { Textarea } from '#lib/components/ui/textarea/index.js';
	import { FileUploadField } from '#lib/components/ui/file-dropzone/index.js';
	import type { RegionInput } from '#lib/api/queries.js';
	import { DEFAULT_REGION_BUFFER_M } from '#lib/stores/project/defaults.js';
	import { regionFileName } from '#lib/region/previewable.js';
	import * as m from '#lib/paraglide/messages.js';

	let {
		region = null,
		busy = false,
		onregion
	}: {
		/** The applied region, so a panel can show what is already set. */
		region?: RegionInput | null;
		busy?: boolean;
		onregion: (region: RegionInput) => void;
	} = $props();

	type Method = 'upload' | 'coordinates' | 'paste';

	// Revealing a panel is navigation, not an edit: nothing here commits until a
	// gesture that IS a choice — a finished upload, or "Use this area".
	let open = $state<Method | null>(null);
	let panel = $state<HTMLElement | null>(null);

	// Coordinates
	const CORNERS = [
		{ id: 'region-min-lon', label: m.region_coords_min_lon() },
		{ id: 'region-min-lat', label: m.region_coords_min_lat() },
		{ id: 'region-max-lon', label: m.region_coords_max_lon() },
		{ id: 'region-max-lat', label: m.region_coords_max_lat() }
	];
	type Bbox = [number, number, number, number];
	let bbox = $state<(number | null)[]>([null, null, null, null]);
	let coordsError = $state<string | null>(null);

	// Paste
	let pasted = $state('');
	let crs = $state('EPSG:4326');
	let pasteError = $state<string | null>(null);
	// Sniffed, not selected: a leading brace is JSON and everything else is WKT,
	// which is the whole distinction a user would otherwise have to make in a
	// dropdown before they are allowed to paste.
	const looksLikeGeoJson = $derived(pasted.trim().startsWith('{'));

	const filePath = $derived(region?.kind === 'file' ? (region.path ?? null) : null);
	// A bundled example lives behind a `package://` locator, not a real upload:
	// there is no way back to it from this screen once it is replaced.
	const isBundled = $derived(filePath?.startsWith('package://'));
	const buffer = $derived({ buffer_m: region?.buffer_m ?? DEFAULT_REGION_BUFFER_M });

	const METHODS = [
		{ key: 'upload', label: m.region_method_upload(), icon: Upload },
		{ key: 'coordinates', label: m.region_method_coordinates(), icon: Frame },
		{ key: 'paste', label: m.region_method_paste(), icon: Code }
	] as const satisfies readonly { key: Method; label: string; icon: unknown }[];

	function toggle(method: Method): void {
		open = open === method ? null : method;
		if (open === null) return;
		coordsError = null;
		pasteError = null;
		// Focus the PANEL, not its first field: the upload panel's only `<input>` is
		// FileDropzone's sr-only, aria-hidden file element, and once a file is set the
		// panel has no field at all, which would leave focus out of the Escape
		// handler's reach.
		queueMicrotask(() => panel?.focus());
	}

	function collapse(method: Method): void {
		open = null;
		document.getElementById(`region-method-${method}`)?.focus();
	}

	/** The backend's own rule (`roi/_specs.py:require_valid_lonlat_bbox`), checked
	 *  here so a reversed corner is a sentence under the field rather than a round
	 *  trip that comes back as a 400. */
	function bboxProblem(corners: (number | null)[]): string | null {
		if (corners.includes(null)) return m.region_coords_incomplete();
		const [minLon, minLat, maxLon, maxLat] = corners as Bbox;
		if (!(minLon < maxLon && minLat < maxLat)) return m.region_coords_unordered();
		if (minLon < -180 || maxLon > 180 || minLat < -90 || maxLat > 90) {
			return m.region_coords_out_of_range();
		}
		return null;
	}

	function useCoordinates(): void {
		coordsError = bboxProblem(bbox);
		if (coordsError) return;
		onregion({ kind: 'bounds', bbox: $state.snapshot(bbox) as Bbox, ...buffer });
	}

	function usePasted(): void {
		pasteError = null;
		const text = pasted.trim();
		if (!text) {
			pasteError = m.region_paste_empty();
			return;
		}
		if (looksLikeGeoJson) {
			try {
				onregion({ kind: 'geojson', geojson: JSON.parse(text), ...buffer });
			} catch {
				pasteError = m.region_paste_invalid_geojson();
			}
			return;
		}
		// WKT is not parsed here: the geometry library that can say whether it is
		// valid lives on the server, and guessing badly would reject shapes it
		// accepts.
		// An emptied field is "not specified", not "no CRS": sending `""` overrides
		// the backend's documented EPSG:4326 default with a value it cannot read.
		onregion({ kind: 'wkt', wkt: text, crs: crs.trim() || 'EPSG:4326', ...buffer });
	}
</script>

<div class="space-y-3">
	<p class="text-muted-foreground text-xs" id="region-methods-label">{m.region_methods_label()}</p>
	<div class="flex flex-wrap gap-2" role="group" aria-labelledby="region-methods-label">
		{#each METHODS as method (method.key)}
			{@const Icon = method.icon}
			<Button
				id={`region-method-${method.key}`}
				type="button"
				variant={open === method.key ? 'secondary' : 'outline'}
				size="sm"
				aria-expanded={open === method.key}
				aria-controls={open === method.key ? 'region-method-panel' : undefined}
				onclick={() => toggle(method.key)}
			>
				<Icon class="size-3.5" aria-hidden="true" />
				{method.label}
			</Button>
		{/each}
	</div>

	{#if open}
		<!-- svelte-ignore a11y_no_noninteractive_element_interactions -->
		<div
			bind:this={panel}
			id="region-method-panel"
			role="group"
			aria-labelledby={`region-method-${open}`}
			tabindex="-1"
			class="border-input space-y-3 rounded-lg border p-3 outline-hidden"
			onkeydown={(event) => {
				if (event.key === 'Escape') collapse(open as Method);
			}}
		>
			{#if open === 'upload'}
				<div class="space-y-1.5">
					<Label>{m.region_upload_label()}</Label>
					{#if isBundled}
						<p class="text-muted-foreground text-xs">{m.region_upload_bundled()}</p>
					{/if}
					<!-- Keyed on the path: the field seeds its filename ONCE, so a value
						 that arrives with the async draft hydrate would never show. -->
					{#key filePath}
						<FileUploadField
							kind="region_boundary"
							initialFilename={regionFileName(region)}
							initialSize={region?.kind === 'file' ? (region.size_bytes ?? null) : null}
							disabled={busy}
							onuploaded={({ path, filename, sizeBytes }) => {
								onregion({
									kind: 'file',
									path,
									original_filename: filename,
									size_bytes: sizeBytes,
									...buffer
								});
								// The `{#key filePath}` re-creates FileDropzone's file input —
								// the element that had focus — so focus would land on <body>, out of
								// reach of this panel's Escape handler. Put it back on the panel.
								queueMicrotask(() => panel?.focus());
							}}
						/>
					{/key}
				</div>
			{:else if open === 'coordinates'}
				<div class="grid grid-cols-1 gap-3 xl:grid-cols-2">
					{#each CORNERS as { id, label }, i (id)}
						<div class="space-y-1.5">
							<Label for={id}>{label}</Label>
							<Input
								{id}
								type="number"
								step="any"
								bind:value={bbox[i]}
								aria-invalid={coordsError ? true : undefined}
								aria-describedby={coordsError ? 'region-coords-error' : undefined}
							/>
						</div>
					{/each}
				</div>
				<FieldError id="region-coords-error" message={coordsError} />
				<Button type="button" size="sm" disabled={busy} onclick={useCoordinates}>
					{m.region_use_this_area()}
				</Button>
			{:else}
				<div class="space-y-1.5">
					<Label for="region-paste">{m.region_paste_label()}</Label>
					<Textarea
						id="region-paste"
						rows={5}
						placeholder={m.region_paste_placeholder()}
						bind:value={pasted}
						aria-invalid={pasteError ? true : undefined}
						aria-describedby={pasteError ? 'region-paste-error' : undefined}
					/>
				</div>
				{#if pasted.trim() && !looksLikeGeoJson}
					<div class="space-y-1.5">
						<Label for="region-crs">{m.region_crs_label()}</Label>
						<Input id="region-crs" bind:value={crs} />
						<p class="text-muted-foreground text-xs">{m.region_crs_hint()}</p>
					</div>
				{/if}
				<FieldError id="region-paste-error" message={pasteError} />
				<Button type="button" size="sm" disabled={busy} onclick={usePasted}>
					{m.region_use_this_area()}
				</Button>
			{/if}
		</div>
	{/if}
</div>
