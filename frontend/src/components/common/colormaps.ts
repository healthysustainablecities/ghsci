export type ColormapName = 'viridis' | 'magma' | 'plasma' | 'inferno' | 'cividis' | 'Greys';

export interface Colormap {
  name: ColormapName;
  stops: Array<{ t: number; color: string }>;
}

const VIRIDIS: Colormap = {
  name: 'viridis',
  stops: [
    { t: 0, color: '#440154' },
    { t: 0.25, color: '#31688e' },
    { t: 0.5, color: '#35b779' },
    { t: 0.75, color: '#90d743' },
    { t: 1, color: '#fde725' },
  ],
};

const MAGMA: Colormap = {
  name: 'magma',
  stops: [
    { t: 0, color: '#000004' },
    { t: 0.25, color: '#3b0f70' },
    { t: 0.5, color: '#8c2981' },
    { t: 0.75, color: '#de4968' },
    { t: 1, color: '#fbd524' },
  ],
};

const PLASMA: Colormap = {
  name: 'plasma',
  stops: [
    { t: 0, color: '#0d0887' },
    { t: 0.25, color: '#6a00a8' },
    { t: 0.5, color: '#b12a90' },
    { t: 0.75, color: '#e16462' },
    { t: 1, color: '#f0f921' },
  ],
};

const INFERNO: Colormap = {
  name: 'inferno',
  stops: [
    { t: 0, color: '#000004' },
    { t: 0.25, color: '#420a68' },
    { t: 0.5, color: '#932667' },
    { t: 0.75, color: '#f0605d' },
    { t: 1, color: '#fcfdbf' },
  ],
};

const CIVIDIS: Colormap = {
  name: 'cividis',
  stops: [
    { t: 0, color: '#00204d' },
    { t: 0.25, color: '#41476e' },
    { t: 0.5, color: '#7e7f71' },
    { t: 0.75, color: '#b9b87e' },
    { t: 1, color: '#fde989' },
  ],
};

const GREYS: Colormap = {
  name: 'Greys',
  stops: [
    { t: 0, color: '#000000' },
    { t: 1, color: '#ffffff' },
  ],
};

export const COLORMAPS: Record<ColormapName, Colormap> = {
  viridis: VIRIDIS,
  magma: MAGMA,
  plasma: PLASMA,
  inferno: INFERNO,
  cividis: CIVIDIS,
  Greys: GREYS,
};

export function getColormap(name: ColormapName): Colormap {
  return COLORMAPS[name];
}

export function cssLinearGradientFromStops(stops: Colormap['stops'], direction: 'to right' | 'to top' = 'to right') {
  const parts = stops
    .sort((a, b) => a.t - b.t)
    .map((s) => `${s.color} ${Math.round(s.t * 100)}%`)
    .join(', ');
  return `linear-gradient(${direction}, ${parts})`;
}
