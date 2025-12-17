<script lang="ts">
  import MapContainer from '$lib/components/mapping/MapContainer.svelte';
  import { appState } from '$lib/state/app';
  import type { components } from '$lib/types/api';
  import { Select, SelectItem } from 'carbon-components-svelte';
  import { LineLayer, RasterLayer, RasterTileSource, VectorTileSource } from 'svelte-maplibre-gl';
  import type { PageData } from './$types';


  	// ---------- Types -------------------------------------------------------

	const { data } = $props<{ data: PageData }>();
    const results = $derived(data.results[0]?.data ?? null);

    const indicators = $derived.by(() => {
      if (!results) return [];

      return results.map((r: components['schemas']['ResultItem']) => ({ id: r.indicator_id, type: r.layer_type, path: r.path }));
    });

    let selectedIndicatorId = $state<string | null>(null);
    let layerType = $derived.by(() => {
      return indicators.find((i: { id: string }) => i.id === selectedIndicatorId)?.type ?? null;
    });
    let rasterTileUrl = $derived.by(() => {
      return getRasterTileUrl(indicators.find((i: { id: string }) => i.id === selectedIndicatorId)?.path ?? null);
    });
    let vectorTileUrl = $derived.by(() => {
      return getVectorTileUrl(indicators.find((i: { id: string }) => i.id === selectedIndicatorId)?.path ?? null);
    });

    // Get region bounds from appState
    let regionBounds = $state<components['schemas']['BoundsResponse'] | null>(null);

    $effect(() => {
      const unsubscribe = appState.subscribe((state) => {
        regionBounds = state.regionBounds;
      });
      return unsubscribe;
    });

    // Convert to maplibre bounds format [minx, miny, maxx, maxy]
    const maplibreBounds = $derived.by(() => {
      if (!regionBounds) return undefined;
      return [
        regionBounds.west,
        regionBounds.south,
        regionBounds.east,
        regionBounds.north
      ] as [number, number, number, number];
    });

    function getVectorTileUrl(url: string) {
      if (!url) return null;
      const baseUrl = import.meta.env.VITE_API_BASE_URL ?? 'http://localhost:8000';
      return `${baseUrl}/api/v1/mvt/tiles/{z}/{x}/{y}.mvt?path=${encodeURIComponent(url)}` as string;
    }
    function getRasterTileUrl(url: string) {
      if (!url) return null;
      return `/api/v1/tiles/{z}/{x}/{y}.webp?url=${encodeURIComponent(url)}&colormap=viridis&ext=webp`;
    }



//   let rasterTileUrl = $derived.by(() => {
//     if (layerType !== 'raster' || !selectedResult) {
//       console.log('[Map] Skipping raster URL - layerType:', layerType, 'selectedResult:', !!selectedResult);
//       return null;
//     }
//     // Use absolute file path directly
//     let url = `/api/v1/tiles/{z}/{x}/{y}.webp?url=${encodeURIComponent(selectedResult.path)}&colormap=viridis&ext=webp`;
//     if (metadata?.rescale) {
//       url += `&rescale=${metadata.rescale.min},${metadata.rescale.max}`;
//     }
//     console.log('[Map] Generated raster URL:', url, 'original path:', selectedResult.path);
//     return url;
//   });
</script>

<div class="map-page">
  <!-- Toolbar at top -->
  <div class="toolbar">
    <Select
      value={selectedIndicatorId || ''}
      on:change={(event: any) => {
        if (event && event.target) {
          const newValue = event.target.value;
          selectedIndicatorId = newValue || null;
        }
      }}
      disabled={indicators.length === 0}
      labelText="Select Indicator"
      helperText={indicators.length === 0 ? 'No indicators with results available' : 'Choose an indicator to display results'}
    >
      <SelectItem value="" text="-- Select an indicator --" />
      {#each indicators as indicator }
        <SelectItem value={indicator.id} text={indicator.id} />
      {/each}
    </Select>

  </div>


  <div class="map-container">

    <MapContainer bounds={maplibreBounds}>
      {#if vectorTileUrl && layerType === 'vector'}
        <VectorTileSource
          id="result-vector-source"
          tiles={[vectorTileUrl]}

        >
          <LineLayer
            id="result-vector-outline"
            sourceLayer="layer"
            paint={{
              'line-color': 'rgba(255, 0, 0, 1)',
              'line-width': 2
            }}
          />
        </VectorTileSource>

      {:else if rasterTileUrl && layerType === 'raster'}

      <RasterTileSource
          id="result-raster-source"
          tiles={[rasterTileUrl]}
          tileSize={256}
        >
          <RasterLayer
            id="result-raster-layer"
            paint={{
              'raster-opacity': 1.0
            }}
          />
        </RasterTileSource>
      {/if}

    </MapContainer>
  </div>
</div>

<style>
  .map-page {
    min-height: 100vh; /* Ensure page takes at least full viewport height */
    padding: 0;
    margin: 0;
    background-color: var(--cds-background);
  }

  .toolbar {
    padding: 1rem;
  }

  .map-container {
    height: 600px; /* Fixed height for map instead of flex */
    width: 100%;
  }
</style>
