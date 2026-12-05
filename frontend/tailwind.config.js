/** @type {import('tailwindcss').Config} */
export default {
  content: ['./index.html', './src/**/*.{ts,tsx}'],
  theme: {
    extend: {
      colors: {
        // Surfaces — cool, light, low-chroma (enterprise ledger console)
        canvas: '#F3F5F8',
        panel: '#FFFFFF',
        raised: '#F8FAFC',
        sunken: '#EDF0F4',
        line: '#E2E6EC',
        linestrong: '#C8D0DA',
        ink: {
          DEFAULT: '#101B2D',
          muted: '#475467',
          faint: '#667085',
          dim: '#98A2B3',
        },
        // Brand / primary action: deep ledger indigo
        brand: { 50: '#EEF2FB', 100: '#DCE4F7', 500: '#3A5BC7', 600: '#2E4AA8', 700: '#243B86' },
        // Semantic status scales (use these instead of raw emerald/red/amber/sky)
        positive: { 50: '#ECF7F1', 100: '#D3EEDF', 500: '#1E9A69', 600: '#13795B', 700: '#0E5E46' },
        negative: { 50: '#FDF0EF', 100: '#FADBD8', 500: '#D63A2F', 600: '#B42318', 700: '#8F1B13' },
        warning: { 50: '#FEF6EC', 100: '#FCE7C8', 500: '#DC7C12', 600: '#B54708', 700: '#8E3906' },
        info: { 50: '#EEF4FD', 100: '#D6E4FA', 500: '#2E78E0', 600: '#175CD3', 700: '#1249A8' },
        neutral: { 50: '#F5F6F8', 100: '#E9ECF0', 500: '#7A8597', 600: '#5B6576', 700: '#3F4857' },
      },
      fontFamily: {
        sans: ['"IBM Plex Sans"', 'Inter', 'ui-sans-serif', 'system-ui', '-apple-system', 'Segoe UI', 'Roboto', 'sans-serif'],
        mono: ['"IBM Plex Mono"', '"JetBrains Mono"', 'ui-monospace', 'SFMono-Regular', 'Menlo', 'Monaco', 'Consolas', 'monospace'],
      },
      fontSize: {
        '2xs': ['10.5px', '14px'],
      },
      boxShadow: {
        panel: '0 1px 2px rgba(16, 27, 45, 0.04)',
        pop: '0 8px 24px rgba(16, 27, 45, 0.12), 0 1px 3px rgba(16, 27, 45, 0.08)',
      },
      screens: {
        wide: '1440px',
        xwide: '1760px',
      },
      keyframes: {
        flashGreen: {
          '0%': { backgroundColor: 'rgba(19, 121, 91, 0.16)' },
          '100%': { backgroundColor: 'rgba(19, 121, 91, 0)' },
        },
        flashRed: {
          '0%': { backgroundColor: 'rgba(180, 35, 24, 0.14)' },
          '100%': { backgroundColor: 'rgba(180, 35, 24, 0)' },
        },
        flashBlue: {
          '0%': { backgroundColor: 'rgba(23, 92, 211, 0.12)' },
          '100%': { backgroundColor: 'rgba(23, 92, 211, 0)' },
        },
        slideIn: {
          '0%': { transform: 'translateX(16px)', opacity: '0' },
          '100%': { transform: 'translateX(0)', opacity: '1' },
        },
        fadeUp: {
          '0%': { transform: 'translateY(4px)', opacity: '0' },
          '100%': { transform: 'translateY(0)', opacity: '1' },
        },
      },
      animation: {
        'flash-green': 'flashGreen 2s ease-out',
        'flash-red': 'flashRed 2s ease-out',
        'flash-blue': 'flashBlue 2s ease-out',
        'slide-in': 'slideIn 180ms ease-out',
        'fade-up': 'fadeUp 220ms ease-out',
      },
    },
  },
  plugins: [],
};
