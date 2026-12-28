<script lang="ts">
	import SystemMaintenancePanel from '#lib/components/admin/SystemMaintenancePanel.svelte';
	import * as m from '#lib/paraglide/messages.js';
</script>

<svelte:head>
	<title>{m.settings_page_title({ section: m.admin_system_title() })}</title>
</svelte:head>

<SystemMaintenancePanel />
