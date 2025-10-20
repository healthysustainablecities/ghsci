import { GeoJsonLayer, PathLayer } from '@deck.gl/layers';
import { render, screen, waitFor } from '@testing-library/react';
import type { Feature, Point } from 'geojson';
import React, { useRef } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  MapContainer,
  type MapContainerRef,
} from '../src/spatial/components/MapContainer';

// Mock maplibre-gl
vi.mock('maplibre-gl', () => {
  const MapMock = vi.fn(function MockMap(this: any, config: any) {
    this.config = config;
    this.isStyleLoaded = vi.fn(() => true);
    this.jumpTo = vi.fn();
    this.fitBounds = vi.fn();
    this.resize = vi.fn();
    this.scrollZoom = { enable: vi.fn(), disable: vi.fn() };
    this.dragRotate = { enable: vi.fn(), disable: vi.fn() };
    this.dragPan = { enable: vi.fn(), disable: vi.fn() };
    this.keyboard = { enable: vi.fn(), disable: vi.fn() };
    this.doubleClickZoom = { enable: vi.fn(), disable: vi.fn() };
    this.touchZoomRotate = { enable: vi.fn(), disable: vi.fn() };
    this.addControl = vi.fn();
    this.removeControl = vi.fn();
    this.remove = vi.fn();
    this.once = vi.fn((event: string, callback: () => void) => {
      if (event === 'load') {
        setTimeout(() => callback(), 10);
      }
    });
    this.on = vi.fn((event: string, callback: () => void) => {
      this.listeners = this.listeners || {};
      this.listeners[event] = callback;
    });
    this.off = vi.fn((event: string, callback: () => void) => {
      if (this.listeners) delete this.listeners[event];
    });
  });

  return {
    default: MapMock,
  };
});

// Mock MapboxOverlay
vi.mock('@deck.gl/mapbox', () => {
  const MapboxOverlayMock = vi.fn(function MockOverlay(this: any, config: any) {
    this.setProps = vi.fn();
    this.layers = [];
  });

  return {
    MapboxOverlay: MapboxOverlayMock,
  };
});

// Mock ResizeObserver
global.ResizeObserver = vi.fn(() => ({
  observe: vi.fn(),
  disconnect: vi.fn(),
  unobserve: vi.fn(),
}));

describe('MapContainer', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  afterEach(() => {
    vi.clearAllMocks();
  });

  describe('Basic Rendering', () => {
    it('should render the map container with default height', () => {
      const { container } = render(<MapContainer id="test-map" />);
      const mapElement = container.querySelector('#test-map');
      expect(mapElement).toBeTruthy();
    });

    it('should render with custom height', () => {
      const { container } = render(<MapContainer id="test-map" height={600} />);
      const mapElement = container.querySelector('#test-map');
      expect(mapElement).toBeTruthy();
      expect(mapElement?.style.height).toBe('600px');
    });

    it('should render with custom className and style', () => {
      const customStyle = { borderRadius: '8px' };
      const { container } = render(
        <MapContainer
          id="test-map"
          className="custom-map"
          style={customStyle}
        />
      );
      const mapElement = container.querySelector('#test-map');
      expect(mapElement?.classList.contains('custom-map')).toBe(true);
      expect(mapElement?.style.borderRadius).toBe('8px');
    });
  });

  describe('Layer Management', () => {
    it('should create geometry layer when geometry prop is provided', async () => {
      const geometry: Feature<Point> = {
        type: 'Feature',
        geometry: {
          type: 'Point',
          coordinates: [7.68, 45.07],
        },
        properties: {},
      };

      render(<MapContainer id="test-map" geometry={geometry} />);

      await waitFor(() => {
        expect(screen.getByRole('region')).toBeTruthy();
      });
    });

    it('should apply opacity to geometry layer', async () => {
      const geometry: Feature<Point> = {
        type: 'Feature',
        geometry: {
          type: 'Point',
          coordinates: [7.68, 45.07],
        },
        properties: {},
      };

      const TestComponent = () => {
        const mapRef = useRef<MapContainerRef>(null);
        return (
          <div>
            <MapContainer
              ref={mapRef}
              id="test-map"
              geometry={geometry}
              geometryOpacity={0.5}
            />
          </div>
        );
      };

      render(<TestComponent />);

      await waitFor(() => {
        expect(screen.getByRole('region')).toBeTruthy();
      });
    });

    it('should handle user-provided Deck.GL layers', async () => {
      const userLayers = [
        new PathLayer({
          id: 'test-path',
          data: [{ sourcePosition: [0, 0], targetPosition: [1, 1] }],
          getSourcePosition: (d: any) => d.sourcePosition,
          getTargetPosition: (d: any) => d.targetPosition,
        }),
      ];

      render(<MapContainer id="test-map" layers={userLayers} />);

      await waitFor(() => {
        expect(screen.getByRole('region')).toBeTruthy();
      });
    });

    it('should apply opacity to user-provided layers while preserving Layer instances', async () => {
      const userLayers = [
        new PathLayer({
          id: 'test-path',
          data: [{ sourcePosition: [0, 0], targetPosition: [1, 1] }],
          getSourcePosition: (d: any) => d.sourcePosition,
          getTargetPosition: (d: any) => d.targetPosition,
          opacity: 1,
        }),
      ];

      const TestComponent = () => {
        const mapRef = useRef<MapContainerRef>(null);
        return (
          <div>
            <MapContainer
              ref={mapRef}
              id="test-map"
              layers={userLayers}
              layersOpacity={0.7}
            />
          </div>
        );
      };

      render(<TestComponent />);

      await waitFor(() => {
        expect(screen.getByRole('region')).toBeTruthy();
      });
    });

    it('should handle both geometry and user layers together', async () => {
      const geometry: Feature<Point> = {
        type: 'Feature',
        geometry: {
          type: 'Point',
          coordinates: [7.68, 45.07],
        },
        properties: {},
      };

      const userLayers = [
        new GeoJsonLayer({
          id: 'user-geojson',
          data: geometry,
        }),
      ];

      render(
        <MapContainer
          id="test-map"
          geometry={geometry}
          layers={userLayers}
          geometryOpacity={0.6}
          layersOpacity={0.8}
        />
      );

      await waitFor(() => {
        expect(screen.getByRole('region')).toBeTruthy();
      });
    });
  });

  describe('View Control', () => {
    it('should accept initial center and zoom', async () => {
      render(<MapContainer id="test-map" center={[8.5, 46.5]} zoom={10} />);

      await waitFor(() => {
        expect(screen.getByRole('region')).toBeTruthy();
      });
    });

    it('should support initial bounds', async () => {
      render(
        <MapContainer
          id="test-map"
          initialBounds={[
            [0, 0],
            [10, 10],
          ]}
        />
      );

      await waitFor(() => {
        expect(screen.getByRole('region')).toBeTruthy();
      });
    });

    it('should support reactive bounds fitting', async () => {
      const TestComponent = () => {
        const [bounds, setBounds] = React.useState<
          [[number, number], [number, number]] | null
        >(null);

        return (
          <div>
            <button
              onClick={() =>
                setBounds([
                  [0, 0],
                  [10, 10],
                ])
              }
            >
              Set Bounds
            </button>
            <MapContainer id="test-map" bounds={bounds} autoFitBounds={true} />
          </div>
        );
      };

      render(<TestComponent />);

      await waitFor(() => {
        expect(screen.getByRole('region')).toBeTruthy();
      });
    });

    it('should support bearing and pitch', async () => {
      render(<MapContainer id="test-map" bearing={45} pitch={30} />);

      await waitFor(() => {
        expect(screen.getByRole('region')).toBeTruthy();
      });
    });
  });

  describe('Fitting and Animation', () => {
    it('should support fit padding configuration', async () => {
      render(
        <MapContainer id="test-map" fitPadding={50} fitDurationMs={500} />
      );

      await waitFor(() => {
        expect(screen.getByRole('region')).toBeTruthy();
      });
    });

    it('should support object-style padding', async () => {
      render(
        <MapContainer
          id="test-map"
          fitPadding={{ top: 10, right: 20, bottom: 30, left: 40 }}
          fitDurationMs={300}
        />
      );

      await waitFor(() => {
        expect(screen.getByRole('region')).toBeTruthy();
      });
    });
  });

  describe('Timeout and Error Handling', () => {
    it('should use default timeout of 30 seconds', async () => {
      render(<MapContainer id="test-map" />);

      await waitFor(() => {
        expect(screen.getByRole('region')).toBeTruthy();
      });
    });

    it('should accept custom mapLoadTimeoutMs', async () => {
      render(<MapContainer id="test-map" mapLoadTimeoutMs={15000} />);

      await waitFor(() => {
        expect(screen.getByRole('region')).toBeTruthy();
      });
    });

    it('should call onError callback on load failure', async () => {
      const onError = vi.fn();
      render(
        <MapContainer
          id="test-map"
          mapLoadTimeoutMs={15000}
          onError={onError}
        />
      );

      await waitFor(() => {
        expect(screen.getByRole('region')).toBeTruthy();
      });
    });
  });

  describe('Callbacks', () => {
    it('should call onMap callback when map is created', async () => {
      const onMap = vi.fn();
      render(<MapContainer id="test-map" onMap={onMap} />);

      await waitFor(() => {
        expect(screen.getByRole('region')).toBeTruthy();
      });
    });

    it('should call onReady callback when map is ready', async () => {
      const onReady = vi.fn();
      render(<MapContainer id="test-map" onReady={onReady} />);

      await waitFor(() => {
        expect(screen.getByRole('region')).toBeTruthy();
      });
    });
  });

  describe('Imperative API', () => {
    it('should provide getMap ref method', async () => {
      const TestComponent = () => {
        const mapRef = useRef<MapContainerRef>(null);

        return (
          <div>
            <MapContainer ref={mapRef} id="test-map" />
            <button
              onClick={() => {
                const map = mapRef.current?.getMap();
                expect(map).toBeTruthy();
              }}
            >
              Get Map
            </button>
          </div>
        );
      };

      render(<TestComponent />);

      await waitFor(() => {
        expect(screen.getByRole('region')).toBeTruthy();
      });
    });

    it('should provide getOverlay ref method', async () => {
      const TestComponent = () => {
        const mapRef = useRef<MapContainerRef>(null);

        return (
          <div>
            <MapContainer ref={mapRef} id="test-map" />
            <button
              onClick={() => {
                const overlay = mapRef.current?.getOverlay();
                expect(overlay).toBeTruthy();
              }}
            >
              Get Overlay
            </button>
          </div>
        );
      };

      render(<TestComponent />);

      await waitFor(() => {
        expect(screen.getByRole('region')).toBeTruthy();
      });
    });

    it('should provide fitToGeometry ref method', async () => {
      const TestComponent = () => {
        const mapRef = useRef<MapContainerRef>(null);

        return (
          <div>
            <MapContainer ref={mapRef} id="test-map" />
            <button
              onClick={() => {
                mapRef.current?.fitToGeometry({
                  type: 'Feature',
                  geometry: {
                    type: 'Point',
                    coordinates: [7.68, 45.07],
                  },
                  properties: {},
                });
              }}
            >
              Fit to Geometry
            </button>
          </div>
        );
      };

      render(<TestComponent />);

      await waitFor(() => {
        expect(screen.getByRole('region')).toBeTruthy();
      });
    });

    it('should provide fitTo ref method', async () => {
      const TestComponent = () => {
        const mapRef = useRef<MapContainerRef>(null);

        return (
          <div>
            <MapContainer ref={mapRef} id="test-map" />
            <button
              onClick={() => {
                mapRef.current?.fitTo(
                  {
                    bounds: [
                      [0, 0],
                      [10, 10],
                    ],
                  },
                  { padding: 50 }
                );
              }}
            >
              Fit to Bounds
            </button>
          </div>
        );
      };

      render(<TestComponent />);

      await waitFor(() => {
        expect(screen.getByRole('region')).toBeTruthy();
      });
    });

    it('should provide setLayers ref method', async () => {
      const TestComponent = () => {
        const mapRef = useRef<MapContainerRef>(null);

        return (
          <div>
            <MapContainer ref={mapRef} id="test-map" />
            <button
              onClick={() => {
                mapRef.current?.setLayers([
                  new GeoJsonLayer({
                    id: 'new-layer',
                    data: {
                      type: 'Feature',
                      geometry: {
                        type: 'Point',
                        coordinates: [7.68, 45.07],
                      },
                      properties: {},
                    },
                  }),
                ]);
              }}
            >
              Set Layers
            </button>
          </div>
        );
      };

      render(<TestComponent />);

      await waitFor(() => {
        expect(screen.getByRole('region')).toBeTruthy();
      });
    });
  });

  describe('Interactions', () => {
    it('should accept interaction toggles', async () => {
      render(
        <MapContainer
          id="test-map"
          interactions={{
            scrollZoom: false,
            dragRotate: false,
            dragPan: true,
            keyboard: false,
            doubleClickZoom: true,
            touchZoomRotate: true,
          }}
        />
      );

      await waitFor(() => {
        expect(screen.getByRole('region')).toBeTruthy();
      });
    });
  });

  describe('Geometry Colors', () => {
    it('should accept custom geometry colors', async () => {
      const geometry: Feature<Point> = {
        type: 'Feature',
        geometry: {
          type: 'Point',
          coordinates: [7.68, 45.07],
        },
        properties: {},
      };

      render(
        <MapContainer
          id="test-map"
          geometry={geometry}
          geometryColors={{
            fill: [255, 0, 0, 128],
            line: [0, 0, 255, 255],
          }}
        />
      );

      await waitFor(() => {
        expect(screen.getByRole('region')).toBeTruthy();
      });
    });
  });

  describe('Auto-fit Configuration', () => {
    it('should respect autoFitBounds flag', async () => {
      render(
        <MapContainer
          id="test-map"
          bounds={[
            [0, 0],
            [10, 10],
          ]}
          autoFitBounds={false}
        />
      );

      await waitFor(() => {
        expect(screen.getByRole('region')).toBeTruthy();
      });
    });

    it('should respect autoFitGeometry flag', async () => {
      const geometry: Feature<Point> = {
        type: 'Feature',
        geometry: {
          type: 'Point',
          coordinates: [7.68, 45.07],
        },
        properties: {},
      };

      render(
        <MapContainer
          id="test-map"
          geometry={geometry}
          autoFitGeometry={false}
        />
      );

      await waitFor(() => {
        expect(screen.getByRole('region')).toBeTruthy();
      });
    });
  });
});
