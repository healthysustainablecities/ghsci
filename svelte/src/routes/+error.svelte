<script lang="ts">
	// Route-level error page. Until this existed the ssr=false SPA had NO
	// error surface at the router level: a load/render failure left a blank
	// document, which reads as "the app is down" rather than "this page
	// broke". Deliberately minimal — no app chrome imports, so it cannot be
	// taken down by the same failure it reports.
	import { page } from '$app/state';
	import { Button } from '#lib/components/ui/button/index.js';
	import * as m from '#lib/paraglide/messages.js';

	const status = $derived(page.status);
	const message = $derived(page.error?.message ?? m.error_page_fallback_detail());
</script>

<div class="flex min-h-[60vh] items-center justify-center p-6">
	<div class="w-full max-w-md space-y-4 text-center">
		<p class="text-muted-foreground text-sm font-medium tracking-wide">{status}</p>
		<h1 class="text-xl font-semibold">
			{status === 404 ? m.error_page_404_title() : m.error_page_load_title()}
		</h1>
		<p class="text-muted-foreground text-sm">{message}</p>
		<div class="flex items-center justify-center gap-2">
			<Button variant="outline" onclick={() => location.reload()}>{m.error_page_reload()}</Button>
			<Button href="/">{m.error_page_go_projects()}</Button>
		</div>
	</div>
</div>
