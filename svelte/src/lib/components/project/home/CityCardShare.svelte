<script lang="ts">
	// Share the city as a card: a preview of the card the server draws
	// (`GET …/city-card`, in the report's type with the city summary's numbers),
	// taken away as a PNG or PDF file or copied as an image. Not a link: a link to
	// this project opens only for people who can already see it.
	import { Copy, Download, Share2 } from '@lucide/svelte';
	import { toast } from 'svelte-sonner';
	import * as AlertDialog from '#lib/components/ui/alert-dialog/index.js';
	import { Button, buttonVariants } from '#lib/components/ui/button/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { cn } from '#lib/utils.js';

	let {
		projectId,
		name,
		short = false
	}: {
		projectId: string;
		name: string;
		/** One word on the button, where room is short. */
		short?: boolean;
	} = $props();

	let open = $state(false);
	const href = (format: 'png' | 'pdf') =>
		`/api/v1/projects/${projectId}/city-card?format=${format}`;
	// Not every browser can put an image on the clipboard; there the files remain.
	const canCopy = typeof ClipboardItem !== 'undefined';

	async function copy(): Promise<void> {
		try {
			// The blob is handed over as a promise so Safari keeps the click's
			// permission while the card renders.
			const png = fetch(href('png')).then((response) =>
				response.ok ? response.blob() : Promise.reject(new Error(String(response.status)))
			);
			await navigator.clipboard.write([new ClipboardItem({ 'image/png': png })]);
			toast.success(m.card_copied());
		} catch {
			toast.error(m.card_copy_failed());
		}
	}
</script>

<Button
	variant="outline"
	size="sm"
	aria-label={short ? m.card_share() : undefined}
	onclick={() => (open = true)}
>
	<Share2 />
	{short ? m.card_share_short() : m.card_share()}
</Button>

<AlertDialog.Root bind:open>
	<AlertDialog.Overlay />
	<AlertDialog.Content class="max-w-3xl">
		<AlertDialog.Title>{m.card_share_title({ name })}</AlertDialog.Title>
		<AlertDialog.Description>{m.card_share_description()}</AlertDialog.Description>
		<img
			src={href('png')}
			alt={m.card_alt({ name })}
			width="800"
			height="420"
			class="bg-muted h-auto w-full rounded-lg border"
		/>
		<div class="flex flex-wrap justify-end gap-2 pt-2">
			<AlertDialog.Cancel class={cn(buttonVariants({ variant: 'ghost', size: 'sm' }))}>
				{m.card_close()}
			</AlertDialog.Cancel>
			<Button variant="outline" size="sm" href={href('png')} download>
				<Download />
				{m.card_download_png()}
			</Button>
			<Button variant="outline" size="sm" href={href('pdf')} download>
				<Download />
				{m.card_download_pdf()}
			</Button>
			{#if canCopy}
				<Button size="sm" onclick={copy}>
					<Copy />
					{m.card_copy()}
				</Button>
			{/if}
		</div>
	</AlertDialog.Content>
</AlertDialog.Root>
