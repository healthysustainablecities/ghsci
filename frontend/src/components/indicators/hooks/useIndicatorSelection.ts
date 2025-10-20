import { useCallback, useState } from 'react';
import type { IndicatorSchema } from '../../../generated/api';
import type { IndicatorSelection } from '../types';

export function useIndicatorSelection(): IndicatorSelection {
  const [selectedIds, setSelectedIds] = useState<string[]>([]);

  const toggleSelection = useCallback((id: string, selected: boolean) => {
    setSelectedIds(prev =>
      selected ? [...prev, id] : prev.filter(existingId => existingId !== id)
    );
  }, []);

  const selectAll = useCallback((indicators: IndicatorSchema[]) => {
    setSelectedIds(indicators.map(ind => ind.id));
  }, []);

  const selectNone = useCallback(() => {
    setSelectedIds([]);
  }, []);

  const isSelected = useCallback((id: string) => {
    return selectedIds.includes(id);
  }, [selectedIds]);

  return {
    selectedIds,
    toggleSelection,
    selectAll,
    selectNone,
    isSelected
  };
}
