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
    let selectedPath = $derived.by(() => {
      return indicators.find((i: { id: string }) => i.id === selectedIndicatorId)?.path ?? null;
    });
    let rasterTileUrl = $derived.by(() => {
      return getRasterTileUrl(selectedPath);
    });
    let vectorTileUrl = $derived.by(() => {
      return getVectorTileUrl(selectedPath);
    });

    // Get region bounds from appState
    let regionBounds = $state<components['schemas']['BoundsResponse'] | null>(null);
    let rasterBounds = $state<components['schemas']['BoundsResponse'] | null>(null);
    let boundsWarning = $state<string | null>(null);
    let preferDataBounds = $state<boolean>(false);
    let mapRef = $state<InstanceType<typeof MapContainer> | null>(null);

    $effect(() => {
      const unsubscribe = appState.subscribe((state) => {
        regionBounds = state.regionBounds;
      });
      return unsubscribe;
    });

    // Convert to maplibre bounds format [minx, miny, maxx, maxy]
    const maplibreBounds = $derived.by(() => {
      const bounds = preferDataBounds ? rasterBounds : regionBounds;
      if (!bounds) return undefined;
      return [
        bounds.west,
        bounds.south,
        bounds.east,
        bounds.north
      ] as [number, number, number, number];
    });

    $effect(() => {
      if (!mapRef || !maplibreBounds) return;
      // Allow auto-fit even after user interaction when bounds source changes.
      if (typeof mapRef.resetAutoFit === 'function') {
        mapRef.resetAutoFit();
      }
    });

    function getApiBaseUrl() {
      return import.meta.env.VITE_API_BASE_URL ?? 'http://localhost:8000';
    }
    function detectLayerTypeFromPath(url: string | null) {
      if (!url) return null;
      const lower = url.toLowerCase();
      if (lower.endsWith('.parquet')) return 'vector';
      if (lower.endsWith('.tif') || lower.endsWith('.tiff') || lower.endsWith('.cog')) return 'raster';
      return null;
    }
    function getVectorTileUrl(url: string | null) {
      if (!url) return null;
      if (detectLayerTypeFromPath(url) === 'raster') return null;
      const baseUrl = getApiBaseUrl();
      return `${baseUrl}/api/v1/mvt/tiles/{z}/{x}/{y}.mvt?path=${encodeURIComponent(url)}` as string;
    }
    function getRasterTileUrl(url: string | null) {
      if (!url) return null;
      if (detectLayerTypeFromPath(url) === 'vector') return null;
      const baseUrl = getApiBaseUrl();
      return `${baseUrl}/api/v1/tiles/{z}/{x}/{y}.webp?url=${encodeURIComponent(url)}&colormap=viridis&ext=webp`;
    }

    async function fetchRasterBounds(url: string) {
      const baseUrl = getApiBaseUrl();
      const resp = await fetch(`${baseUrl}/api/v1/tiles/bounds?url=${encodeURIComponent(url)}`);
      if (!resp.ok) return null;
      return (await resp.json()) as components['schemas']['BoundsResponse'];
    }

    function boundsIntersect(a: components['schemas']['BoundsResponse'], b: components['schemas']['BoundsResponse']) {
      return !(
        a.east <= b.west ||
        a.west >= b.east ||
        a.north <= b.south ||
        a.south >= b.north
      );
    }

    $effect(() => {
      const url = selectedPath;
      const type = detectLayerTypeFromPath(url);
      if (!url || type !== 'raster') {
        rasterBounds = null;
        boundsWarning = null;
        preferDataBounds = false;
        return;
      }
      fetchRasterBounds(url).then((bounds) => {
        if (!bounds) return;
        rasterBounds = bounds;
        if (!regionBounds) {
          boundsWarning = null;
          preferDataBounds = true;
          return;
        }
        if (!boundsIntersect(regionBounds, bounds)) {
          boundsWarning =
            'Selected raster is outside the project region. Zoomed to data bounds.';
          preferDataBounds = true;
        } else {
          boundsWarning = null;
          preferDataBounds = false;
        }
      });
    });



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

    {#if boundsWarning}
      <div class="bounds-warning">{boundsWarning}</div>
    {/if}
  </div>


  <div class="map-container">

    <MapContainer bind:this={mapRef} bounds={maplibreBounds}>
      {#if vectorTileUrl}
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

      {:else if rasterTileUrl}

      <RasterTileSource
          id="result-raster-source"
          tiles={[rasterTileUrl]}
          tileSize={512}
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
  .bounds-warning {
    margin-top: 0.5rem;
    padding: 0.5rem 0.75rem;
    background: #2f2a00;
    color: #f7f3c6;
    border: 1px solid #6b5f00;
    border-radius: 6px;
    font-size: 0.9rem;
  }

  .map-container {
    height: 600px; /* Fixed height for map instead of flex */
    width: 100%;
  }
</style>
