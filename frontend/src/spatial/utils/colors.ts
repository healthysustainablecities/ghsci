// Shared spatial color constants for consistent map styling
// Use Uint8Array for deck.gl color compatibility

export const REGION_COLORS = {
    fill: new Uint8Array([0, 153, 255, 60]),    // Light blue fill with transparency
    line: new Uint8Array([0, 153, 255, 180]),   // Darker blue line
} as const;

export type RgbaColor = Uint8Array;


