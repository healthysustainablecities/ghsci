<script lang="ts">
	// Share the city as a card: a preview of the card the server draws
	// (`GET …/city-card`, in the report's type with the city summary's numbers),
	// taken away as a PNG or PDF file or copied as an image. Not a link: a link to
	// this project opens only for people who can already see it.
	import { Copy, Download, Share2 } from '@lucide/svelte';
	import { toast } from 'svelte-sonner';
	import * as AlertDialog from '#lib/components/ui/alert-dialog/index.js';
	import { Button, buttonVariants } from '#lib/components/ui/button/index.js';
	import { cn } from '#lib/utils.js';

	let { projectId, name }: { projectId: string; name: string } = $props();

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
			toast.success('City card copied');
		} catch {
			toast.error('Could not copy the city card');
		}
	}
</script>

<Button variant="outline" size="sm" onclick={() => (open = true)}>
	<Share2 />
	Share
</Button>

<AlertDialog.Root bind:open>
	<AlertDialog.Overlay />
	<AlertDialog.Content class="max-w-3xl">
		<AlertDialog.Title>Share {name}’s city card</AlertDialog.Title>
		<AlertDialog.Description>
			The headline whole-city figures and the study area, as an image or a PDF.
		</AlertDialog.Description>
		<img
			src={href('png')}
			alt={`${name} city card`}
			width="800"
			height="420"
			class="bg-muted h-auto w-full rounded-lg border"
		/>
		<div class="flex flex-wrap justify-end gap-2 pt-2">
			<AlertDialog.Cancel class={cn(buttonVariants({ variant: 'ghost', size: 'sm' }))}>
				Close
			</AlertDialog.Cancel>
			<Button variant="outline" size="sm" href={href('png')} download>
				<Download />
				Download PNG
			</Button>
			<Button variant="outline" size="sm" href={href('pdf')} download>
				<Download />
				Download PDF
			</Button>
			{#if canCopy}
				<Button size="sm" onclick={copy}>
					<Copy />
					Copy image
				</Button>
			{/if}
		</div>
	</AlertDialog.Content>
</AlertDialog.Root>
