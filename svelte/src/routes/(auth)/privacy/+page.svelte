<script lang="ts">
	// The privacy notice (SEC-6). In the (auth) group because it must render with
	// no session: the request-access form links here for people who have no
	// account yet, and the root layout's session gate stands down on this path
	// (`isAuthPath`). Signed-in readers reach it from the account menu and come
	// back with the link at the top.
	import { onMount } from 'svelte';
	import { api } from '#lib/api/client.js';
	import PrivacyNotice from '#lib/components/privacy/PrivacyNotice.svelte';
	import { InlineMessage } from '#lib/components/ui/inline-message/index.js';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import type { components } from '#lib/api/schema.js';
	import * as m from '#lib/paraglide/messages.js';

	let notice = $state<components['schemas']['PrivacyNotice'] | null>(null);
	let failed = $state(false);

	onMount(async () => {
		const { data, error } = await api.GET('/api/v1/privacy');
		if (error || !data) {
			failed = true;
			return;
		}
		notice = data;
	});
</script>

<svelte:head><title>{m.privacy_page_title()}</title></svelte:head>

<div class="mx-auto w-full max-w-2xl space-y-6 py-6">
	<a href="/" class="text-muted-foreground hover:text-foreground text-sm">
		{m.privacy_back()}
	</a>
	{#if notice}
		<PrivacyNotice {notice} />
	{:else if failed}
		<InlineMessage variant="error" title={m.privacy_load_failed()} />
	{:else}
		<div class="flex justify-center py-12"><Spinner aria-label={m.app_loading()} /></div>
	{/if}
</div>
