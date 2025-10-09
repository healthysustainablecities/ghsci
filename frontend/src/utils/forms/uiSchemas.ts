// Shared uiSchema builders for forms

export function getRegionUiSchema() {
  return {
    region: {
      'ui:field': 'RegionSelector',
      'ui:options': { title: false },
      type: { 'ui:widget': 'hidden' },
      name: { 'ui:widget': 'hidden' },
    },
  } as const;
}

export function getOsmUiSchema() {
  return {
    osm: {
      'ui:field': 'OsmField',
      'ui:options': { title: false },
      type: { 'ui:widget': 'hidden' },
    },
  } as const;
}

export function getPopulationUiSchema() {
  return {
    population: {
      'ui:field': 'PopulationField',
      'ui:options': { title: false },
    },
  } as const;
}

export function getPoisUiSchema() {
  return {
    pois: {
      'ui:field': 'PoisField',
      'ui:options': { title: false },
    },
  } as const;
}
