/**
 * Raster layer implementation using Deck.GL TileLayer
 */
import type { Layer } from '@deck.gl/core';
import { TileLayer } from '@deck.gl/geo-layers';
import { BitmapLayer } from '@deck.gl/layers';
import { GL } from '@luma.gl/constants';
import type { ColormapName } from '../../common/colormaps';
import {
    BaseLayerController,
    type LayerConfig,
    type LayerExtensions,
} from './types';

export interface RasterLayerConfig extends LayerConfig {
  type: 'raster';
  /** Source path/URL for the raster data */
  path: string;
  /** Colormap for raster visualization */
  colormap?: ColormapName;
  /** Min/max values for rescaling */
  rescale?: { min?: number; max?: number };
  /** Output image format for tiles (default: 'png') */
  format?: 'png' | 'webp';
  /** Tile size (default: 512) */
  tileSize?: number;
  /** Coordinate reference system */
  crs?: string;
  /** Bounding box [west, south, east, north] */
  bounds?: [number, number, number, number];
}

export interface RasterLayerExtensions
  extends LayerExtensions<RasterLayerConfig> {
  /** Transform the tile URL before using it */
  urlTransformer?: (baseUrl: string, config: RasterLayerConfig) => string;
  /** Custom tile URL builder */
  tileUrlBuilder?: (config: RasterLayerConfig) => string;
  /** Processing for fetched statistics */
  statsProcessor?: (stats: Record<string, unknown>) => Record<string, unknown>;
}

/**
 * Controller for raster layers using Deck.GL TileLayer
 */
export class RasterLayerController extends BaseLayerController<RasterLayerConfig> {
  private baseApiUrl: string;

  constructor(
    baseApiUrl = 'http://localhost:8000/api/v1',
    extensions: RasterLayerExtensions = {}
  ) {
    super(extensions);
    this.baseApiUrl = RasterLayerController.normalizeBaseUrl(baseApiUrl);
  }

  createDeckLayersImpl(config: RasterLayerConfig): Layer[] {
    const processedConfig = this.processConfig(config);

    const tileUrl = this.buildTileUrl(processedConfig);

    const layer = new TileLayer({
      id: processedConfig.id,
      // Remove data property when using custom getTileData
      minZoom: 0,
      maxZoom: 18,
      refinementStrategy: 'no-overlap',
      tileSize: processedConfig.tileSize || 512,
      visible: processedConfig.visible !== false,
      opacity: processedConfig.opacity ?? 1,
      extent: processedConfig.bounds,
      // Keep a reference to the URL template for change detection
      userData: { tileUrlTemplate: tileUrl },

      // Custom tile data fetcher (assumes XYZ indexing)
      getTileData: async ({ index }) => {
        const { x, y, z } = index;

        // Force XYZ indexing (no Y flip) and build URL
        const url = tileUrl
          .replace('{x}', x.toString())
          .replace('{y}', y.toString())
          .replace('{z}', z.toString());

        try {
          const response = await fetch(url, {
            headers: {
              // Prefer lossless PNG by default
              Accept: 'image/png,image/*;q=0.8,*/*;q=0.5',
            },
            cache: 'no-store',
          } as RequestInit);
          if (!response.ok) {
            throw new Error(
              `Tile fetch failed: ${response.status} ${response.statusText}`
            );
          }
          // Some servers may return 204 No Content for empty tiles
          if (response.status === 204) {
            return null;
          }
          const contentType = response.headers.get('content-type') || '';
          const status = response.status;
          const blob = await response.blob();
          if (!blob || blob.size === 0) {
            return null;
          }
          if (!contentType.startsWith('image/')) {
            // Try to read short text for diagnostics
            try {
              const text = await blob.text();
              throw new Error(
                `Unexpected content-type: ${contentType} (status ${status}) for ${url} (baseApiUrl=${this.baseApiUrl}). Body: ${text.slice(
                  0,
                  200
                )}`
              );
            } catch {
              throw new Error(
                `Unexpected content-type: ${contentType} (status ${status}) for ${url} (baseApiUrl=${this.baseApiUrl})`
              );
            }
          }
          try {
            const image = await createImageBitmap(blob);
            return image;
          } catch (e) {
            // Fallback: decode via HTMLImageElement if ImageBitmap fails
            const objectUrl = URL.createObjectURL(blob);
            try {
              const imageEl = await new Promise<HTMLImageElement>(
                (resolve, reject) => {
                  const img = new Image();
                  img.onload = () => resolve(img);
                  img.onerror = err => reject(err);
                  img.src = objectUrl;
                }
              );
              URL.revokeObjectURL(objectUrl);
              return imageEl as any;
            } catch (e2) {
              URL.revokeObjectURL(objectUrl);
              throw e2;
            }
          }
        } catch (error) {
          // Re-throw to trigger onTileError
          throw error;
        }
      },

      // Configure TileLayer for image tiles (not data tiles)
      renderSubLayers: props => {
        const { data, tile } = props;

        if (!data) return null;

        // Inherit base layer opacity/visibility
        const parentOpacity = (props as any).opacity ?? 1;
        const parentVisible = (props as any).visible !== false;

        // Always place the image in the deck.gl tile bbox to keep grid alignment stable
        let image: ImageBitmap | HTMLImageElement;
        if (data && typeof data === 'object' && 'image' in (data as any)) {
          image = (data as any).image as ImageBitmap | HTMLImageElement;
        } else {
          image = data as ImageBitmap | HTMLImageElement;
        }
        let bounds: [number, number, number, number];
        if ('west' in tile.bbox) {
          bounds = [
            (tile.bbox as any).west,
            (tile.bbox as any).south,
            (tile.bbox as any).east,
            (tile.bbox as any).north,
          ];
        } else if (Array.isArray(tile.bbox)) {
          bounds = tile.bbox as unknown as [number, number, number, number];
        } else {
          bounds = [
            (tile.bbox as any).left || 0,
            (tile.bbox as any).bottom || 0,
            (tile.bbox as any).right || 1,
            (tile.bbox as any).top || 1,
          ];
        }
        const sublayers: Layer[] = [];
        sublayers.push(
          new BitmapLayer({
            id: `${props.id}-bitmap-${tile.index.x}-${tile.index.y}-${tile.index.z}`,
            image,
            bounds,
            opacity: parentOpacity,
            visible: parentVisible,
            pickable: false,
            parameters: {
              // Avoid mipmap level switches that can change appearance across zooms
              [GL.TEXTURE_MIN_FILTER]: GL.LINEAR,
              [GL.TEXTURE_MAG_FILTER]: GL.LINEAR,
              // Prevent sampling across tile edges
              [GL.TEXTURE_WRAP_S]: GL.CLAMP_TO_EDGE,
              [GL.TEXTURE_WRAP_T]: GL.CLAMP_TO_EDGE,
            },
          })
        );

        return sublayers;
      },

      // Loading event handlers - use base class methods
      onViewportLoad: this.createDataLoadHandler(processedConfig.id),
      onTileError: this.createDataErrorHandler(processedConfig.id),
    });

    this.handleLoad(processedConfig);
    return [layer];
  }

  updateDeckLayers(layers: Layer[], config: RasterLayerConfig): Layer[] {
    console.log('🔄 updateDeckLayers called with config:', { colormap: config.colormap, id: config.id });

    const existingLayer = layers.find(
      layer => layer.id === config.id
    ) as TileLayer;

    if (!existingLayer) {
      console.log('🔄 No existing layer found, creating new layers');
      return this.createDeckLayers(config);
    }

    // For TileLayer, most changes require recreation
    // Only opacity and visibility can be updated efficiently
    const needsRecreation = this.needsLayerRecreation(existingLayer, config);

    if (needsRecreation) {
      console.log('🔄 Layer needs recreation, creating new layers');
      return this.createDeckLayers(config);
    }

    console.log('🔄 Layer does not need recreation, updating existing layer');
    // Update only opacity and visibility
    const updatedLayer = existingLayer.clone({
      opacity: config.opacity ?? 1,
      visible: config.visible !== false,
    });

    return layers.map(layer => (layer.id === config.id ? updatedLayer : layer));
  }

  private buildTileUrl(config: RasterLayerConfig): string {
    const extensions = this.extensions as RasterLayerExtensions;

    if (extensions.tileUrlBuilder) {
      return extensions.tileUrlBuilder(config);
    }

    const format = config.format || 'png';
    const base = this.baseApiUrl.replace(/\/+$/, '');
    const baseUrl = `${base}/tiles/{z}/{x}/{y}.${format}`;
    const params = new URLSearchParams({
      url: config.path,
      colormap: config.colormap || 'viridis',
      // Add cache-busting parameter to force fresh tiles when colormap changes
      t: Date.now().toString(),
    });

    // XYZ indexing is assumed by both client and server; no TMS toggle

    if (config.rescale?.min != null && config.rescale?.max != null) {
      params.set('rescale', `${config.rescale.min},${config.rescale.max}`);
    }
    // Always send tilesize to match the TileLayer tileSize (default 512)
    const tileSize = config.tileSize ?? 512;
    params.set('tilesize', String(tileSize));

    const fullUrl = `${baseUrl}?${params.toString()}`;
    console.log('🎨 Tile URL with colormap:', fullUrl);

    if (extensions.urlTransformer) {
      return extensions.urlTransformer(fullUrl, config);
    }

    return fullUrl;
  }

  private static normalizeBaseUrl(u: string): string {
    try {
      // If u is relative (e.g., "/api/v1"), make it absolute based on current origin
      const url = new URL(u, window.location.origin);
      return url.toString().replace(/\/+$/, '');
    } catch {
      return u;
    }
  }

  private needsLayerRecreation(
    existingLayer: TileLayer,
    newConfig: RasterLayerConfig
  ): boolean {
    const currentProps = existingLayer.props;

    // Check if URL-affecting properties changed
    const previousUrlTemplate = (currentProps as any).userData?.tileUrlTemplate;
    const newUrlTemplate = this.buildTileUrl(newConfig);
    const urlChanged = newUrlTemplate !== previousUrlTemplate;
    const tileSizeChanged = newConfig.tileSize !== currentProps.tileSize;
    const boundsChanged = JSON.stringify(newConfig.bounds) !== JSON.stringify(currentProps.extent);

    console.log('🔄 Layer recreation check:', {
      urlChanged,
      tileSizeChanged,
      boundsChanged,
      previousUrl: previousUrlTemplate,
      newUrl: newUrlTemplate,
      colormap: newConfig.colormap,
      previousTileSize: currentProps.tileSize,
      newTileSize: newConfig.tileSize
    });

    return urlChanged || tileSizeChanged || boundsChanged;
  }

  // Note: Bounds are taken from deck.gl's tile.bbox for alignment stability.
}
