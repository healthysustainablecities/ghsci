import type { ProcessedPlace } from '@/services/geocoding';
import { CircularProgress, TextField } from '@mui/material';
import Autocomplete from '@mui/material/Autocomplete';

interface PlaceNameInputProps {
  value: ProcessedPlace | null;
  inputValue: string;
  onInputChange: (v: string) => void;
  options: ProcessedPlace[];
  loading: boolean;
  onChange: (v: ProcessedPlace | null) => void;
  textFieldSize?: 'small' | 'medium';
}

export default function PlaceNameInput({ value, inputValue, onInputChange, options, loading, onChange, textFieldSize = 'small' }: PlaceNameInputProps) {
  return (
    <Autocomplete
      fullWidth
      options={options}
      loading={loading}
      getOptionLabel={(option) => option.displayName}
      isOptionEqualToValue={(a, b) => (a.osmId && b.osmId && a.osmId === b.osmId) || a.displayName === b.displayName}
      value={value}
      inputValue={inputValue}
      onInputChange={(_, v) => onInputChange(v ?? '')}
      forcePopupIcon={false}
      clearOnEscape
      blurOnSelect
      onChange={(_, v) => onChange(v)}
      renderOption={(props, option) => (
        <li {...props} key={option.osmId || option.displayName}>
          {option.displayName}
        </li>
      )}
      renderInput={(params) => (
        <TextField
          {...params}
          label="Search for a place"
          size={textFieldSize}
          variant="outlined"
          fullWidth
          slotProps={{
            input: {
              ...params.InputProps,
              endAdornment: (
                <>
                  {loading ? <CircularProgress color="inherit" size={20} /> : null}
                  {params.InputProps?.endAdornment}
                </>
              ),
            },
          }}
        />
      )}
    />
  );
}
