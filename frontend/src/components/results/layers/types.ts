/**
 * Base types and interfaces for layer management system
 */
import type { Layer } from '@deck.gl/core';

export interface LayerConfig {
  /** Unique identifier for the layer */
  id: string;
  /** Whether the layer is visible */
  visible?: boolean;
  /** Layer opacity (0-1) */
  opacity?: number;
  /** Layer z-index for stacking order */
  zIndex?: number;
}

export interface LayerComponentProps<
  TConfig extends LayerConfig = LayerConfig,
> {
  /** Layer configuration */
  config: TConfig;
  /** Callback when layer encounters an error */
  onError?: (error: Error) => void;
  /** Callback when layer loads successfully */
  onLoad?: () => void;
  /** Callback when layer configuration changes */
  onConfigChange?: (updates: Partial<TConfig>) => void;
}

export interface LayerController<TConfig extends LayerConfig = LayerConfig> {
  /** Convert layer config to Deck.GL layer(s) */
  createDeckLayers(config: TConfig): Layer[];
  /** Update existing Deck.GL layer(s) with new config */
  updateDeckLayers(layers: Layer[], config: TConfig): Layer[];
  /** Cleanup resources when layer is removed */
  cleanup?(): void;
}

export interface LayerExtensions<TConfig extends LayerConfig = LayerConfig> {
  /** Transform configuration before processing */
  configTransformer?: (config: TConfig) => TConfig;
  /** Custom error handler */
  errorHandler?: (error: Error, config: TConfig) => void;
  /** Custom loading handler */
  loadHandler?: (config: TConfig) => void;
  /** Loading state change callback */
  onLoadingChange?: (isLoading: boolean) => void;
  /** Tile/data load callback */
  onTileLoad?: (info: any) => void;
  /** Tile/data error callback */
  onTileError?: (error: Error, info: any) => void;
}

/**
 * Abstract base class for layer controllers
 */
export abstract class BaseLayerController<
  TConfig extends LayerConfig = LayerConfig,
> implements LayerController<TConfig>
{
  protected extensions: LayerExtensions<TConfig>;
  protected currentConfig?: TConfig;
  protected loadingTokens = new Set<string>();
  private onLoadingChange?: (isLoading: boolean) => void;
  private onTileLoad?: (info: any) => void;
  private onTileError?: (error: Error, info: any) => void;

  constructor(extensions: LayerExtensions<TConfig> = {}) {
    this.extensions = extensions;
    this.onLoadingChange = extensions.onLoadingChange;
    this.onTileLoad = extensions.onTileLoad;
    this.onTileError = extensions.onTileError;
  }

  abstract createDeckLayersImpl(config: TConfig): Layer[];

  // Final implementation that handles loading automatically
  createDeckLayers(config: TConfig): Layer[] {
    try {
      // Start loading automatically
      this.startLoading('layer-creation');

      // Call the actual implementation
      const layers = this.createDeckLayersImpl(config);

      // Store config for potential layer recreation detection
      this.currentConfig = config;

      return layers;
    } catch (error) {
      // Clear loading state on error
      this.finishLoading();
      this.handleError(error as Error, config);
      return [];
    }
  }
  updateDeckLayers(_layers: Layer[], config: TConfig): Layer[] {
    // Default implementation: recreate layers
    // Subclasses can override for more efficient updates
    return this.createDeckLayers(config);
  }

  protected processConfig(config: TConfig): TConfig {
    return this.extensions.configTransformer?.(config) || config;
  }

  protected handleError(error: Error, config: TConfig): void {
    this.extensions.errorHandler?.(error, config);
  }

  protected handleLoad(config: TConfig): void {
    this.extensions.loadHandler?.(config);
  }

  // Loading state management methods
  protected startLoading(token: string = 'default'): void {
    this.loadingTokens.add(token);
    this.updateLoadingState();
  }

  protected finishLoading(token?: string): void {
    if (token) {
      this.loadingTokens.delete(token);
    } else {
      this.loadingTokens.clear();
    }
    this.updateLoadingState();
  }

  protected handleDataLoad(info: any): void {
    this.finishLoading(); // Clear all loading tokens
    this.onTileLoad?.(info);
  }

  protected handleDataError(error: Error, info: any): void {
    this.finishLoading(); // Clear all loading tokens on error
    this.onTileError?.(error, info);
  }

  // Standard event handlers that subclasses can use directly
  protected createDataLoadHandler(layerId: string) {
    return (data?: any) => {
      console.log(`${this.constructor.name} - Data loaded for:`, layerId);
      this.handleDataLoad({ data, layerId });
    };
  }

  protected createDataErrorHandler(layerId: string) {
    return (error: any) => {
      console.error(
        `${this.constructor.name} - Data error for:`,
        layerId,
        error
      );
      this.handleDataError(error, { layerId });
    };
  }

  private updateLoadingState(): void {
    const isLoading = this.loadingTokens.size > 0;
    this.onLoadingChange?.(isLoading);
    console.log(
      `${this.constructor.name} - Loading state:`,
      isLoading,
      'tokens:',
      this.loadingTokens.size
    );
  }

  cleanup(): void {
    // Clear loading state on cleanup
    this.loadingTokens.clear();
    this.updateLoadingState();
    // Override in subclasses if needed
  }
}
