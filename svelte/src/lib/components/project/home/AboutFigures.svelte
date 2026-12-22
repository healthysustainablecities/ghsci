<script lang="ts">
	// How the figures of the profile are measured, of which run they are, and whom their
	// data is credited to: behind a link, as only some readers want it.
	import * as Dialog from '#lib/components/ui/dialog/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { formatDate } from '#lib/utils.js';
	import ProfileSources from './ProfileSources.svelte';

	let {
		projectId,
		facts,
		sentences,
		computedAt,
		dataHref,
		generation
	}: {
		projectId: string;
		/** The city's: a phone has no room for them beside the figures. */
		facts: string[];
		sentences: string[];
		computedAt: string | null | undefined;
		dataHref: string;
		/** The published map's version, which the credits are of. */
		generation: string | null;
	} = $props();
	let open = $state(false);
</script>

<button
	type="button"
	class="text-sky-700 hover:underline dark:text-sky-400"
	aria-haspopup="dialog"
	onclick={() => (open = true)}
>
	{m.profile_footer_about()}
</button>

<Dialog.Root bind:open>
	<Dialog.Content aria-describedby={undefined}>
		<Dialog.Title>{m.profile_footer_about()}</Dialog.Title>
		<div class="text-muted-foreground space-y-4 text-sm">
			{#if facts.length}<p>{facts.join(' · ')}</p>{/if}
			<ul class="list-disc space-y-1 pl-5">
				{#each sentences as sentence (sentence)}
					<li>{sentence}</li>
				{/each}
				<li>{m.about_blank_squares()}</li>
				<li>{m.about_address()}</li>
			</ul>
			<p>
				{#if computedAt}{m.profile_footer_run({ date: formatDate(computedAt) })}.{/if}
				{m.profile_footer_same_run()}.
				<a href={dataHref} class="text-sky-700 hover:underline dark:text-sky-400">
					{m.profile_data_link()}
				</a>
			</p>
			<ProfileSources {projectId} {generation} />
		</div>
	</Dialog.Content>
</Dialog.Root>
