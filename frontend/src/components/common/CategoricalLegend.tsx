import { Box, Stack, Typography } from '@mui/material';

export interface CategoricalLegendItem {
  label: string;
  color: string; // any valid CSS color
}

export interface CategoricalLegendProps {
  title?: string;
  items: CategoricalLegendItem[];
  dense?: boolean;
  orientation?: 'horizontal' | 'vertical';
  columns?: number; // only used for horizontal orientation
  swatchSize?: number; // square size in px
  swatchShape?: 'square' | 'circle';
}

export default function CategoricalLegend({
  title,
  items,
  dense = true,
  orientation = 'vertical',
  columns = 2,
  swatchSize = 12,
  swatchShape = 'square',
}: CategoricalLegendProps) {
  const fontSize = dense ? 11 : 12;
  const gap = dense ? 0.5 : 1;

  if (!items?.length) return null;

  const Swatch = ({ color }: { color: string }) => (
    <Box
      sx={{
        width: swatchSize,
        height: swatchSize,
        bgcolor: color,
        borderRadius: swatchShape === 'circle' ? '50%' : 0.5,
        border: theme => `1px solid ${theme.palette.divider}`,
      }}
    />
  );

  const Item = ({ item }: { item: CategoricalLegendItem }) => (
    <Stack direction="row" spacing={0.75} alignItems="center">
      <Swatch color={item.color} />
      <Typography variant="caption" sx={{ fontSize }}>
        {item.label}
      </Typography>
    </Stack>
  );

  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap }}>
      {title && (
        <Typography variant="caption" sx={{ fontSize, opacity: 0.9 }}>
          {title}
        </Typography>
      )}
      {orientation === 'vertical' ? (
        <Stack direction="column" spacing={gap}>
          {items.map((it, idx) => (
            <Item key={idx} item={it} />
          ))}
        </Stack>
      ) : (
        <Box
          sx={{
            display: 'grid',
            gridTemplateColumns: `repeat(${columns}, minmax(0, 1fr))`,
            gap,
          }}
        >
          {items.map((it, idx) => (
            <Item key={idx} item={it} />
          ))}
        </Box>
      )}
    </Box>
  );
}
