/**
 * Vector layer implementation using Deck.GL MVTLayer and GeoJsonLayer
 */
import type { Layer } from '@deck.gl/core';
import { MVTLayer } from '@deck.gl/geo-layers';
import { GeoJsonLayer } from '@deck.gl/layers';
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
  /** Data format: 'mvt' for vector tiles, 'geojson' for GeoJSON */
  format: 'mvt' | 'geojson';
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
}

/**
 * Controller for vector layers using Deck.GL MVTLayer and GeoJsonLayer
 */
export class VectorLayerController extends BaseLayerController<VectorLayerConfig> {
  private baseApiUrl: string;

  constructor(
    baseApiUrl = 'http://localhost:8000/api/v1',
    extensions: VectorLayerExtensions = {}
  ) {
    super(extensions);
    this.baseApiUrl = baseApiUrl;
  }

  createDeckLayersImpl(config: VectorLayerConfig): Layer[] {
    const processedConfig = this.processConfig(config);

    if (processedConfig.format === 'mvt') {
      return [this.createMVTLayer(processedConfig)];
    } else {
      return [this.createGeoJsonLayer(processedConfig)];
    }
  }

  private createMVTLayer(config: VectorLayerConfig): Layer {
    const tileUrl = this.buildTileUrl(config);
    const style = this.processStyle(config.style || {}, config);

    // Create data-driven color accessors
    const { fillColorAccessor, lineColorAccessor } =
      this.createColorAccessors(style);

    const layer = new MVTLayer({
      id: config.id,
      data: tileUrl,
      minZoom: 0,
      maxZoom: 16,
      visible: config.visible !== false,
      opacity: config.opacity ?? 1,

      // Fix MVTLoader deprecation warning - use correct property name for deck.gl 9.x
      loaderProps: {
        mvt: {
          shape: 'geojson-table',
        },
      },

      // Fill properties
      filled: style.filled !== false,
      getFillColor: fillColorAccessor || style.fillColor || [66, 135, 245, 80],

      // Stroke properties
      stroked: style.stroked !== false,
      getLineColor: lineColorAccessor ||
        style.lineColor || [255, 255, 255, 255],
      getLineWidth: style.lineWidth || 1,
      lineWidthMinPixels: 1,

      // Point properties
      getPointRadius: style.pointRadius || 3,
      pointRadiusMinPixels: 1,

      pickable: true,
      autoHighlight: true,

      // Loading event handlers - use multiple events for reliability
      onDataLoad: (data?: any) => {
        console.log(
          'VectorLayerController - MVT onDataLoad fired for:',
          config.id,
          data
        );
        this.createDataLoadHandler(config.id)(data);
      },
      onDataError: (error: any) => {
        console.log(
          'VectorLayerController - MVT onDataError fired for:',
          config.id,
          error
        );
        this.createDataErrorHandler(config.id)(error);
      },
      // Also try onTileLoad for MVT layers
      onTileLoad: (tile: any) => {
        console.log(
          'VectorLayerController - MVT onTileLoad fired for:',
          config.id,
          tile
        );
        // Clear loading after first successful tile load
        this.createDataLoadHandler(config.id)(tile);
      },
      onTileError: (error: any, _tile: any) => {
        console.log(
          'VectorLayerController - MVT onTileError fired for:',
          config.id,
          error
        );
        this.createDataErrorHandler(config.id)(error);
      },
    });

    this.handleLoad(config);
    return layer;
  }

  private createGeoJsonLayer(config: VectorLayerConfig): Layer {
    const dataUrl = this.buildDataUrl(config);
    const style = this.processStyle(config.style || {}, config);

    // Create data-driven color accessors
    const { fillColorAccessor, lineColorAccessor } =
      this.createColorAccessors(style);

    const layer = new GeoJsonLayer({
      id: config.id,
      data: dataUrl,
      visible: config.visible !== false,
      opacity: config.opacity ?? 1,

      // Fill properties
      filled: style.filled !== false,
      getFillColor: fillColorAccessor || style.fillColor || [66, 135, 245, 80],

      // Stroke properties
      stroked: style.stroked !== false,
      getLineColor: lineColorAccessor ||
        style.lineColor || [255, 255, 255, 255],
      getLineWidth: style.lineWidth || 1,
      lineWidthMinPixels: 1,

      // Point properties
      getPointRadius: style.pointRadius || 3,
      pointRadiusMinPixels: 1,

      pickable: true,
      autoHighlight: true,

      // Loading event handlers for GeoJSON - add debugging
      onDataLoad: (data: any) => {
        const featureCount = Array.isArray(data)
          ? data.length
          : data?.features?.length || 0;
        console.log(
          'VectorLayerController - GeoJSON onDataLoad fired:',
          featureCount,
          'features for',
          config.id
        );
        this.createDataLoadHandler(config.id)(data);
      },
      onDataError: (error: any) => {
        console.log(
          'VectorLayerController - GeoJSON onDataError fired for:',
          config.id,
          error
        );
        this.createDataErrorHandler(config.id)(error);
      },
    });

    this.handleLoad(config);
    return layer;
  }

  private buildTileUrl(config: VectorLayerConfig): string {
    const extensions = this.extensions as VectorLayerExtensions;

    if (extensions.urlBuilder) {
      return extensions.urlBuilder(config);
    }

    const baseUrl = `${this.baseApiUrl}/vectors/tiles/{z}/{x}/{y}.mvt`;
    const params = new URLSearchParams({
      path: config.path,
      crs: config.crs || 'EPSG:4326',
    });

    if (config.attributes && config.attributes.length > 0) {
      params.set('attributes', config.attributes.join(','));
    }

    const fullUrl = `${baseUrl}?${params.toString()}`;

    if (extensions.urlTransformer) {
      return extensions.urlTransformer(fullUrl, config);
    }

    return fullUrl;
  }

  private buildDataUrl(config: VectorLayerConfig): string {
    const extensions = this.extensions as VectorLayerExtensions;

    if (extensions.urlBuilder) {
      return extensions.urlBuilder(config);
    }

    const baseUrl = `${this.baseApiUrl}/vectors/geojson`;
    const params = new URLSearchParams({
      path: config.path,
      crs: config.crs || 'EPSG:4326',
    });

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

    if (config.attributes && config.attributes.length > 0) {
      params.set('attributes', config.attributes.join(','));
    }

    const fullUrl = `${baseUrl}?${params.toString()}`;

    if (extensions.urlTransformer) {
      return extensions.urlTransformer(fullUrl, config);
    }

    return fullUrl;
  }

  private processStyle(
    style: VectorLayerStyle,
    config: VectorLayerConfig
  ): VectorLayerStyle {
    const extensions = this.extensions as VectorLayerExtensions;
    return extensions.styleProcessor?.(style, config) || style;
  }

  updateDeckLayers(layers: Layer[], config: VectorLayerConfig): Layer[] {
    const existingLayer = layers.find(layer => layer.id === config.id);

    if (!existingLayer) {
      return this.createDeckLayers(config);
    }

    // For vector layers, most changes require recreation
    // Only basic properties like opacity and visibility can be updated
    const needsRecreation = this.needsLayerRecreation(existingLayer, config);

    if (needsRecreation) {
      return this.createDeckLayers(config);
    }

    // Update only opacity and visibility
    const updatedLayer = existingLayer.clone({
      opacity: config.opacity ?? 1,
      visible: config.visible !== false,
    });

    return layers.map(layer => (layer.id === config.id ? updatedLayer : layer));
  }

  private needsLayerRecreation(
    existingLayer: Layer,
    newConfig: VectorLayerConfig
  ): boolean {
    const currentProps = existingLayer.props;

    // Check if data-affecting properties changed
    const newDataUrl =
      newConfig.format === 'mvt'
        ? this.buildTileUrl(newConfig)
        : this.buildDataUrl(newConfig);

    return (
      newDataUrl !== currentProps.data ||
      JSON.stringify(newConfig.style) !==
        JSON.stringify(this.getCurrentStyle()) ||
      JSON.stringify(newConfig.bounds) !==
        JSON.stringify(this.getCurrentBounds())
    );
  }

  private getCurrentStyle(): VectorLayerStyle {
    // For now, return a default style since extracting current style from layer props
    // is complex and layer-type dependent. This could be improved by tracking
    // the original style configuration separately.
    return {
      fillColor: [66, 135, 245, 80],
      lineColor: [255, 255, 255, 255],
      lineWidth: 1,
      pointRadius: 3,
      filled: true,
      stroked: true,
    };
  }

  private getCurrentBounds(): [number, number, number, number] | undefined {
    // This would need to be tracked separately or extracted from the layer
    // For now, returning undefined as bounds aren't directly accessible from layer props
    return undefined;
  }

  /**
   * Create data-driven color accessor functions based on style configuration
   */
  private createColorAccessors(style: VectorLayerStyle): {
    fillColorAccessor?: (feature: any) => [number, number, number, number];
    lineColorAccessor?: (feature: any) => [number, number, number, number];
  } {
    if (!style.dataDriven) {
      return {};
    }

    const { attribute, palette, valueRange, applyToFill, applyToLine } =
      style.dataDriven;

    if (!palette || !valueRange) {
      console.warn(
        'VectorLayerController - Data-driven styling requires palette and valueRange'
      );
      return {};
    }

    const [minColor, maxColor] = palette;
    const [minValue, maxValue] = valueRange;

    // Create color interpolation function
    const interpolateColor = (
      value: number
    ): [number, number, number, number] => {
      if (typeof value !== 'number' || isNaN(value)) {
        return style.fillColor || [128, 128, 128, 255]; // Default gray for invalid values
      }

      // Normalize value to 0-1 range
      const normalizedValue = Math.max(
        0,
        Math.min(1, (value - minValue) / (maxValue - minValue))
      );

      // Interpolate between min and max colors
      const r = Math.round(
        minColor[0] + (maxColor[0] - minColor[0]) * normalizedValue
      );
      const g = Math.round(
        minColor[1] + (maxColor[1] - minColor[1]) * normalizedValue
      );
      const b = Math.round(
        minColor[2] + (maxColor[2] - minColor[2]) * normalizedValue
      );
      const a = Math.round(
        minColor[3] + (maxColor[3] - minColor[3]) * normalizedValue
      );

      return [r, g, b, a];
    };

    // Create accessor function
    const createAccessor =
      () =>
      (feature: any): [number, number, number, number] => {
        const value = feature.properties?.[attribute];
        return interpolateColor(value);
      };

    return {
      fillColorAccessor: applyToFill ? createAccessor() : undefined,
      lineColorAccessor: applyToLine ? createAccessor() : undefined,
    };
  }
}
