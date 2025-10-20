/**
 * Vector layer implementation using Deck.GL GeoJsonLayer
 */
import type { Layer } from '@deck.gl/core';
import { GeoJsonLayer } from '@deck.gl/layers';
import {
    type StatsResponse,
    getVectorStatsApiV1VectorsStatsGet,
} from '../../../generated/api';
import { StyleBuilder, type StyleConfig, type StyleResult } from '../../../utils/StyleBuilder';
import {
    BaseLayerController,
    type LayerConfig,
    type LayerExtensions,
} from './types';

export interface VectorLayerStyle {
  /** Fill color for polygons [r, g, b, a] */
  fillColor?: [number, number, number, number];
  /** Line color for lines and polygon outlines [r, g, b, a] */
  lineColor?: [number, number, number, number];
  /** Point color for point features [r, g, b, a] */
  pointColor?: [number, number, number, number];
  /** Line width in pixels */
  lineWidth?: number;
  /** Point radius in pixels */
  pointRadius?: number;
  /** Whether to fill polygons */
  filled?: boolean;
  /** Whether to stroke lines/outlines */
  stroked?: boolean;
  /** Data-dependent styling */
  dataDriven?: {
    /** Attribute name to use for styling */
    attribute: string;
    /** Color palette for data-driven styling [min_color, max_color] */
    palette?: [
      [number, number, number, number],
      [number, number, number, number],
    ];
    /** Value range for normalization [min, max] */
    valueRange?: [number, number];
    /** Apply to fill color */
    applyToFill?: boolean;
    /** Apply to line color */
    applyToLine?: boolean;
    /** Apply to point color */
    applyToPoint?: boolean;
  };
}

export interface VectorLayerConfig extends LayerConfig {
  type: 'vector';
  /** Source path for the vector data */
  path: string;
  /** Data format: 'geojson' for GeoJSON (MVT disabled) */
  format: 'geojson';
  /** Styling configuration */
  style?: VectorLayerStyle;
  /** Maximum number of features to load (for GeoJSON) */
  maxFeatures?: number;
  /** Coordinate reference system */
  crs?: string;
  /** Bounding box for filtering [west, south, east, north] */
  bounds?: [number, number, number, number];
  /** Attributes to keep in the data */
  attributes?: string[];
  /** Auto-styling configuration for data-driven styling */
  autoStyle?: {
    /** Enable automatic data-driven styling */
    enabled: boolean;
    /** Attribute name to use for styling */
    attribute: string;
    /** Color scheme for styling */
    colorScheme?: 'viridis' | 'plasma' | 'inferno' | 'magma' | 'blues' | 'reds' | 'greens' | 'oranges' | 'purples';
    /** Break method for data classification */
    breakMethod?: 'quantiles' | 'equal-interval' | 'natural-breaks';
    /** Number of color classes */
    numClasses?: number;
    /** Opacity for fill colors (0-255) */
    opacity?: number;
    /** Stroke width for lines and outlines */
    strokeWidth?: number;
    /** Stroke color (hex) */
    strokeColor?: string;
  };
  /** Zoom-dependent styling configuration */
  zoomDependent?: {
    /** Base line width at zoom level 10 */
    baseLineWidth?: number;
    /** Minimum line width */
    minLineWidth?: number;
    /** Maximum line width */
    maxLineWidth?: number;
    /** Zoom level scaling factor (higher = more sensitive to zoom) */
    zoomScale?: number;
  };
  /** Current zoom level for dynamic styling */
  zoomLevel?: number;
}

export interface VectorLayerExtensions
  extends LayerExtensions<VectorLayerConfig> {
  /** Transform the data URL before using it */
  urlTransformer?: (baseUrl: string, config: VectorLayerConfig) => string;
  /** Custom URL builder */
  urlBuilder?: (config: VectorLayerConfig) => string;
  /** Style processor for dynamic styling */
  styleProcessor?: (
    style: VectorLayerStyle,
    config: VectorLayerConfig
  ) => VectorLayerStyle;
  /** Feature processor for data transformation */
  featureProcessor?: (feature: GeoJSON.Feature) => GeoJSON.Feature;
  /** Callback when vector data loads successfully with computed bounds */
  onDataLoad?: (layerId: string, data: unknown, format: 'GeoJSON', bounds?: [number, number, number, number]) => void;
  /** Callback when auto-styling is ready and layer needs to be updated */
  onStyleUpdate?: () => void;
}

/**
 * Controller for vector layers using Deck.GL GeoJsonLayer
 */
export class VectorLayerController extends BaseLayerController<VectorLayerConfig> {
  private baseApiUrl: string;
  private styleBuilder: StyleBuilder | null = null;
  private currentStyleResult: StyleResult | null = null;
  private isInitializingAutoStyle = false;
  private isUpdatingStyle = false;

  // Default style constants
  private static readonly DEFAULTS = {
    FILL_COLOR: [66, 135, 245, 80] as [number, number, number, number],
    LINE_COLOR: [255, 255, 255, 255] as [number, number, number, number],
    POINT_RADIUS: 3,
    LINE_WIDTH: 1,
  };

  constructor(
    baseApiUrl = import.meta.env.VITE_API_BASE_URL || 'http://localhost:8000/api/v1',
    extensions: VectorLayerExtensions = {}
  ) {
    super(extensions);
    this.baseApiUrl = baseApiUrl;
  }

  // Override to not start loading for layer creation - loading is managed by data events
  createDeckLayers(config: VectorLayerConfig): Layer[] {
    try {
      const processedConfig = this.processConfig(config);
      if (processedConfig.autoStyle?.enabled) {
        void this.initializeAutoStyle(processedConfig).then(() => this.triggerLayerUpdate());
      }
      const layers = this.createDeckLayersImpl(processedConfig);
      this.currentConfig = processedConfig;
      return layers;
    } catch (error) {
      this.handleError(error as Error, config);
      return [];
    }
  }

  createDeckLayersImpl(config: VectorLayerConfig): Layer[] {
    return [this.createGeoJsonLayer(config)];
  }

  private createGeoJsonLayer(config: VectorLayerConfig): Layer {
    try {
      const dataUrl = this.buildDataUrl(config);
      const layer = new GeoJsonLayer({
        id: config.id,
        data: dataUrl,
        visible: config.visible !== false,
        opacity: config.opacity ?? 1,
        parameters: { depthTest: false },
        ...this.createLayerStyleProps(config.style || {}, config),
        pickable: true,
        autoHighlight: true,
        onDataLoad: (data: unknown) => this.handleVectorDataLoad(config.id, data),
        onDataError: (error: unknown) => this.handleVectorDataError(config.id, error),
      });

      this.startLoading(`data-${config.id}`);
      this.handleLoad(config);

      // Timeout to prevent infinite loading
      setTimeout(() => {
        this.finishLoading(`data-${config.id}`);
      }, 30000);

      return layer;
    } catch (error) {
      this.handleError(error as Error, config);
      throw error;
    }
  }

  private createLayerStyleProps(style: VectorLayerStyle, config?: VectorLayerConfig) {
    const colorAccessors = this.createColorAccessors(style);

    // Apply auto-styling if available
    const autoStyle = config?.autoStyle?.enabled && this.currentStyleResult ? {
      getFillColor: this.currentStyleResult.getFillColor,
      getLineColor: this.currentStyleResult.getLineColor,
      getLineWidth: this.currentStyleResult.getLineWidth,
    } : {};

    // Calculate zoom-dependent line width
    const zoomAdjustedLineWidth = this.calculateZoomDependentLineWidth(config);

    return {
      // Fill properties
      filled: style.filled !== false,
      getFillColor: autoStyle.getFillColor || colorAccessors.fillColorAccessor || style.fillColor || VectorLayerController.DEFAULTS.FILL_COLOR,

      // Stroke properties
      stroked: style.stroked !== false,
      getLineColor: autoStyle.getLineColor || colorAccessors.lineColorAccessor || style.lineColor || VectorLayerController.DEFAULTS.LINE_COLOR,
      getLineWidth: autoStyle.getLineWidth || zoomAdjustedLineWidth || style.lineWidth || VectorLayerController.DEFAULTS.LINE_WIDTH,
      lineWidthMinPixels: 1,
      lineWidthUnits: 'pixels' as const,

      // Point properties
      getPointRadius: style.pointRadius || VectorLayerController.DEFAULTS.POINT_RADIUS,
      pointRadiusMinPixels: 1,
      pointRadiusUnits: 'pixels' as const,
      getPointColor: colorAccessors.pointColorAccessor || (autoStyle.getLineColor as ((f: unknown) => [number, number, number, number]) | undefined) || style.pointColor || VectorLayerController.DEFAULTS.LINE_COLOR,
    };
  }

  private handleVectorDataLoad(layerId: string, data: unknown): void {
    this.finishLoading(`data-${layerId}`);

    const bounds = this.computeDataBounds(data);
    const extensions = this.extensions as VectorLayerExtensions;
    if (extensions.onDataLoad) {
      extensions.onDataLoad(layerId, data, 'GeoJSON', bounds);
    }

    super.handleDataLoad({ data, layerId });
  }

  private handleVectorDataError(layerId: string, error: unknown): void {
    this.finishLoading(`data-${layerId}`);
    const errorObj = error instanceof Error ? error : new Error(String(error));
    super.handleDataError(errorObj, { layerId });
  }

  // MVT support disabled

  private buildDataUrl(config: VectorLayerConfig): string {
    try {
      const extensions = this.extensions as VectorLayerExtensions;
      if (extensions.urlBuilder) {
        return extensions.urlBuilder(config);
      }

      const baseUrl = `${this.baseApiUrl}/vectors/geojson`;
      const params = this.createUrlParams(config);

      if (config.bounds) {
        const [west, south, east, north] = config.bounds;
        params.set('west', west.toString());
        params.set('south', south.toString());
        params.set('east', east.toString());
        params.set('north', north.toString());
      }

      if (config.maxFeatures) {
        params.set('limit', config.maxFeatures.toString());
      }

      const fullUrl = `${baseUrl}?${params.toString()}`;
      return extensions.urlTransformer?.(fullUrl, config) || fullUrl;
    } catch (error) {
      throw new Error(`Failed to build data URL: ${error}`);
    }
  }

  private createUrlParams(config: VectorLayerConfig): URLSearchParams {
    const params = new URLSearchParams({
      path: config.path,
      crs: config.crs || 'EPSG:4326',
    });

    if (config.attributes?.length) {
      params.set('keep', config.attributes.join(','));
    }

    return params;
  }


  /**
   * Initialize auto-styling for data-driven visualization.
   */
  private async initializeAutoStyle(config: VectorLayerConfig): Promise<void> {
    if (!config.autoStyle?.enabled || !config.autoStyle.attribute) return;
    if (this.isInitializingAutoStyle) return;
    if (this.currentStyleResult && this.styleBuilder) return;

    this.isInitializingAutoStyle = true;

    try {
      const styleConfig: StyleConfig = {
        attribute: config.autoStyle.attribute,
        colorScheme: config.autoStyle.colorScheme || 'viridis',
        breakMethod: config.autoStyle.breakMethod || 'quantiles',
        numClasses: config.autoStyle.numClasses || 5,
        opacity: config.autoStyle.opacity || 200,
        strokeWidth: config.autoStyle.strokeWidth || 1,
        strokeColor: config.autoStyle.strokeColor || '#000000',
      };

      this.styleBuilder = new StyleBuilder(styleConfig);
      const analysis = await this.fetchDataAnalysis(config);

      if (analysis) {
        this.currentStyleResult = this.styleBuilder.buildStyle(analysis);
        this.triggerLayerUpdate();
      }
    } catch (error) {
      console.warn('VectorLayerController - Auto-styling initialization failed:', error);
    } finally {
      this.isInitializingAutoStyle = false;
    }
  }

  /**
   * Trigger a layer update to apply new styling.
   * This will be called after auto-styling is ready.
   */
  private triggerLayerUpdate(): void {
    if (this.isUpdatingStyle) return;

    this.isUpdatingStyle = true;
    const extensions = this.extensions as VectorLayerExtensions;
    if (extensions.onStyleUpdate) {
      extensions.onStyleUpdate();
    }

    setTimeout(() => {
      this.isUpdatingStyle = false;
    }, 100);
  }

  /**
   * Convert absolute path to relative path for backend API.
   */
  private convertToRelativePath(absolutePath: string): string {
    // If it's already a relative path, return as is
    if (!absolutePath.startsWith('/')) {
      return absolutePath;
    }

    // Convert absolute path to relative path
    // Remove the project root part to get the relative path
    const projectRoot = '/Users/rschifan/Desktop/projects/ghsci/';
    if (absolutePath.startsWith(projectRoot)) {
      return absolutePath.substring(projectRoot.length);
    }

    // Fallback: try to extract the relative part after the last occurrence of 'ghsci/'
    const ghsciIndex = absolutePath.lastIndexOf('ghsci/');
    if (ghsciIndex !== -1) {
      return absolutePath.substring(ghsciIndex + 7); // +7 for 'ghsci/'
    }

    // If we can't convert, return the original path
    console.warn('VectorLayerController - Could not convert absolute path to relative:', absolutePath);
    return absolutePath;
  }

  /**
   * Fetch data analysis from the backend API.
   */
  private async fetchDataAnalysis(config: VectorLayerConfig): Promise<StatsResponse | null> {
    if (!config.autoStyle?.attribute) return null;

    try {
      const relativePath = this.convertToRelativePath(config.path);
      const response = await getVectorStatsApiV1VectorsStatsGet({
        path: relativePath,
        attribute: config.autoStyle.attribute,
        method: config.autoStyle.breakMethod || 'quantiles',
        sample_size: '10000',
      });

      return response;
    } catch (error: any) {
      // Handle 404 errors specifically (job data no longer exists)
      if (error?.response?.status === 404) {
        console.warn('VectorLayerController - Job data no longer exists (404):', {
          path: config.path,
          attribute: config.autoStyle.attribute,
          error: error.message,
        });
        return null;
      }

      console.error('VectorLayerController - Data analysis fetch failed:', error);
      return null;
    }
  }


  updateDeckLayers(layers: Layer[], config: VectorLayerConfig): Layer[] {
    const existingLayer = layers.find(layer => layer.id === config.id);
    if (!existingLayer) return this.createDeckLayers(config);

    // Check if recreation is needed
    const needsRecreation = this.needsLayerRecreation(existingLayer, config);
    if (needsRecreation) return this.createDeckLayers(config);

    // Update only opacity and visibility
    const updatedLayer = existingLayer.clone({
      opacity: config.opacity ?? 1,
      visible: config.visible !== false,
    });

    return layers.map(layer => (layer.id === config.id ? updatedLayer : layer));
  }

  private needsLayerRecreation(existingLayer: Layer, newConfig: VectorLayerConfig): boolean {
    const currentProps = existingLayer.props;
    const newDataUrl = this.buildDataUrl(newConfig);

    return (
      newDataUrl !== currentProps.data ||
      JSON.stringify(newConfig.style) !== JSON.stringify(this.getCurrentStyle()) ||
      JSON.stringify(newConfig.bounds) !== JSON.stringify(this.getCurrentBounds())
    );
  }

  private getCurrentStyle(): VectorLayerStyle {
    return {
      fillColor: VectorLayerController.DEFAULTS.FILL_COLOR,
      lineColor: VectorLayerController.DEFAULTS.LINE_COLOR,
      lineWidth: VectorLayerController.DEFAULTS.LINE_WIDTH,
      pointRadius: VectorLayerController.DEFAULTS.POINT_RADIUS,
      filled: true,
      stroked: true,
    };
  }

  private getCurrentBounds(): [number, number, number, number] | undefined {
    return undefined; // Bounds aren't directly accessible from layer props
  }

  /**
   * Compute bounds from loaded vector data
   */
  private computeDataBounds(data: unknown): [number, number, number, number] | undefined {
    try {
      return this.computeGeoJSONBounds(data);
    } catch (error) {
      console.warn('VectorLayerController - Error computing data bounds:', error);
      return undefined;
    }
  }

  /**
   * Compute bounds from GeoJSON data
   */
  private computeGeoJSONBounds(data: unknown): [number, number, number, number] | undefined {
    try {
      let features: GeoJSON.Feature[] = [];

      if (Array.isArray(data)) {
        // Data is an array of features
        features = data as GeoJSON.Feature[];
      } else if ((data as { features?: unknown })?.features && Array.isArray((data as { features?: unknown[] }).features)) {
        // Data is a FeatureCollection
        features = (data as { features: GeoJSON.Feature[] }).features;
      } else if ((data as { geometry?: unknown })?.geometry) {
        // Data is a single feature
        features = [data as GeoJSON.Feature];
      } else {
        console.warn('VectorLayerController - Unknown GeoJSON data structure:', data);
        return undefined;
      }

      if (features.length === 0) {
        console.warn('VectorLayerController - No features found in GeoJSON data');
        return undefined;
      }

      let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
      let hasValidGeometry = false;

      for (const feature of features) {
        if (!feature.geometry) continue;

        const coords = this.extractCoordinates(feature.geometry);
        if (coords.length === 0) continue;

        hasValidGeometry = true;

        for (const [x, y] of coords) {
          minX = Math.min(minX, x);
          minY = Math.min(minY, y);
          maxX = Math.max(maxX, x);
          maxY = Math.max(maxY, y);
        }
      }

      if (!hasValidGeometry) {
        console.warn('VectorLayerController - No valid geometries found in features');
        return undefined;
      }

      return [minX, minY, maxX, maxY] as [number, number, number, number];
    } catch (error) {
      console.error('VectorLayerController - Error computing GeoJSON bounds:', error);
      return undefined;
    }
  }

  /**
   * Extract coordinates from GeoJSON geometry
   */
  private extractCoordinates(geometry: GeoJSON.Geometry): [number, number][] {
    const coords: [number, number][] = [];

    switch (geometry.type) {
      case 'Point':
        coords.push(geometry.coordinates as [number, number]);
        break;
      case 'LineString':
      case 'MultiPoint':
        coords.push(...(geometry.coordinates as [number, number][]));
        break;
      case 'Polygon':
      case 'MultiLineString':
        for (const ring of geometry.coordinates as [number, number][][]) {
          coords.push(...ring);
        }
        break;
      case 'MultiPolygon':
        for (const polygon of geometry.coordinates as [number, number][][][]) {
          for (const ring of polygon) {
            coords.push(...ring);
          }
        }
        break;
      case 'GeometryCollection':
        for (const geom of geometry.geometries) {
          coords.push(...this.extractCoordinates(geom));
        }
        break;
    }

    return coords;
  }

  /**
   * Create data-driven color accessor functions based on style configuration
   */
  private createColorAccessors(style: VectorLayerStyle): {
    fillColorAccessor?: (feature: { properties?: Record<string, unknown> }) => [number, number, number, number];
    lineColorAccessor?: (feature: { properties?: Record<string, unknown> }) => [number, number, number, number];
    pointColorAccessor?: (feature: { properties?: Record<string, unknown> }) => [number, number, number, number];
  } {
    if (!style.dataDriven) return {};

    const { attribute, palette, valueRange, applyToFill, applyToLine, applyToPoint } = style.dataDriven;
    if (!palette || !valueRange) {
      console.warn('VectorLayerController - Data-driven styling requires palette and valueRange');
      return {};
    }

    const [minColor, maxColor] = palette;
    const [minValue, maxValue] = valueRange;

    const interpolateColor = (value: number): [number, number, number, number] => {
      if (typeof value !== 'number' || isNaN(value)) {
        return style.fillColor || [128, 128, 128, 255];
      }

      const normalizedValue = Math.max(0, Math.min(1, (value - minValue) / (maxValue - minValue)));

      return [
        Math.round(minColor[0] + (maxColor[0] - minColor[0]) * normalizedValue),
        Math.round(minColor[1] + (maxColor[1] - minColor[1]) * normalizedValue),
        Math.round(minColor[2] + (maxColor[2] - minColor[2]) * normalizedValue),
        Math.round(minColor[3] + (maxColor[3] - minColor[3]) * normalizedValue),
      ];
    };

    const createAccessor = () => (feature: { properties?: Record<string, unknown> }): [number, number, number, number] => {
      const raw = feature.properties?.[attribute];
      const value = typeof raw === 'number' ? raw : Number(raw);
      return interpolateColor(value);
    };

    return {
      fillColorAccessor: applyToFill ? createAccessor() : undefined,
      lineColorAccessor: applyToLine ? createAccessor() : undefined,
      pointColorAccessor: applyToPoint ? createAccessor() : undefined,
    };
  }

  /**
   * Calculate zoom-dependent line width based on current zoom level
   */
  private calculateZoomDependentLineWidth(config?: VectorLayerConfig): number | undefined {
    if (!config?.zoomDependent || config.zoomLevel === undefined) {
      return undefined;
    }

    const {
      baseLineWidth = 3,
      minLineWidth = 0.5,
      maxLineWidth = 10,
      zoomScale = 1.2,
    } = config.zoomDependent;

    // Calculate zoom factor: zoom level 10 = 1.0, each level up doubles the width
    const zoomFactor = Math.pow(zoomScale, config.zoomLevel - 10);
    const calculatedWidth = baseLineWidth * zoomFactor;

    // Clamp to min/max bounds
    return Math.max(minLineWidth, Math.min(maxLineWidth, calculatedWidth));
  }

  /**
   * Handle errors during layer creation
   */
  private handleError(error: Error, config: VectorLayerConfig): void {
    // Handle 404 errors specifically (job data no longer exists)
    if (error.message.includes('404') || error.message.includes('Not Found')) {
      console.warn('VectorLayerController - Job data no longer exists:', {
        jobId: config.id,
        path: config.path,
        error: error.message,
      });
      return;
    }

    console.error('VectorLayerController - Layer creation error:', {
      jobId: config.id,
      path: config.path,
      error: error.message,
    });
  }
}
