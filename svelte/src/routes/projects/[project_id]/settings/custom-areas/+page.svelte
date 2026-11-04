<script lang="ts">
	// Settings › Custom areas: one uploaded file of polygons, reported area by area
	// (backend CustomAreasConfig). Absent = none.
	import ConfigSection from '#lib/components/config/ConfigSection.svelte';
	import { Button } from '#lib/components/ui/button/index.js';
	import { FileUploadField } from '#lib/components/ui/file-dropzone/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { projectStore } from '#lib/stores/project.svelte.js';

	const saved = $derived(projectStore.config.custom_areas);
	// The upload field keeps its "uploaded" state until it is remounted.
	let removals = $state(0);

	function remove(): void {
		delete projectStore.config.custom_areas;
		removals += 1;
	}
</script>

<svelte:head>
	<title>{m.custom_areas_page_title()}</title>
</svelte:head>

<ConfigSection title={m.settings_section_custom_areas()} description={m.custom_areas_description()}>
	<div class="max-w-2xl space-y-4">
		<p class="text-muted-foreground text-sm">{m.custom_areas_file_hint()}</p>
		{#key removals}
			<FileUploadField
				kind="region_boundary"
				initialFilename={saved?.original_filename ?? null}
				onuploaded={({ path, filename }) =>
					(projectStore.config.custom_areas = {
						path,
						original_filename: filename,
						name_column: saved?.name_column ?? null
					})}
			/>
		{/key}
		{#if saved}
			<div class="space-y-1.5">
				<Label for="custom-areas-name-column">{m.custom_areas_name_column()}</Label>
				<Input
					id="custom-areas-name-column"
					aria-describedby="custom-areas-name-column-hint"
					value={saved.name_column ?? ''}
					oninput={(e) => (saved.name_column = e.currentTarget.value || null)}
				/>
				<p id="custom-areas-name-column-hint" class="text-muted-foreground text-xs">
					{m.custom_areas_name_column_hint()}
				</p>
			</div>
			<Button variant="ghost" size="sm" onclick={remove}>{m.custom_areas_remove()}</Button>
		{/if}
	</div>
</ConfigSection>
