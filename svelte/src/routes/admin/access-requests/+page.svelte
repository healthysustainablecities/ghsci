<script lang="ts">
	import AccessRequestsPanel from '#lib/components/admin/AccessRequestsPanel.svelte';
	import * as m from '#lib/paraglide/messages.js';
</script>

<svelte:head>
	<title>{m.settings_page_title({ section: m.admin_access_requests() })}</title>
</svelte:head>

<AccessRequestsPanel />
