<script lang="ts">
	import * as m from '#lib/paraglide/messages.js';
	import PreferenceSection from './PreferenceSection.svelte';
	import PaletteSelect from './PaletteSelect.svelte';
	import ClassificationSelect from './ClassificationSelect.svelte';
</script>

<PreferenceSection title={m.value_maps_title()} description={m.value_maps_description()}>
	<div class="space-y-4">
		<div class="space-y-3">
			<div class="space-y-1">
				<div class="text-sm font-medium">{m.palette_title()}</div>
				<p class="text-muted-foreground text-xs leading-relaxed">{m.palette_description()}</p>
			</div>
			<PaletteSelect />
		</div>

		<div class="space-y-3 border-t pt-4">
			<div class="space-y-1">
				<div class="text-sm font-medium">{m.classification_title()}</div>
				<p class="text-muted-foreground text-xs leading-relaxed">
					{m.classification_description()}
				</p>
			</div>
			<ClassificationSelect />
		</div>
	</div>
</PreferenceSection>
