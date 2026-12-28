<script lang="ts" generics="T extends string">
	import type { Snippet } from 'svelte';
	import type { UploadKind, UploadResult } from '#lib/api/uploads.js';
	import { ChoiceList, type Choice } from '#lib/components/ui/choice-list/index.js';
	import { Field } from '#lib/components/ui/field/index.js';
	import {
		FileField,
		type StoredFile,
		type UploadedFile
	} from '#lib/components/ui/file-dropzone/index.js';
	import type { SettingId } from '#lib/settings/registry.js';
	import Setting from './Setting.svelte';

	// Where something comes from: one of a few places, or a file of one's own.
	let {
		id,
		value,
		choices,
		onchoose,
		file,
		children
	}: {
		id: SettingId;
		value: T;
		choices: Choice<T>[];
		onchoose: (value: T) => void;
		/** While a file is what was chosen. */
		file?: {
			label: string;
			hint?: string;
			kind: UploadKind;
			stored: StoredFile | null;
			onfile: (file: UploadedFile) => void;
			onremove?: () => void;
			check?: (result: UploadResult) => string | null;
		} | null;
		/** What the choice still asks for. */
		children?: Snippet;
	} = $props();
</script>

<div class="space-y-4">
	<Setting {id}>
		{#snippet children(field)}
			<ChoiceList
				{value}
				onValueChange={onchoose}
				{choices}
				labelledby="{id}-label"
				describedby={field['aria-describedby']}
			/>
		{/snippet}
	</Setting>
	{#if file}
		{@const { label, hint, ...own } = file}
		<Field id="{id}-file" {label} {hint}>
			{#snippet children(field)}<FileField {...field} {...own} />{/snippet}
		</Field>
	{/if}
	{@render children?.()}
</div>
