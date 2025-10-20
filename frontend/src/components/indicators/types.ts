import type { IndicatorSchema } from '../../generated/api';

export interface RegionConfig {
  place?: string;
  place_name?: string;
}

export interface IndicatorManagerProps {
  onAddTask?: ((indicatorId: string, place: string) => void) | null;
}

export interface IndicatorData {
  indicators: IndicatorSchema[];
  region: RegionConfig | null;
  placeName: string;
  isLoading: boolean;
  error: unknown;
}

export interface IndicatorSelection {
  selectedIds: string[];
  toggleSelection: (id: string, selected: boolean) => void;
  selectAll: (indicators: IndicatorSchema[]) => void;
  selectNone: () => void;
  isSelected: (id: string) => boolean;
}

export interface IndicatorManagerViewProps {
  indicators: IndicatorSchema[];
  selectedIds: string[];
  region: RegionConfig | null;
  onSelectionChange: (id: string, selected: boolean) => void;
  onSelectAll: () => void;
  onSelectNone: () => void;
  onSettings: (indicator: IndicatorSchema) => void;
  onRun: (indicator: IndicatorSchema) => void;
  onRunSelected: () => void;
  settingsDialogOpen: boolean;
  settingsIndicator: IndicatorSchema | null;
  onCloseSettings: () => void;
  onSaveSettings: (params: Record<string, unknown>) => void;
}
