# Indicator Runner Component System

A complete Svelte 5 component system for running geospatial indicator computations with real-time job monitoring.

## Features

- ✅ **Svelte 5 Runes**: Modern reactivity with `$state`, `$derived`, `$effect`
- ✅ **Auto-Generated API Types**: Full TypeScript safety with OpenAPI-generated types
- ✅ **Carbon Svelte UI**: Consistent, accessible design system
- ✅ **Real-Time Monitoring**: SSE-powered job progress tracking
- ✅ **Automatic Layer Resolution**: Uses project settings for data sources
- ✅ **Job Management**: History, cancellation, and result access

## Quick Start

```svelte
<script lang="ts">
	import { IndicatorRunner } from '$lib/components/indicator-runner';
	import type { IndicatorSchema } from '../../../generated/api';

	// Get indicator from your data source
	let indicator: IndicatorSchema = $state(/* your indicator */);
	let parameters = $state({ threshold: 0.5 });

	function handleJobComplete(job) {
		console.log('Job completed:', job);
		// Handle completion (show results, etc.)
	}
</script>

<IndicatorRunner {indicator} {parameters} onJobComplete={handleJobComplete} />
```

## API Reference

### IndicatorRunner Props

```typescript
interface IndicatorRunnerProps {
	/** The indicator schema to run */
	indicator: IndicatorSchema;
	/** Parameters for the indicator run */
	parameters: Record<string, any>;
	/** Callback when a job completes */
	onJobComplete?: (job: JobResponse) => void;
}
```

### Layer Configuration

Layers are **automatically resolved** from project settings. The system:

1. **Reads indicator schema** to know required layers
2. **Checks project settings** for layer configurations
3. **Falls back intelligently** (OSMnx for networks, GHSPop for population)
4. **Shows preview** of what will be used

**No manual layer configuration required!**

### Job Execution Flow

```mermaid
graph LR
    A[User Clicks Run] --> B[buildRunRequest]
    B --> C[Auto-resolve layers from settings]
    C --> D[API Call: POST /indicators/{id}/run]
    D --> E[Job Created with ID]
    E --> F[SSE Connection Opens]
    F --> G[Real-time Progress Updates]
    G --> H[Job Completes/Fails]
    H --> I[Callback Triggered]
```

## Component Architecture

### Core Components

- **`IndicatorRunner.svelte`**: Main orchestrator with tabs
- **`LayerPreview.svelte`**: Shows resolved data sources
- **`JobProgressMonitor.svelte`**: Real-time execution tracking with collapsible stage details
- **`JobProgressGallery.svelte`**: Grid/stack view of multiple jobs

#### Execution stages

- Carbon `ProgressIndicator` + `ProgressStep` visualize each server event
- Users can collapse the panel via the built-in “Execution stages” toggle to keep dashboards compact

### State Management

- **`JobExecutionStore`**: Reactive job state with SSE integration
- **SSE Integration**: Built into job execution store

### Utilities

- **Job Status Utils**: Status formatting, validation, timing
- **Layer Resolution**: Settings-based layer configuration

## Integration Example

```svelte
<!-- In your indicator page -->
<script lang="ts">
	import { IndicatorRunner } from '$lib/components/indicator-runner';
	import { useListIndicatorsApiV1IndicatorsGet } from '$lib/generated/api';

	// Fetch indicators
	const indicatorsQuery = useListIndicatorsApiV1IndicatorsGet();
	$: indicators = indicatorsQuery.data || [];

	// Current indicator state
	let selectedIndicator = $state<IndicatorSchema | null>(null);
	let parameters = $state<Record<string, any>>({});

	function onIndicatorSelect(indicator: IndicatorSchema) {
		selectedIndicator = indicator;
		// Reset parameters for new indicator
		parameters = {};
	}

	function onJobComplete(job) {
		// Navigate to results page or show success message
		console.log('Job completed successfully:', job);
	}
</script>

{#if selectedIndicator}
	<IndicatorRunner indicator={selectedIndicator} {parameters} {onJobComplete} />
{:else}
	<!-- Indicator selection UI -->
	<IndicatorSelector {indicators} onSelect={onIndicatorSelect} />
{/if}
```

## Settings Integration

The component automatically uses project settings for layer resolution:

```typescript
// Example settings structure
{
  "network": {
    "type": "service",
    "service_url": "osmnx"
  },
  "population": {
    "type": "service",
    "service_url": "ghspop"
  },
  "custom_layer": {
    "type": "file",
    "path": "/data/my-layer.geojson"
  }
}
```

## Error Handling

The system provides comprehensive error handling:

- **Layer Resolution**: Clear messages when settings are missing
- **API Errors**: User-friendly error notifications
- **SSE Failures**: Graceful fallbacks to polling
- **Job Failures**: Detailed error information with logs

## Accessibility

- **Keyboard Navigation**: Full keyboard support
- **Screen Reader**: Proper ARIA labels and descriptions
- **Focus Management**: Logical tab order
- **Color Contrast**: Carbon design system compliance

## Performance

- **Lazy Loading**: Components load on demand
- **Efficient Re-renders**: Smart reactive updates
- **Memory Management**: Proper cleanup of SSE connections
- **Debounced Updates**: Prevents excessive API calls

## Browser Support

- **Modern Browsers**: Chrome, Firefox, Safari, Edge
- **ES2020+**: Uses modern JavaScript features
- **SSE Support**: Server-sent events for real-time updates

## Testing

```typescript
// Example test
import { render } from '@testing-library/svelte';
import { IndicatorRunner } from './IndicatorRunner.svelte';

const mockIndicator: IndicatorSchema = {
	id: 'test_indicator',
	name: 'Test Indicator',
	description: 'A test indicator',
	input_layers: {}
};

test('renders indicator runner', () => {
	const { container } = render(IndicatorRunner, {
		props: {
			indicator: mockIndicator,
			parameters: {}
		}
	});

	expect(container).toHaveTextContent('Test Indicator');
});
```

### Manual Verification Checklist

Use the running application to confirm recent fixes:

1. Start a job and verify the completion callback fires only once per job by watching logs or UI toasts.
2. Launch a bulk run (multiple indicators) and confirm the primary run button stays disabled until all job requests are issued.
3. Open the Monitor tab to ensure the job history panel lists recent jobs and selecting an entry swaps the monitor view.
4. Refresh the page while jobs exist; the monitor should hydrate immediately with the latest snapshot even before new SSE events arrive.
5. For verbose SSE debugging, set `DEBUG_SSE` to `true` inside `job-execution.store.svelte.ts`. Toggle it back to `false` once you're done to silence the console.

## Monitoring Multiple Indicators

Use `JobProgressGallery` when you need to watch many indicators simultaneously—bulk launches, admin views, or background jobs. It shares the same SSE store, so it hydrates existing jobs on mount and keeps updating in real time.

```svelte
<script lang="ts">
	import { JobProgressGallery } from '$lib/components/indicator-runner';

	function handleJobSelect(job) {
		console.log('Selected job', job.id);
	}
</script>

<JobProgressGallery onSelect={handleJobSelect} />
```

### Gallery Props

- `compact`: toggle between full `JobProgressMonitor` tiles and lightweight `JobProgressCard`s
- `indicatorIds`: array of indicator IDs to whitelist
- `filterFn` / `sortFn`: custom hooks for filtering or ordering (defaults to newest-first via `sortJobsByDate`). `filterFn` receives `(job, { index, jobs })`, so you can dedupe newest-per-indicator with the context array.
- `onSelect`, `onCancel`, `onViewResults`, `onComplete`: callbacks forwarded to each tile
- `autoMonitor`: when `true` (default), the gallery will initialize/cleanup SSE monitoring; set to `false` when an ancestor already manages the lifecycle via `initializeJobMonitoring`
- `job` slot: override the per-job rendering while still receiving the SSE-fed `job` object

### Filtering Helpers

The package exports `createLatestPerIndicatorFilter()` so you can keep filtering logic outside the gallery. Compose it with your own predicates before passing the result as `filterFn`:

```ts
import { createLatestPerIndicatorFilter } from '$lib/components/indicator-runner';

const jobFilter = createLatestPerIndicatorFilter();
```
# Indicator Runner Component System

A complete Svelte 5 component system for running geospatial indicator computations with real-time job monitoring.

## Features

- ✅ **Svelte 5 Runes**: Modern reactivity with `$state`, `$derived`, `$effect`
- ✅ **Auto-Generated API Types**: Full TypeScript safety with OpenAPI-generated types
- ✅ **Carbon Svelte UI**: Consistent, accessible design system
- ✅ **Real-Time Monitoring**: SSE-powered job progress tracking
- ✅ **Automatic Layer Resolution**: Uses project settings for data sources
- ✅ **Job Management**: History, cancellation, and result access

## Quick Start

```svelte
<script lang="ts">
	import { IndicatorRunner } from '$lib/components/indicator-runner';
	import type { IndicatorSchema } from '../../../generated/api';

	// Get indicator from your data source
	let indicator: IndicatorSchema = $state(/* your indicator */);
	let parameters = $state({ threshold: 0.5 });

	function handleJobComplete(job) {
		console.log('Job completed:', job);
		// Handle completion (show results, etc.)
	}
</script>

<IndicatorRunner {indicator} {parameters} onJobComplete={handleJobComplete} />
```

## API Reference

### IndicatorRunner Props

```typescript
interface IndicatorRunnerProps {
	/** The indicator schema to run */
	indicator: IndicatorSchema;
	/** Parameters for the indicator run */
	parameters: Record<string, any>;
	/** Callback when a job completes */
	onJobComplete?: (job: JobResponse) => void;
}
```

### Layer Configuration

Layers are **automatically resolved** from project settings. The system:

1. **Reads indicator schema** to know required layers
2. **Checks project settings** for layer configurations
3. **Falls back intelligently** (OSMnx for networks, GHSPop for population)
4. **Shows preview** of what will be used

**No manual layer configuration required!**

### Job Execution Flow

```mermaid
graph LR
    A[User Clicks Run] --> B[buildRunRequest]
    B --> C[Auto-resolve layers from settings]
    C --> D[API Call: POST /indicators/{id}/run]
    D --> E[Job Created with ID]
    E --> F[SSE Connection Opens]
    F --> G[Real-time Progress Updates]
    G --> H[Job Completes/Fails]
    H --> I[Callback Triggered]
```

## Component Architecture

### Core Components

- **`IndicatorRunner.svelte`**: Main orchestrator with tabs
- **`LayerPreview.svelte`**: Shows resolved data sources
- **`JobProgressMonitor.svelte`**: Real-time execution tracking

### State Management

- **`JobExecutionStore`**: Reactive job state with SSE integration
- **SSE Integration**: Built into job execution store

### Utilities

- **Job Status Utils**: Status formatting, validation, timing
- **Layer Resolution**: Settings-based layer configuration

## Integration Example

```svelte
<!-- In your indicator page -->
<script lang="ts">
	import { IndicatorRunner } from '$lib/components/indicator-runner';
	import { useListIndicatorsApiV1IndicatorsGet } from '$lib/generated/api';

	// Fetch indicators
	const indicatorsQuery = useListIndicatorsApiV1IndicatorsGet();
	$: indicators = indicatorsQuery.data || [];

	// Current indicator state
	let selectedIndicator = $state<IndicatorSchema | null>(null);
	let parameters = $state<Record<string, any>>({});

	function onIndicatorSelect(indicator: IndicatorSchema) {
		selectedIndicator = indicator;
		// Reset parameters for new indicator
		parameters = {};
	}

	function onJobComplete(job) {
		// Navigate to results page or show success message
		console.log('Job completed successfully:', job);
	}
</script>

{#if selectedIndicator}
	<IndicatorRunner indicator={selectedIndicator} {parameters} {onJobComplete} />
{:else}
	<!-- Indicator selection UI -->
	<IndicatorSelector {indicators} onSelect={onIndicatorSelect} />
{/if}
```

## Settings Integration

The component automatically uses project settings for layer resolution:

```typescript
// Example settings structure
{
  "network": {
    "type": "service",
    "service_url": "osmnx"
  },
  "population": {
    "type": "service",
    "service_url": "ghspop"
  },
  "custom_layer": {
    "type": "file",
    "path": "/data/my-layer.geojson"
  }
}
```

## Error Handling

The system provides comprehensive error handling:

- **Layer Resolution**: Clear messages when settings are missing
- **API Errors**: User-friendly error notifications
- **SSE Failures**: Graceful fallbacks to polling
- **Job Failures**: Detailed error information with logs

## Accessibility

- **Keyboard Navigation**: Full keyboard support
- **Screen Reader**: Proper ARIA labels and descriptions
- **Focus Management**: Logical tab order
- **Color Contrast**: Carbon design system compliance

## Performance

- **Lazy Loading**: Components load on demand
- **Efficient Re-renders**: Smart reactive updates
- **Memory Management**: Proper cleanup of SSE connections
- **Debounced Updates**: Prevents excessive API calls

## Browser Support

- **Modern Browsers**: Chrome, Firefox, Safari, Edge
- **ES2020+**: Uses modern JavaScript features
- **SSE Support**: Server-sent events for real-time updates

## Testing

```typescript
// Example test
import { render } from '@testing-library/svelte';
import { IndicatorRunner } from './IndicatorRunner.svelte';

const mockIndicator: IndicatorSchema = {
	id: 'test_indicator',
	name: 'Test Indicator',
	description: 'A test indicator',
	input_layers: {}
};

test('renders indicator runner', () => {
	const { container } = render(IndicatorRunner, {
		props: {
			indicator: mockIndicator,
			parameters: {}
		}
	});

	expect(container).toHaveTextContent('Test Indicator');
});
```

### Manual Verification Checklist

Use the running application to confirm recent fixes:

1. Start a job and verify the completion callback fires only once per job by watching logs or UI toasts.
2. Launch a bulk run (multiple indicators) and confirm the primary run button stays disabled until all job requests are issued.
3. Open the Monitor tab to ensure the job history panel lists recent jobs and selecting an entry swaps the monitor view.
4. Refresh the page while jobs exist; the monitor should hydrate immediately with the latest snapshot even before new SSE events arrive.
