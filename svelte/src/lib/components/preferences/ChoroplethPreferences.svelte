<script lang="ts">
	import PreferenceSection from './PreferenceSection.svelte';
	import PaletteSelect from './PaletteSelect.svelte';
	import ClassificationSelect from './ClassificationSelect.svelte';
</script>

<PreferenceSection
	title="Value maps"
	description="Shared color and classification defaults for choropleth maps in Explore and Results."
>
	<div class="space-y-4">
		<div class="space-y-3">
			<div class="space-y-1">
				<div class="text-sm font-medium">Palette</div>
				<p class="text-muted-foreground text-xs leading-relaxed">
					Low-to-high color sequence used for density, accessibility and score maps.
				</p>
			</div>
			<PaletteSelect />
		</div>

		<div class="space-y-3 border-t pt-4">
			<div class="space-y-1">
				<div class="text-sm font-medium">Classification</div>
				<p class="text-muted-foreground text-xs leading-relaxed">
					Class breaks and color count. Map previews update instantly in the browser.
				</p>
			</div>
			<ClassificationSelect />
		</div>
	</div>
</PreferenceSection>
