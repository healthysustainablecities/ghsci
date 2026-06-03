<script lang="ts" module>
	function extensionOf(name: string): string {
		const i = name.lastIndexOf('.');
		return i >= 0 ? name.slice(i).toLowerCase() : '';
	}

	export function formatBytes(n: number): string {
		if (n < 1024) return `${n} B`;
		const units = ['KB', 'MB', 'GB'];
		let v = n / 1024;
		let u = 0;
		while (v >= 1024 && u < units.length - 1) {
			v /= 1024;
			u++;
		}
		return `${v.toFixed(v < 10 ? 1 : 0)} ${units[u]}`;
	}
</script>

<script lang="ts">
	import { cn } from '$lib/utils';

	// Presentational, reusable file-select primitive: a styled drop area backed
	// by a real <input type=file> (progressive enhancement — works without the
	// drag-drop layer) plus HTML5 drag-and-drop. It validates type + size on the
	// client for instant feedback, then **emits a File** — it knows nothing about
	// uploads or regions, so any feature can compose it. The authoritative
	// type/size gate is the server.
	let {
		accept = '',
		maxSizeBytes,
		disabled = false,
		hint,
		onselect,
		onreject
	}: {
		accept?: string;
		maxSizeBytes?: number;
		disabled?: boolean;
		hint?: string;
		onselect: (file: File) => void;
		onreject?: (reason: string) => void;
	} = $props();

	let input = $state<HTMLInputElement | null>(null);
	let dragActive = $state(false);
	let error = $state<string | null>(null);

	const acceptedExts = $derived(
		accept
			.split(',')
			.map((s) => s.trim().toLowerCase())
			.filter(Boolean)
	);

	function validate(file: File): string | null {
		if (acceptedExts.length && !acceptedExts.includes(extensionOf(file.name))) {
			return `Unsupported file type — allowed: ${accept}`;
		}
		if (maxSizeBytes != null && file.size > maxSizeBytes) {
			return `File is too large (${formatBytes(file.size)}; max ${formatBytes(maxSizeBytes)})`;
		}
		return null;
	}

	function accept_(file: File | undefined | null): void {
		if (!file) return;
		const reason = validate(file);
		if (reason) {
			error = reason;
			onreject?.(reason);
			return;
		}
		error = null;
		onselect(file);
	}

	function open(): void {
		if (!disabled) input?.click();
	}

	function onInputChange(e: Event): void {
		accept_((e.currentTarget as HTMLInputElement).files?.[0]);
		// Reset so re-selecting the same file fires `change` again.
		if (input) input.value = '';
	}

	function onDrop(e: DragEvent): void {
		e.preventDefault();
		dragActive = false;
		if (disabled) return;
		accept_(e.dataTransfer?.files?.[0]);
	}

	function onDragOver(e: DragEvent): void {
		e.preventDefault();
		if (!disabled) dragActive = true;
	}

	function onKeydown(e: KeyboardEvent): void {
		if (e.key === 'Enter' || e.key === ' ') {
			e.preventDefault();
			open();
		}
	}
</script>

<div class="space-y-2">
	<button
		type="button"
		{disabled}
		onclick={open}
		onkeydown={onKeydown}
		ondragover={onDragOver}
		ondragleave={() => (dragActive = false)}
		ondrop={onDrop}
		aria-label="Choose a file or drag and drop"
		class={cn(
			'flex w-full flex-col items-center justify-center gap-1 rounded-lg border border-dashed px-4 py-8 text-center transition-colors',
			'focus-visible:border-ring focus-visible:ring-ring/50 outline-none focus-visible:ring-2',
			dragActive
				? 'border-primary bg-primary/5'
				: 'border-input hover:border-ring/60 hover:bg-muted/40',
			disabled && 'pointer-events-none opacity-50'
		)}
	>
		<span class="text-sm font-medium">
			<span class="text-primary">Click to choose</span> or drag a file here
		</span>
		{#if hint}
			<span class="text-muted-foreground text-xs">{hint}</span>
		{:else if accept}
			<span class="text-muted-foreground text-xs">
				{accept}{maxSizeBytes != null ? ` · up to ${formatBytes(maxSizeBytes)}` : ''}
			</span>
		{/if}
	</button>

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

	{#if error}
		<p class="text-destructive text-sm" role="alert" aria-live="polite">{error}</p>
	{/if}
</div>
