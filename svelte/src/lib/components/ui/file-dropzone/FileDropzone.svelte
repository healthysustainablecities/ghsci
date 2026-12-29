<script lang="ts">
	import type { Snippet } from 'svelte';
	import { around } from '#lib/i18n/around.js';
	import type { FieldControl } from '#lib/components/ui/field/index.js';
	import { FieldError } from '#lib/components/ui/field-error/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { cn, formatBytes } from '#lib/utils.js';

	function extensionOf(name: string): string {
		const i = name.lastIndexOf('.');
		return i >= 0 ? name.slice(i).toLowerCase() : '';
	}

	// Presentational, reusable file-select primitive: a styled drop area backed
	// by a real <input type=file> (progressive enhancement — works without the
	// drag-drop layer) plus HTML5 drag-and-drop. It validates type + size on the
	// client for instant feedback, then **emits a File** — it knows nothing about
	// uploads or regions, so any feature can compose it. The authoritative
	// type/size gate is the server.
	let {
		id,
		'aria-describedby': describedby,
		'aria-invalid': invalid,
		accept = '',
		maxSizeBytes,
		disabled = false,
		error = null,
		onselect,
		children
	}: Partial<FieldControl> & {
		accept?: string;
		maxSizeBytes?: number;
		disabled?: boolean;
		/** Why the file chosen could not be used, from the caller that tried. */
		error?: string | null;
		onselect: (file: File) => void;
		/** In place of the drop area, which stays one: `choose` opens the file list. */
		children?: Snippet<[choose: () => void]>;
	} = $props();

	const [promptBefore, promptAfter] = around((choose) => m.dropzone_prompt({ choose }));

	const uid = $props.id();
	let input: HTMLInputElement;
	let dragActive = $state(false);
	let refused = $state<string | null>(null);
	const problem = $derived(refused ?? error);

	const acceptedExts = $derived(
		accept
			.split(',')
			.map((s) => s.trim().toLowerCase())
			.filter(Boolean)
	);

	function validate(file: File): string | null {
		if (acceptedExts.length && !acceptedExts.includes(extensionOf(file.name))) {
			return m.dropzone_unsupported({ accept });
		}
		if (maxSizeBytes != null && file.size > maxSizeBytes) {
			return m.dropzone_too_large({
				size: formatBytes(file.size),
				max: formatBytes(maxSizeBytes)
			});
		}
		return null;
	}

	function accept_(file: File | undefined | null): void {
		if (!file) return;
		const reason = validate(file);
		if (reason) {
			refused = reason;
			return;
		}
		refused = null;
		onselect(file);
	}

	function onInputChange(): void {
		accept_(input.files?.[0]);
		// Reset so re-selecting the same file fires `change` again.
		input.value = '';
	}

	function onDrop(e: DragEvent): void {
		e.preventDefault();
		dragActive = false;
		// Its own, or a disabled fieldset's, which stops a press but not a drop.
		if (input.matches(':disabled')) return;
		accept_(e.dataTransfer?.files?.[0]);
	}

	function onDragOver(e: DragEvent): void {
		e.preventDefault();
		if (!input.matches(':disabled')) dragActive = true;
	}
</script>

<!-- The buttons in it do the same from the keyboard. -->
<!-- svelte-ignore a11y_no_static_element_interactions -->
<div
	class="space-y-2"
	ondragover={onDragOver}
	ondragleave={() => (dragActive = false)}
	ondrop={onDrop}
>
	{#if children}
		{@render children(() => input.click())}
	{:else}
		<button
			{id}
			type="button"
			{disabled}
			aria-describedby={[describedby, problem && `${uid}-error`].filter(Boolean).join(' ') ||
				undefined}
			data-invalid={invalid || problem ? true : undefined}
			onclick={() => input.click()}
			class={cn(
				'flex w-full flex-col items-center justify-center gap-1 rounded-lg border border-dashed px-4 py-5 text-center transition-colors',
				'focus-visible:border-ring focus-visible:ring-ring outline-hidden focus-visible:ring-2',
				dragActive
					? 'border-primary bg-primary/5'
					: 'border-input hover:border-ring/60 hover:bg-accent',
				disabled && 'pointer-events-none opacity-50'
			)}
		>
			<span class="text-sm font-medium">
				{promptBefore}<span class="text-primary">{m.dropzone_choose()}</span>{promptAfter}
			</span>
			{#if accept}
				<span class="text-muted-foreground text-xs">
					{maxSizeBytes != null
						? m.dropzone_accept_up_to({ accept, size: formatBytes(maxSizeBytes) })
						: accept}
				</span>
			{/if}
		</button>
	{/if}

	<input
		bind:this={input}
		type="file"
		{accept}
		{disabled}
		class="sr-only"
		tabindex="-1"
		aria-hidden="true"
		onchange={onInputChange}
	/>

	<FieldError id="{uid}-error" message={problem} />
</div>
