<script lang="ts">
	import { ProjectGrid } from '$lib/components/projects';
	import { Column, Grid, Row } from 'carbon-components-svelte';

</script>

<Grid style="background-color: var(--cds-background);">
	<Row>
		<Column>
            <div class="section-card">
                <div class="section-header">
                    <h2>Projects</h2>
                </div>
                <ProjectGrid />
            </div>
		</Column>
	</Row>
</Grid>

<style>
	.section-card {
		background: var(--cds-layer-01);
		border-bottom: 1px solid rgb(100, 100, 100);
        margin: 0;
        padding: 1.5rem;
        height: 100%;
		display: flex;
		flex-direction: column;
		flex: 1; /* Fill available space */
		min-height: 0; /* Allow shrinking below content size */
	}

	.section-header {
		display: flex;
		justify-content: space-between;
		align-items: center;
		margin-bottom: 1rem;
		padding-bottom: 0.75rem;
		border-bottom: 1px solid var(--cds-border-subtle-01);
		flex-shrink: 0;
	}

	.section-header h2 {
		margin: 0;
		font-size: 1.25rem;
		font-weight: 600;
		color: var(--cds-text-primary);
	}

</style>
