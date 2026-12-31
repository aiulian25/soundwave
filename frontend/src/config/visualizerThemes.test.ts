import { describe, expect, it } from 'vitest';
import * as visualizerConfig from './visualizerThemes';
import { colorSchemeGradients, getColorArray, getVisualizerTheme, visualizerThemes } from './visualizerThemes';

const THEME_COLOR = '#13ec6a';
const COLORS_WANTED = 5;
/** Five colours for each scheme, schemes in name order, as resolved before the removal. */
const RESOLVED_BEFORE_REMOVAL = [
  '#00ff87,#7b68ee,#ff69b4,#00bfff,#98fb98',
  '#ffd700,#ffa500,#ff4500,#ff0000,#dc143c',
  '#ffffff,#cccccc,#999999,#666666,#333333',
  '#ff00ff,#40bfff,#00ff80,#40bf40,#ff00ff',
  '#00ced1,#20b2aa,#006994,#00008b,#191970',
  '#9400d3,#4b0082,#0000ff,#00bfff,#00ff00',
  '#ff0000,#ffbf00,#00ff00,#2600c1,#9400d3',
  '#ff6b6b,#ffe66d,#ff8e53,#ff6347,#cd5c5c',
  '#13ec6a,#13ec6a,#13ec6a,#13ec6a,#13ec6a',
].join('|');

describe('visualizer colours', () => {
  it('spreads a scheme evenly from its first colour to its last', () => {
    const fire = colorSchemeGradients.fire;

    const colors = getColorArray('fire', COLORS_WANTED);

    expect(colors).toHaveLength(COLORS_WANTED);
    expect(colors[0]).toBe(fire[0].toLowerCase());
    expect(colors[COLORS_WANTED - 1]).toBe(fire[fire.length - 1].toLowerCase());
    expect(new Set(colors).size).toBe(COLORS_WANTED);
  });

  it('uses the app theme colour throughout for the theme scheme', () => {
    expect(getColorArray('theme', COLORS_WANTED, THEME_COLOR)).toEqual(Array(COLORS_WANTED).fill(THEME_COLOR));
  });

  it('gives every theme on offer a full set of valid colours', () => {
    for (const theme of visualizerThemes) {
      const colors = getColorArray(theme.colorScheme, COLORS_WANTED, THEME_COLOR);

      expect(colors, theme.id).toHaveLength(COLORS_WANTED);
      for (const color of colors) expect(color, theme.id).toMatch(/^#[0-9a-f]{6}$/i);
      expect(getVisualizerTheme(theme.id)).toBe(theme);
    }
  });

  it('resolves the same colours as before the unused helpers were removed', () => {
    const resolved = Object.keys(colorSchemeGradients)
      .sort()
      .map((scheme) => getColorArray(scheme as keyof typeof colorSchemeGradients, COLORS_WANTED, THEME_COLOR).join(','))
      .join('|');

    expect(resolved).toBe(RESOLVED_BEFORE_REMOVAL);
  });

  it('no longer carries the superseded colour function or the English label tables', () => {
    for (const retired of ['getGradientColor', 'visualizerStyleNames', 'colorSchemeNames']) {
      expect(visualizerConfig).not.toHaveProperty(retired);
    }
  });
});
