import type { IControl, Map as MapLibreMap } from 'maplibre-gl';

export interface FitToBoundsControlOptions {
  onFit: () => void;
  theme?: {
    backgroundColor: string;
    iconColor: string;
    hoverBackgroundColor: string;
  };
}

export class FitToBoundsControl implements IControl {
  private _map?: MapLibreMap;
  private _container?: HTMLDivElement;
  private _button?: HTMLButtonElement;
  private _onFit: () => void;
  private _theme: {
    backgroundColor: string;
    iconColor: string;
    hoverBackgroundColor: string;
  };

  constructor(options: FitToBoundsControlOptions) {
    this._onFit = options.onFit;
    this._theme = options.theme || {
      backgroundColor: 'rgba(255, 255, 255, 0.95)',
      iconColor: 'rgba(0, 0, 0, 0.87)',
      hoverBackgroundColor: 'rgba(255, 255, 255, 1)',
    };
  }

  onAdd(map: MapLibreMap): HTMLElement {
    this._map = map;
    this._container = document.createElement('div');
    this._container.className = 'maplibregl-ctrl maplibregl-ctrl-group';

    this._button = document.createElement('button');
    this._button.type = 'button';
    this._button.title = 'Fit to layer bounds';
    this._button.setAttribute('aria-label', 'Fit to layer bounds');

    // Apply theme-aware styling (Mapbox/Leaflet style)
    this._button.style.cssText = `
      background-color: ${this._theme.backgroundColor};
      border: none;
      border-radius: 4px;
      cursor: pointer;
      width: 29px;
      height: 29px;
      display: flex;
      align-items: center;
      justify-content: center;
      padding: 0;
      transition: background-color 0.2s ease;
      box-shadow: 0 0 0 2px rgba(0,0,0,.1);
    `;

    // Add icon with theme-aware color
    this._button.innerHTML = `
      <svg width="20" height="20" viewBox="0 0 24 24" style="fill: ${this._theme.iconColor};">
        <path d="M5 15H3v4c0 1.1.9 2 2 2h4v-2H5v-4zM5 5h4V3H5c-1.1 0-2 .9-2 2v4h2V5zm14-2h-4v2h4v4h2V5c0-1.1-.9-2-2-2zm0 16h-4v2h4c1.1 0 2-.9 2-2v-4h-2v4zM12 8c-2.21 0-4 1.79-4 4s1.79 4 4 4 4-1.79 4-4-1.79-4-4-4zm0 6c-1.1 0-2-.9-2-2s.9-2 2-2 2 .9 2 2-.9 2-2 2z"/>
      </svg>
    `;

    // Add hover effect
    this._button.addEventListener('mouseenter', () => {
      if (this._button) {
        this._button.style.backgroundColor = this._theme.hoverBackgroundColor;
      }
    });
    this._button.addEventListener('mouseleave', () => {
      if (this._button) {
        this._button.style.backgroundColor = this._theme.backgroundColor;
      }
    });

    this._button.addEventListener('click', this._handleClick);
    this._container.appendChild(this._button);

    return this._container;
  }

  onRemove(): void {
    if (this._button) {
      this._button.removeEventListener('click', this._handleClick);
    }
    this._container?.remove();
    this._map = undefined;
  }

  private _handleClick = (): void => {
    this._onFit();
  };
}
